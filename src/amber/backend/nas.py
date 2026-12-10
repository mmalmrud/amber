"""NAS servers: the registry, secrets, discovery, testing, and the library access behind the NAS source.

SMB and NFS shares are reached through MPD's own storage plugins (libsmbclient, libnfs): `mount nas-<id> smb://host/share` /
`nfs://host/export` makes the share part of MPD's virtual tree, `update nas-<id>` scans it, and browsing/searching/queueing is plain
MPD (lsinfo, find, search, list, addid). No root, no systemd mount units, no fstab. DLNA servers are browsed over HTTP/SOAP
(nas_dlna.py) and queued into MPD as http streams. docs/ARCHITECTURE.md "NAS design" has the reasoning.

Secrets: the SMB password lives in data/secrets/nas.json (mode 600, {server id: password}); the registry (data/nas.json) and the state
snapshot never hold one, and error texts are scrubbed of it before they are logged or shown.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote, urlparse

from amber import jsonio, paths
from amber.backend import nas_dlna as dlna
from amber.backend.mpd import MpdError

log = logging.getLogger("amber.nas")

TYPES = ("smb", "nfs", "dlna")
MAX_SERVERS = 8
POLL_S = 15.0
RETRY_S = 60.0
DLNA_CHECK_S = 60.0
ART_CACHE = 48
STREAMS_MAX = 3000
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,23}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
BAD_CHARS = re.compile(r"[\x00-\x1f\x7f]")
MOUNT_PREFIX = "nas-"


class NasError(Exception):
    """Something the user can act on (the text is shown on the screen)."""


def mount_name(sid: str) -> str:
    return MOUNT_PREFIX + sid


def art_url(sid: str, ref: str) -> str:
    return f"/nas/art?s={quote(sid, safe='')}&u={quote(ref, safe='')}"


# ---------------------------------------------------------------- secrets
class Secrets:
    """data/secrets/nas.json: {server id: password}, mode 600, written atomically."""

    def __init__(self, path: Path | Callable[[], Path] | None = None):
        self._path = path

    @property
    def path(self) -> Path:
        p = self._path() if callable(self._path) else self._path
        return Path(p) if p else paths.DATA / "secrets" / "nas.json"

    def _load(self) -> dict[str, str]:
        try:
            d = jsonio.read_json(self.path, {}) or {}
        except (ValueError, OSError):
            log.warning("nas secrets file unreadable; ignoring it")
            return {}
        return {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, str)}

    def _save(self, d: dict[str, str]) -> None:
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(p.parent, 0o700)
        jsonio.atomic_write_json(p, d)
        os.chmod(p, 0o600)

    def get(self, sid: str) -> str | None:
        return self._load().get(sid)

    def set(self, sid: str, password: str | None) -> None:
        d = self._load()
        if password:
            d[sid] = password
        else:
            d.pop(sid, None)
        self._save(d)

    def delete(self, sid: str) -> None:
        d = self._load()
        if d.pop(sid, None) is not None:
            self._save(d)


# ---------------------------------------------------------------- parsers (pure)
def _unescape_avahi(s: str) -> str:
    return re.sub(r"\\(\d{3})", lambda m: chr(int(m[1])), s)


def parse_avahi(text: str) -> list[dict]:
    """`avahi-browse -rtp _smb._tcp` -> [{name, host, port}]: one entry per service name (a host seen at several addresses, e.g. when this
    device serves the share itself, keeps its LAN address), loopback addresses dropped."""
    out: dict[str, dict] = {}
    for line in text.splitlines():
        f = line.split(";")
        if len(f) < 9 or f[0] != "=" or f[2] != "IPv4":
            continue
        name, address, port = _unescape_avahi(f[3]), f[7], f[8]
        if not HOST_RE.match(address) or address.startswith("127."):
            continue
        cur = out.get(name)
        if cur is None or (cur["host"].startswith("169.254.") and not address.startswith("169.254.")):     # prefer a routable address over link-local
            out[name] = {"name": name[:48], "host": address, "hostname": f[6], "port": int(port) if port.isdigit() else None}
    return list(out.values())


def parse_showmount(text: str) -> list[dict]:
    """`showmount -e host` -> [{path, clients}]."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("/"):
            continue
        path, _, clients = line.partition(" ")
        out.append({"path": path, "clients": clients.strip()})
    return out


