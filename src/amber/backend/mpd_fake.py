"""An in-memory stand-in for the parts of MPD the NAS code uses (mounts, lsinfo/find/search/list, the queue, albumart).

`FakeMpdLibrary` backs `MockMpd.call` for `--mock-hw` and the tests. `storages` maps a storage URI ("smb://host/share") to the songs
that share holds (each a dict with a relative `file` and tags); `mount` copies them under the mount path, like MPD's virtual tree.
"""
from __future__ import annotations

import re

from amber.backend.mpd import MpdError

_ATOM = re.compile(r'\s*\(\s*(?:(!)\s*)?(?:base\s+"((?:[^"\\]|\\.)*)"|(\w+)\s+(==|!=|contains|starts_with)\s+"((?:[^"\\]|\\.)*)")\s*\)')


def _unq(s: str) -> str:
    return re.sub(r"\\(.)", r"\1", s)


def parse_filter(text: str):
    """MPD filter expression -> predicate(song). Supports (TAG == "v"), (TAG != "v"), (TAG contains "v"), (TAG starts_with "v"),
    (base "dir"), AND and nested parentheses. Like MPD 0.24 there is no OR (it answers ACK "'AND' expected")."""
    pos = 0

    def ws():
        nonlocal pos
        while pos < len(text) and text[pos].isspace():
            pos += 1

    def expr():
        nonlocal pos
        ws()
        if text.startswith("(", pos):
            m = _ATOM.match(text, pos)
            if m:
                pos = m.end()
                return atom(m)
            pos += 1
            left = expr()
            ws()
            while text.startswith("AND", pos):
                pos += 3
                right = expr()
                a, b = left, right
                left = lambda s, a=a, b=b: a(s) and b(s)
                ws()
            if not text.startswith(")", pos):
                raise MpdError("'AND' expected" if text.startswith("OR", pos) else "bad filter")
            pos += 1
            return left
        raise MpdError("bad filter")

    def atom(m):
        neg, base, tag, op, val = m.groups()
        if base is not None:
            b = _unq(base).strip("/")
            return lambda s: (s["file"] == b or s["file"].startswith(b + "/")) != bool(neg)
        v, tag = _unq(val), tag.lower()

        def vals(s):
            if tag == "any":
                return [x for k, x in s.items() if k not in ("file", "id", "pos", "duration", "time")]
            x = s.get(tag)
            return [] if x is None else [x]

        def test(s):
            xs = [str(x) for x in vals(s)]
            if op == "==":
                r = any(x.lower() == v.lower() for x in xs) if v else not xs
            elif op == "!=":
                r = not any(x.lower() == v.lower() for x in xs)
            elif op == "contains":
                r = any(v.lower() in x.lower() for x in xs)
            else:
                r = any(x.lower().startswith(v.lower()) for x in xs)
            return r != bool(neg) if op in ("==", "contains", "starts_with") else r
        return test

    f = expr()
    ws()
    if pos != len(text):
        raise MpdError("bad filter")
    return f