def parse_smb_shares(text: str) -> list[dict]:
    """`smbclient -L host -g` -> [{name, comment}] for the disk shares (administrative `$` shares are left out)."""
    out = []
    for line in text.splitlines():
        kind, _, rest = line.partition("|")
        if kind != "Disk":
            continue
        name, _, comment = rest.partition("|")
        if name and not name.endswith("$"):
            out.append({"name": name, "comment": comment})
    return out


def smb_error(text: str) -> str:
    t = text.upper()
    for key, msg in (("LOGON_FAILURE", "WRONG USERNAME OR PASSWORD"), ("ACCESS_DENIED", "ACCESS DENIED"), ("BAD_NETWORK_NAME", "NO SUCH SHARE"),
                     ("ACCOUNT_DISABLED", "ACCOUNT DISABLED"), ("UNREACHABLE", "CANNOT REACH THE SERVER"), ("CONNECTION_REFUSED", "CANNOT REACH THE SERVER"),
                     ("IO_TIMEOUT", "CANNOT REACH THE SERVER"), ("CONNECTION_DISCONNECTED", "CANNOT REACH THE SERVER"), ("RESOLVE", "UNKNOWN HOST"),
                     ("NO ROUTE", "CANNOT REACH THE SERVER")):
        if key in t:
            return msg
    return "SMB ERROR: " + (text.strip().splitlines() or ["?"])[-1][:50]


def _offline_text(t: str) -> bool:
    return bool(re.search(r"unreach|timed? ?out|refused|no route|resolve|unknown host|disconnected|network is down|host is down|CANNOT REACH", t, re.I))


# ---------------------------------------------------------------- validation
def clean_server(a: dict, existing_id: str | None = None) -> dict:
    """User input -> a registry record (no password). Raises NasError with a message for the screen."""
    typ = str(a.get("type") or "").lower()
    if typ not in TYPES:
        raise NasError("TYPE MUST BE SMB, NFS OR DLNA")
    s: dict[str, Any] = {"type": typ}
    name = " ".join(str(a.get("name") or "").split())[:32]
    if typ == "dlna":
        udn, loc = str(a.get("udn") or "").strip(), str(a.get("location") or "").strip()
        u = urlparse(loc)
        if not udn or len(udn) > 200 or BAD_CHARS.search(udn):
            raise NasError("MISSING DEVICE ID")
        if u.scheme not in ("http", "https") or not u.hostname:
            raise NasError("BAD DEVICE ADDRESS")
        s.update(udn=udn, location=loc, host=u.hostname)
    else:
        host = str(a.get("host") or "").strip()
        if not HOST_RE.match(host):
            raise NasError("ENTER A HOST NAME OR IP ADDRESS")
        s["host"] = host
        if typ == "smb":
            share = str(a.get("share") or "").strip().strip("/")
            if not share or len(share) > 80 or BAD_CHARS.search(share) or re.search(r'[\\/:*?"<>|]', share):
                raise NasError("ENTER A SHARE NAME")
            user = str(a.get("username") or "").strip()
            if len(user) > 64 or BAD_CHARS.search(user) or re.search(r"[:@/]", user):
                raise NasError("BAD USERNAME")
            if not user and a.get("password"):
                raise NasError("PASSWORD NEEDS A USERNAME")
            s.update(share=share, username=user)
        else:
            path = str(a.get("path") or "").strip()
            if not path.startswith("/") or len(path) > 200 or BAD_CHARS.search(path) or ".." in path.split("/"):
                raise NasError("EXPORT PATH MUST START WITH /")
            s["path"] = "/" + path.strip("/") if path.strip("/") else "/"
    s["name"] = name or (s.get("share") or s.get("path", "").strip("/").split("/")[-1] or s["host"])[:32]
    return s


def password_of(a: dict) -> str | None:
    p = a.get("password")
    if p is None or p == "":
        return None
    if not isinstance(p, str) or len(p) > 128 or BAD_CHARS.search(p):
        raise NasError("BAD PASSWORD")
    return p


def storage_uri(s: dict, password: str | None = None) -> str:
    """The URI MPD mounts. The SMB credentials ride in it (libsmbclient takes smb://user:pass@host/share); see ARCHITECTURE.md."""
    if s["type"] == "smb":
        cred = ""
        if s.get("username"):
            cred = quote(s["username"], safe="") + (":" + quote(password, safe="") if password else "") + "@"
        return f"smb://{cred}{s['host']}/{quote(s['share'], safe='')}"
    if s["type"] == "nfs":
        return f"nfs://{s['host']}{quote(s['path'], safe='/')}"
    raise NasError("DLNA SERVERS ARE NOT MOUNTED")


def cache_file_name(uri: str) -> str:
    """MPD 0.24 names a mounted database's cache file after the storage uri: everything but [A-Za-z0-9-_%] becomes '_' (SimpleDatabase::Mount)."""
    return re.sub(r"[^A-Za-z0-9_%-]", "_", uri)


# ---------------------------------------------------------------- manager
Run = Callable[..., Awaitable[tuple[int, str, str]]]


async def run_cmd(argv: list[str], env: dict | None = None, timeout: float = 12.0) -> tuple[int, str, str]:
    """Run a helper program (smbclient, showmount, avahi-browse): (returncode, stdout, stderr). A missing program raises FileNotFoundError."""
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                                env={**os.environ, "LC_ALL": "C", **(env or {})}, stdin=asyncio.subprocess.DEVNULL)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, "", "timed out"
    return proc.returncode or 0, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


async def http_request(method: str, url: str, body: bytes | None = None, headers: dict | None = None, timeout: float = 8.0,
                       limit: int = 6_000_000) -> tuple[int, bytes]:
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as s:
        async with s.request(method, url, data=body, headers=headers) as r:
            # read the whole body (content.read(n) returns only what is buffered: real servers send several chunks)
            data = bytearray()
            async for chunk in r.content.iter_chunked(65536):
                data += chunk
                if len(data) > limit:
                    raise NasError("THE MEDIA SERVER SENT TOO MUCH DATA")
            return r.status, bytes(data)