class FakeMpdLibrary:
    def __init__(self):
        self.storages: dict[str, list[dict]] = {}       # storage uri -> songs (relative `file`)
        self.mount_errors: dict[str, str] = {}          # storage uri -> the error MPD would answer
        self.mounts: dict[str, str] = {}                # mount path -> storage uri
        self.db: dict[str, dict] = {}                   # full path -> song
        self.queue: list[dict] = []
        self.cur: int | None = None                     # position of the current song in the queue
        self.state = "stop"
        self.random = self.repeat = self.single = 0
        self.version = 1
        self._id = 0
        self.art: dict[str, bytes] = {}                 # full path -> picture bytes
        self.calls: list[tuple] = []
        self.updating = 0

    # ---- helpers
    def _bump(self) -> None:
        self.version += 1

    def song(self, file: str) -> dict:
        s = self.db.get(file)
        if s is not None:
            return dict(s)
        return {"file": file}                           # a stream url or something unknown

    def _new(self, file: str, pos: int | None) -> dict:
        if file.startswith("nas-") and file not in self.db:
            raise MpdError("No such song")
        self._id += 1
        s = {**self.song(file), "id": str(self._id)}
        if pos is None or pos >= len(self.queue):
            self.queue.append(s)
        else:
            self.queue.insert(pos, s)
            if self.cur is not None and pos <= self.cur:
                self.cur += 1
        self._bump()
        return s

    def _renumber(self) -> list[dict]:
        out = []
        for i, s in enumerate(self.queue):
            s["pos"] = str(i)
            out.append(dict(s))
        return out

    def _index(self, songid) -> int:
        for i, s in enumerate(self.queue):
            if s["id"] == str(songid):
                return i
        raise MpdError("No such song")

    @staticmethod
    def _window(rows: list, args: tuple) -> list:
        if "window" in args:
            a, _, b = str(args[args.index("window") + 1]).partition(":")
            return rows[int(a):int(b) if b else None]
        return rows

    # ---- commands
    async def call(self, name: str, *args):
        self.calls.append((name, *args))
        fn = getattr(self, "c_" + name, None)
        if fn is None:
            raise MpdError(f"unknown command {name}")
        return fn(*args)

    def c_listmounts(self):
        return [{"mount": "", "storage": "/music"}, *({"mount": m, "storage": u} for m, u in self.mounts.items())]

    def c_mount(self, path, uri):
        if not path:
            raise MpdError("bad mount point")
        if path in self.mounts:
            raise MpdError("Mount point busy")
        if uri in self.mount_errors:
            raise MpdError(self.mount_errors[uri])
        base = re.sub(r"^(smb|nfs)://(?:[^/@]*@)?", r"\1://", uri)
        songs = self.storages.get(uri) or self.storages.get(base)
        if songs is None:
            raise MpdError("Failed to mount: no such share")
        self.mounts[path] = uri
        self._load(path, songs)

    def _load(self, path, songs):
        for k in [k for k in self.db if k.startswith(path + "/")]:
            del self.db[k]
        for s in songs:
            full = f"{path}/{s['file']}"
            self.db[full] = {**s, "file": full}

    def c_unmount(self, path):
        if path not in self.mounts:
            raise MpdError("No such mount")
        del self.mounts[path]
        for k in [k for k in self.db if k.startswith(path + "/")]:
            del self.db[k]

    def c_update(self, path=""):
        for m, u in self.mounts.items():
            if not path or path == m or path.startswith(m + "/"):
                self._load(m, self.storages.get(u) or self.storages.get(re.sub(r"^(smb|nfs)://(?:[^/@]*@)?", r"\1://", u), []))
        return {"updating_db": "1"}

    def c_lsinfo(self, uri=""):
        uri = uri.strip("/")
        dirs, files = set(), []
        for m in self.mounts:
            if not uri and "/" not in m:
                dirs.add(m)
        for f, s in self.db.items():
            if uri and not f.startswith(uri + "/"):
                continue
            rest = f[len(uri) + 1:] if uri else f
            if "/" in rest:
                dirs.add((uri + "/" if uri else "") + rest.split("/", 1)[0])
            else:
                files.append(dict(s))
        if uri and not dirs and not files and uri not in self.mounts:
            raise MpdError("No such directory")
        return [{"directory": d} for d in sorted(dirs)] + sorted(files, key=lambda s: s["file"])

    def _match(self, flt):
        p = parse_filter(flt)
        return [dict(s) for s in sorted(self.db.values(), key=lambda s: s["file"]) if p(s)]

    def c_find(self, flt, *rest):
        return self._window(self._match(flt), rest)

    c_search = c_find

    def c_list(self, tag, *args):
        flt = args[0] if args and args[0] != "group" else None
        groups = [a.lower() for a in args[args.index("group") + 1:]] if "group" in args else []
        rows = self._match(flt) if flt else [dict(s) for s in self.db.values()]
        tag = tag.lower()
        seen, out = set(), []
        for s in rows:
            if tag not in s:
                continue
            key = tuple(s.get(g, "") for g in groups) + (s[tag],)
            if key in seen:
                continue
            seen.add(key)
            out.append({**{g: s.get(g, "") for g in groups}, tag: s[tag]})
        out.sort(key=lambda r: tuple(str(r.get(k, "")).lower() for k in (*groups, tag)))
        if not groups:
            return out
        # grouped output as python-mpd2 returns it: one dict per group, repeated values of the listed tag folded into a list
        merged: list[dict] = []
        for r in out:
            if merged and all(merged[-1][g] == r[g] for g in groups):
                cur = merged[-1][tag]
                merged[-1][tag] = [*cur, r[tag]] if isinstance(cur, list) else [cur, r[tag]]
            else:
                merged.append(dict(r))
        return merged

    def c_addid(self, uri, pos=None):
        return {"id": self._new(uri, None if pos is None else int(pos))["id"]}

    def c_add(self, uri):
        for f in sorted(self.db):
            if f == uri or f.startswith(uri.rstrip("/") + "/"):
                self._new(f, None)

    def c_addtagid(self, songid, tag, value):
        self.queue[self._index(songid)][tag.lower()] = value
        self._bump()

    def c_playlistinfo(self, *rest):
        return self._renumber()

    def c_currentsong(self):
        return dict(self._renumber()[self.cur]) if self.cur is not None and self.cur < len(self.queue) else {}

    def c_playid(self, songid=None):
        self.cur = self._index(songid)
        self.state = "play"
        self._bump()

    def c_play(self, pos=None):
        if pos is not None:
            self.cur = int(pos)
        elif self.cur is None and self.queue:
            self.cur = 0
        self.state = "play"
        self._bump()

    def c_stop(self):
        self.state = "stop"

    def c_deleteid(self, songid):
        i = self._index(songid)
        del self.queue[i]
        if self.cur is not None:
            if i < self.cur:
                self.cur -= 1
            elif i == self.cur:
                self.cur = self.cur if self.cur < len(self.queue) else None
                if self.cur is None:
                    self.state = "stop"
        self._bump()

    def c_delete(self, rng):
        a, _, b = str(rng).partition(":")
        a, b = int(a), (int(b) if b else len(self.queue))
        del self.queue[a:b]
        if self.cur is not None:
            self.cur = self.cur if self.cur < a else self.cur - (b - a) if self.cur >= b else None
            if self.cur is None:
                self.state = "stop"
        self._bump()

    def c_moveid(self, songid, to):
        i, to = self._index(songid), int(to)
        curid = self.queue[self.cur]["id"] if self.cur is not None else None
        self.queue.insert(to, self.queue.pop(i))
        self.cur = self._index(curid) if curid is not None else None
        self._bump()

    def c_clear(self):
        self.queue.clear()
        self.cur, self.state = None, "stop"
        self._bump()

    def c_random(self, v):
        self.random = int(v)
        self._bump()

    def c_repeat(self, v):
        self.repeat = int(v)
        self._bump()

    def c_single(self, v):
        self.single = int(v) if str(v).isdigit() else 0
        self._bump()

    def c_status(self):
        st = {"playlist": str(self.version), "playlistlength": str(len(self.queue)), "state": self.state, "random": str(self.random),
              "repeat": str(self.repeat), "single": str(self.single)}
        if self.cur is not None and self.cur < len(self.queue):
            st.update(song=str(self.cur), songid=self.queue[self.cur]["id"])
        if self.updating:
            st["updating_db"] = "1"
        return st

    def c_albumart(self, uri, offset=0):
        data = self.art.get(uri)
        if data is None:
            raise MpdError("No file exists")
        return {"size": str(len(data)), "binary": data[int(offset):], "type": "image/jpeg"}

    def c_readpicture(self, uri, offset=0):
        return {}