class NasManager:
    def __init__(self, mpd: Any, *, registry: Path | Callable[[], Path] | None = None, secrets: Secrets | None = None, run: Run | None = None,
                 http: Callable[..., Awaitable[tuple[int, bytes]]] | None = None, ssdp: Callable[..., Awaitable[list[str]]] | None = None,
                 clock: Callable[[], float] = time.monotonic, cache_dir: Path | None = None):
        self.mpd = mpd
        self.cache_dir = cache_dir if cache_dir is not None else Path.home() / ".config" / "mpd" / "cache"
        self._registry = registry
        self.secrets = secrets or Secrets()
        self.run = run or run_cmd
        self.http = http or http_request
        self.ssdp = ssdp or dlna.ssdp_search
        self.clock = clock
        self.on_change: Callable[[], None] | None = None
        self.servers: list[dict] = []
        self.status: dict[str, dict] = {}
        self.discovered: list[dict] = []
        self.discovering = False
        self.scanning = False
        self.streams: dict[str, dict] = {}                 # http stream url -> metadata of the DLNA item queued in MPD
        self.dlna_objects: dict[tuple[str, str], dict] = {}  # (server id, object id) -> the last DIDL object seen (play resolves from it)
        self._retry_at: dict[str, float] = {}
        self._dlna_at: dict[str, float] = {}
        self._art: dict[tuple[str, str], tuple[bytes, str]] = {}
        self._lock = asyncio.Lock()
        self._mlock = asyncio.Lock()          # one mount / unmount / update at a time: libsmbclient inside MPD is not thread-safe, and MPD's update thread runs it too
        self.load()
        if mpd is not None:
            try:
                mpd.cover_fn = self.cover_for
            except Exception:
                pass

    # ---- registry
    @property
    def registry_path(self) -> Path:
        p = self._registry() if callable(self._registry) else self._registry
        return Path(p) if p else paths.DATA / "nas.json"

    def load(self) -> None:
        try:
            d = jsonio.read_json(self.registry_path, {}) or {}
        except (ValueError, OSError):
            log.warning("nas.json is unreadable; starting with no NAS servers")
            d = {}
        out = []
        for s in d.get("servers", []) if isinstance(d, dict) else []:
            try:
                rec = clean_server({**s, "path": s.get("path"), "share": s.get("share")})
            except NasError:
                continue
            sid = s.get("id")
            if isinstance(sid, str) and ID_RE.match(sid):
                out.append({**rec, "id": sid, "name": str(s.get("name") or rec["name"])[:32]})
        self.servers = out
        self.status = {s["id"]: {"status": "offline", "error": None} for s in out}

    def save(self) -> None:
        jsonio.atomic_write_json(self.registry_path, {"servers": [{k: v for k, v in s.items() if k != "password"} for s in self.servers]})

    def get(self, sid: str) -> dict:
        for s in self.servers:
            if s["id"] == sid:
                return s
        raise NasError("THAT SERVER IS NOT CONFIGURED")

    def _changed(self) -> None:
        if self.on_change is not None:
            try:
                self.on_change()
            except RuntimeError:
                pass

    def _set(self, sid: str, status: str, error: str | None = None) -> None:
        new = {"status": status, "error": error}
        if self.status.get(sid) != new:
            self.status[sid] = new
            self._changed()

    def _scrub(self, sid: str | None, text: str) -> str:
        pw = self.secrets.get(sid) if sid else None
        if pw:
            text = text.replace(pw, "***").replace(quote(pw, safe=""), "***")
        return text

    def state(self) -> dict:
        servers = []
        for s in self.servers:
            st = self.status.get(s["id"], {})
            e = {"id": s["id"], "name": s["name"], "type": s["type"], "host": s["host"],
                 "detail": s.get("share") or s.get("path") or "", "status": st.get("status", "offline")}
            if st.get("error"):
                e["error"] = st["error"]
            servers.append(e)
        return {"servers": servers, "scanning": self.scanning, "discovering": self.discovering, "discovered": list(self.discovered)}

    @property
    def configured(self) -> bool:
        return bool(self.servers)

    # ---- discovery
    async def discover(self, typ: str | None = None) -> dict:
        if typ not in TYPES:
            raise NasError("TYPE MUST BE SMB, NFS OR DLNA")
        self.discovering = True
        self._changed()
        message = None
        try:
            if typ == "dlna":
                found = await self._discover_dlna()
            else:
                try:
                    rc, out, _err = await self.run(["avahi-browse", "-rtp", f"_{'smb' if typ == 'smb' else 'nfs'}._tcp"], timeout=6)
                except FileNotFoundError:
                    found, message = [], "AVAHI-UTILS IS NOT INSTALLED"
                else:
                    found = [{**d, "type": typ} for d in parse_avahi(out)]
                    if rc != 0 and not found:
                        message = "NETWORK SCAN FAILED"
        finally:
            self.discovering = False
        self.discovered = [d for d in self.discovered if d["type"] != typ] + found
        self._changed()
        return {"servers": found, "message": message}

    async def _fetch_description(self, location: str, timeout: float = 3.0) -> dict | None:
        try:
            status, data = await self.http("GET", location, None, None, timeout=timeout)
            if status != 200:
                return None
            return dlna.parse_description(data, location)
        except (OSError, asyncio.TimeoutError, dlna.DlnaError):
            return None
        except Exception as e:
            if type(e).__name__.startswith(("Client", "Server")):    # aiohttp errors
                return None
            raise

    async def _discover_dlna(self) -> list[dict]:
        try:
            raw = await self.ssdp(dlna.MEDIA_SERVER, 2.5)
        except OSError as e:
            log.info("SSDP search failed: %s", e)
            return []
        seen: dict[str, dict] = {}
        for text in raw:
            r = dlna.parse_ssdp(text)
            if r and r["location"] not in {x["location"] for x in seen.values()}:
                seen[r["location"]] = r
        descs = await asyncio.gather(*(self._fetch_description(loc) for loc in seen))
        out: dict[str, dict] = {}
        for (loc, _r), d in zip(seen.items(), descs):
            if d and d["udn"] not in out:
                out[d["udn"]] = {"type": "dlna", "name": d["name"][:48] or d["model"] or loc, "host": urlparse(loc).hostname or "", "udn": d["udn"],
                                 "location": loc, "model": d["model"]}
        return list(out.values())

    async def shares(self, a: dict) -> list[dict]:
        """The shares (SMB) or exports (NFS) a host offers, for the picker."""
        typ = str(a.get("type") or "").lower()
        host = str(a.get("host") or "").strip()
        if typ not in ("smb", "nfs") or not HOST_RE.match(host):
            raise NasError("ENTER A HOST NAME OR IP ADDRESS")
        try:
            if typ == "nfs":
                rc, out, err = await self.run(["showmount", "-e", "--no-headers", host], timeout=7)
                if rc != 0:
                    raise NasError("CANNOT LIST EXPORTS: " + ("SERVER NOT REACHABLE" if _offline_text(err + out) or "RPC" in err else err.strip()[:40].upper() or "FAILED"))
                return parse_showmount(out)
            user, pw = str(a.get("username") or "").strip(), password_of(a)
            argv, env = ["smbclient", "-L", f"//{host}", "-g"], {}
            if user:
                argv += ["-U", user]
                env["PASSWD"] = pw or ""
                if not pw:
                    argv.append("-N")
            else:
                argv.append("-N")
            rc, out, err = await self.run(argv, env=env, timeout=7)
            shares = parse_smb_shares(out)
            if rc != 0 and not shares:
                raise NasError(smb_error(err + out))
            return shares
        except FileNotFoundError:
            raise NasError("SMBCLIENT IS NOT INSTALLED" if typ == "smb" else "NFS-COMMON IS NOT INSTALLED") from None

    async def _fill_dlna(self, a: dict) -> dict:
        """A DLNA server entered by hand has only its description URL: read the device id and name from it."""
        if str(a.get("type") or "").lower() != "dlna" or a.get("udn"):
            return a
        loc = str(a.get("location") or "").strip()
        u = urlparse(loc)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise NasError("BAD DEVICE ADDRESS")
        d = await self._fetch_description(loc)
        if not d:
            raise NasError("THE MEDIA SERVER DOES NOT ANSWER")
        return {**a, "udn": d["udn"], "name": a.get("name") or d["name"]}

    async def test(self, a: dict) -> dict:
        """Check a server before it is saved: reachable, the share/export exists, the credentials work. Never touches the registry."""
        a = await self._fill_dlna(a)
        s = clean_server(a)
        pw = password_of(a)
        if s["type"] == "dlna":
            d = await self._fetch_description(s["location"])
            if not d:
                raise NasError("THE MEDIA SERVER DOES NOT ANSWER")
            return {"ok": True, "message": "MEDIA SERVER FOUND: " + (d["name"] or s["name"]).upper()[:40]}
        if s["type"] == "nfs":
            exports = await self.shares({"type": "nfs", "host": s["host"]})
            if not any(e["path"] == s["path"] or s["path"].startswith(e["path"].rstrip("/") + "/") for e in exports):
                raise NasError("THE SERVER DOES NOT EXPORT " + s["path"].upper()[:40])
            return {"ok": True, "message": "EXPORT FOUND"}
        argv, env = ["smbclient", f"//{s['host']}/{s['share']}", "-c", "ls", "-g"], {}
        if s["username"]:
            argv += ["-U", s["username"]]
            env["PASSWD"] = pw or ""
            if not pw:
                argv.append("-N")
        else:
            argv.append("-N")
        try:
            rc, out, err = await self.run(argv, env=env, timeout=7)
        except FileNotFoundError:
            raise NasError("SMBCLIENT IS NOT INSTALLED") from None
        if rc != 0:
            raise NasError(smb_error(err + out))
        return {"ok": True, "message": "SHARE OPENED"}

    # ---- add / remove
    async def add(self, a: dict) -> dict:
        a = await self._fill_dlna(a)
        async with self._lock:
            if len(self.servers) >= MAX_SERVERS:
                raise NasError(f"AT MOST {MAX_SERVERS} SERVERS")
            s = clean_server(a)
            pw = password_of(a)
            for o in self.servers:
                if o["type"] == s["type"] and ((s["type"] == "dlna" and o["udn"] == s["udn"]) or (s["type"] == "smb" and (o["host"], o["share"]) == (s["host"], s["share"]))
                                               or (s["type"] == "nfs" and (o["host"], o["path"]) == (s["host"], s["path"]))):
                    raise NasError("THAT SERVER IS ALREADY ADDED")
            base = re.sub(r"[^a-z0-9]+", "-", s["name"].lower()).strip("-")[:16] or s["type"]
            sid, n = base, 1
            while any(o["id"] == sid for o in self.servers) or not ID_RE.match(sid):
                n += 1
                sid = f"{base}-{n}" if ID_RE.match(base) else f"{s['type']}-{n}"
            s["id"] = sid
            if s["type"] == "smb":
                self.secrets.set(sid, pw)
            self.servers.append(s)
            self.status[sid] = {"status": "offline", "error": None}
            self.save()
            self._changed()
        await self._activate(s)
        return {"id": sid}

    async def remove(self, sid: str) -> None:
        async with self._lock:
            s = self.get(sid)
            if s["type"] != "dlna":
                try:
                    async with self._mlock:
                        await self.mpd.call("unmount", mount_name(sid))
                except MpdError as e:
                    log.info("unmount %s: %s", sid, e)
                # the cache file is named after the storage uri, login included: take it with the server
                try:
                    (self.cache_dir / cache_file_name(storage_uri(s, self.secrets.get(sid)))).unlink(missing_ok=True)
                except OSError as e:
                    log.warning("cache file of %s not removed: %s", sid, e.strerror)  # not e: its text carries the file name, login included
            self.secrets.delete(sid)
            self.servers = [o for o in self.servers if o["id"] != sid]
            self.status.pop(sid, None)
            self._retry_at.pop(sid, None)
            self.dlna_objects = {k: v for k, v in self.dlna_objects.items() if k[0] != sid}
            self.save()
            self._changed()

    async def rescan(self, sid: str | None = None) -> dict:
        targets = [self.get(sid)] if sid else list(self.servers)
        n = 0
        for s in targets:
            if s["type"] == "dlna":
                self._dlna_at.pop(s["id"], None)
                await self._check_dlna(s)
                continue
            if not await self._mounted(s):
                await self._activate(s)
                n += 1
                continue
            try:
                async with self._mlock:
                    await self.mpd.call("update", mount_name(s["id"]))
                n += 1
            except MpdError as e:
                self._set(s["id"], "error", self._scrub(s["id"], str(e))[:60].upper())
        if n:
            self.scanning = True
            self._changed()
        return {"started": n}

    # ---- mounts (SMB / NFS through MPD)
    async def _mounts(self) -> dict[str, str]:
        rows = await self.mpd.call("listmounts")
        return {r.get("mount", ""): r.get("storage", "") for r in rows or []}

    async def _mounted(self, s: dict) -> bool:
        try:
            return mount_name(s["id"]) in await self._mounts()
        except MpdError:
            return False

    async def _activate(self, s: dict) -> None:
        """Mount the share in MPD (or check the DLNA server) and set its status; a new mount is scanned straight away."""
        sid = s["id"]
        if s["type"] == "dlna":
            self._dlna_at.pop(sid, None)
            return await self._check_dlna(s)
        async with self._mlock:                      # poll, add and rescan can reach this together: one mount at a time, and no double mount
            await self._activate_locked(s)

    async def _activate_locked(self, s: dict) -> None:
        sid = s["id"]
        try:
            mounts = await self._mounts()
        except MpdError:
            return self._set(sid, "error", "MPD IS NOT RUNNING")
        name = mount_name(sid)
        uri = storage_uri(s, self.secrets.get(sid))
        if name in mounts:
            self._set(sid, "ok")
            return
        try:
            await self.mpd.call("mount", name, uri)
        except MpdError as e:
            msg = self._scrub(sid, str(e))
            low = msg.lower()
            if "unrecognized" in low or "no such storage" in low or "unsupported" in low or "unknown" in low and "uri" in low:
                self._set(sid, "error", "THIS MPD HAS NO " + s["type"].upper() + " SUPPORT")
            elif _offline_text(msg):
                self._set(sid, "offline", "CANNOT REACH THE SERVER")
            else:
                self._set(sid, "error", msg[:60].upper())
            self._retry_at[sid] = self.clock() + RETRY_S
            log.info("mount %s failed: %s", name, msg)
            return
        self._set(sid, "ok")
        try:
            await self.mpd.call("update", name)
            self.scanning = True
            self._changed()
        except MpdError as e:
            log.info("update %s failed: %s", name, e)

    async def _check_dlna(self, s: dict) -> None:
        sid = s["id"]
        if self.clock() < self._dlna_at.get(sid, -1e9):
            return
        self._dlna_at[sid] = self.clock() + DLNA_CHECK_S
        d = await self._fetch_description(s["location"])
        if d is None:                                     # the server may have a new address: look for its UDN on the LAN
            try:
                for dev in await self._discover_dlna():
                    if dev["udn"] == s["udn"]:
                        s["location"], s["host"] = dev["location"], dev["host"]
                        self.save()
                        d = await self._fetch_description(s["location"])
                        break
            except Exception:
                log.exception("dlna re-discovery failed")
        self._set(sid, "ok" if d else "offline", None if d else "THE MEDIA SERVER DOES NOT ANSWER")

    async def poll(self) -> None:
        """Every POLL_S: mount what is not mounted (offline servers are retried every RETRY_S), follow MPD's database update, check DLNA."""
        if not self.servers:
            if self.scanning:
                self.scanning = False
                self._changed()
            return
        mounts = None
        try:
            mounts = await self._mounts()
        except MpdError:
            pass
        for s in list(self.servers):
            sid = s["id"]
            if s["type"] == "dlna":
                await self._check_dlna(s)
            elif mounts is None:
                self._set(sid, "error", "MPD IS NOT RUNNING")
            elif mount_name(sid) in mounts:
                if self.status.get(sid, {}).get("status") != "ok":
                    self._set(sid, "ok")
            elif self.clock() >= self._retry_at.get(sid, -1e9):
                await self._activate(s)
        if mounts is not None:
            try:
                st = await self.mpd.call("status")
                scanning = bool(st.get("updating_db"))
            except MpdError:
                scanning = False
            if scanning != self.scanning:
                self.scanning = scanning
                self._changed()

    # ---- DLNA access
    def dlna(self, sid: str) -> dlna.DlnaClient:
        s = self.get(sid)
        if s["type"] != "dlna":
            raise NasError("NOT A MEDIA SERVER")
        ctl = s.get("control_url")
        if not ctl:
            raise NasError("MEDIA SERVER NOT READY")
        return dlna.DlnaClient(self.http, ctl)

    async def ensure_dlna(self, sid: str) -> dlna.DlnaClient:
        """The ContentDirectory client of a DLNA server (control URL resolved from its description on first use)."""
        s = self.get(sid)
        if s["type"] != "dlna":
            raise NasError("NOT A MEDIA SERVER")
        if not s.get("control_url"):
            d = await self._fetch_description(s["location"])
            if d is None:
                await self._check_dlna(s)
                d = await self._fetch_description(s["location"])
            if d is None:
                raise NasError("THE MEDIA SERVER DOES NOT ANSWER")
            s["control_url"] = d["control_url"]
        return dlna.DlnaClient(self.http, s["control_url"])

    def remember_stream(self, url: str, meta: dict) -> None:
        if len(self.streams) >= STREAMS_MAX:
            self.streams.pop(next(iter(self.streams)))
        self.streams[url] = meta

    # ---- art
    def cover_for(self, song: dict) -> str | None:
        f = song.get("file", "")
        meta = self.streams.get(f)
        if meta:
            return art_url(meta["server"], meta["art"]) if meta.get("art") else None
        if f.startswith(MOUNT_PREFIX) and "/" in f:
            sid, _, rel = f[len(MOUNT_PREFIX):].partition("/")
            return art_url(sid, rel)
        return None

    async def art(self, sid: str, ref: str) -> tuple[bytes, str] | None:
        key = (sid, ref)
        if key in self._art:
            return self._art[key]
        s = self.get(sid)
        data = None
        if s["type"] == "dlna":
            u = urlparse(ref)
            if u.scheme not in ("http", "https") or u.hostname != urlparse(s["location"]).hostname:
                raise NasError("ART FROM ANOTHER HOST")
            try:
                status, body = await self.http("GET", ref, None, None, timeout=6, limit=3_000_000)
            except Exception:
                return None
            data = body if status == 200 else None
        else:
            uri = f"{mount_name(sid)}/{ref}"
            for cmd in ("albumart", "readpicture"):
                data = await self._mpd_picture(cmd, uri)
                if data:
                    break
        if not data:
            return None
        ctype = "image/png" if data[:4] == b"\x89PNG" else "image/gif" if data[:3] == b"GIF" else "image/webp" if data[8:12] == b"WEBP" else "image/jpeg"
        if len(self._art) >= ART_CACHE:
            self._art.pop(next(iter(self._art)))
        self._art[key] = (data, ctype)
        return data, ctype

    async def _mpd_picture(self, cmd: str, uri: str) -> bytes | None:
        buf = b""
        size = None
        while True:
            try:
                r = await self.mpd.call(cmd, uri, len(buf))
            except MpdError:
                return None
            if not r or not r.get("binary"):
                break
            size = int(r.get("size") or 0)
            buf += r["binary"]
            if len(buf) >= size or len(buf) > 3_000_000:
                break
        return buf or None
