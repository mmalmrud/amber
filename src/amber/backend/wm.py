"""Window management through sway IPC (`swaymsg`) and the on-screen keyboard (squeekboard) over D-Bus.

Pure helpers (find_windows, focus_commands, osk_args, parse_visible) are unit-tested; Sway/Osk do the subprocess work.
Shell and app windows live on different workspaces: sway fullscreen is never used (it hides the layer-shell
keyboard); one tiled window per workspace fills the output, and focusing a window also switches to its workspace.
"""
from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

log = logging.getLogger("amber.wm")

SHELL_WS, APP_WS = "1", "2"
# squeekboard: sm.puri.OSK0 on the session bus (SetVisible b, property Visible)
OSK_ARGS = ["--user", "--timeout=3"]
OSK_TARGET = ["sm.puri.OSK0", "/sm/puri/OSK0", "sm.puri.OSK0"]


def osk_args(action: str) -> list[str]:
    """busctl arguments for show/hide (toggle needs the current state first: see osk())."""
    if action not in ("show", "hide"):
        raise ValueError(f"unknown osk action {action!r}")
    return [*OSK_ARGS, "call", *OSK_TARGET, "SetVisible", "b", "true" if action == "show" else "false"]


def parse_visible(out: str) -> bool | None:
    """`busctl get-property` prints `b true` / `b false`."""
    parts = out.split()
    return {"true": True, "false": False}.get(parts[-1]) if len(parts) == 2 and parts[0] == "b" else None


def find_windows(tree: dict, pattern: str) -> list[dict]:
    """All windows (leaf containers) whose app_id (or XWayland class) matches the regex, in tree order."""
    rx, out = re.compile(pattern), []

    def walk(n: dict) -> None:
        kids = (n.get("nodes") or []) + (n.get("floating_nodes") or [])
        if not kids and n.get("type") in ("con", "floating_con") and (n.get("pid") or n.get("app_id") or n.get("window_properties")):
            ident = n.get("app_id") or (n.get("window_properties") or {}).get("class") or ""
            if rx.search(ident):
                out.append({"con_id": n["id"], "app_id": ident, "name": n.get("name"), "focused": n.get("focused", False)})
        for k in kids:
            walk(k)
    walk(tree)
    return out


def app_ids(tree: dict) -> list[str]:
    return [w["app_id"] for w in find_windows(tree, "")]


def focus_commands(con_id: int, workspace: str) -> list[str]:
    """sway commands that put a window on its workspace and focus it (no sway fullscreen: it hides the keyboard)."""
    return [f"[con_id={con_id}] move container to workspace {workspace}", f"[con_id={con_id}] focus"]


class SwayUnavailable(RuntimeError):
    """No sway IPC socket (sway is not up yet, e.g. the backend starts before the login session's compositor)."""


def find_sway_socket(uid: int | None = None, run_dir: str | os.PathLike | None = None) -> tuple[str | None, str | None]:
    """(SWAYSOCK, WAYLAND_DISPLAY) for the login user's sway session. The backend runs as a system service, so SWAYSOCK is not in its
    environment: look in /run/user/<uid> for sway-ipc.<uid>.<pid>.sock (the newest one, by mtime: a crashed sway can leave an old
    file behind) and wayland-N. Called again on every swaymsg, so a sway that starts or restarts later is found."""
    run = Path(run_dir) if run_dir else Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid if uid is not None else os.getuid()}")

    def newest(pattern: str) -> list[str]:
        out = []
        for p in glob.glob(str(run / pattern)):
            try:
                out.append((os.stat(p).st_mtime, p))
            except OSError:
                pass
        return [p for _, p in sorted(out)]
    socks = newest("sway-ipc.*.sock")
    wl = sorted(p for p in glob.glob(str(run / "wayland-*")) if not p.endswith(".lock"))
    return (socks[-1] if socks else None, Path(wl[0]).name if wl else None)


class Sway:
    def __init__(self, cfg_get):
        self.cfg_get = cfg_get                       # callable: dotted key -> value (live settings)

    def _env(self) -> dict[str, str]:
        sock, wl = find_sway_socket()
        env = dict(os.environ)
        env.pop("SWAYSOCK", None)                    # a stale inherited value must not win over the live socket
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        if sock:
            env["SWAYSOCK"] = sock
        if wl:
            env.setdefault("WAYLAND_DISPLAY", wl)
        return env

    async def msg(self, *args: str, timeout: float = 5.0) -> str:
        env = self._env()
        if "SWAYSOCK" not in env:
            raise SwayUnavailable("sway is not running (no sway-ipc socket)")     # do not spawn swaymsg just to have it fail
        proc = await asyncio.create_subprocess_exec("swaymsg", *args, env=env,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except asyncio.TimeoutError:
            proc.kill()
            raise RuntimeError(f"swaymsg {args} timed out") from None
        if proc.returncode != 0:
            raise RuntimeError(f"swaymsg {args} failed ({proc.returncode}): {err.decode().strip()}")
        log.debug("swaymsg %s -> %s", args, out.decode().strip()[:200])
        return out.decode()

    async def tree(self) -> dict:
        return json.loads(await self.msg("-t", "get_tree", "-r"))

    async def windows(self, pattern: str) -> list[dict]:
        tree = await self.tree()
        found = find_windows(tree, pattern)
        log.info("windows matching %r: %s (all app_ids: %s)", pattern, found, app_ids(tree))
        return found

    async def focus_window(self, pattern: str, workspace: str) -> bool:
        found = await self.windows(pattern)
        if not found:
            return False
        for cmd in focus_commands(found[0]["con_id"], workspace):
            await self.msg(cmd)
        return True

    async def launch(self, command: str, pattern: str, workspace: str, wait_s: float = 15.0) -> bool:
        """Focus the existing window, or `swaymsg exec` the command and focus the window once it appears."""
        if await self.focus_window(pattern, workspace):
            return True
        log.info("no window matches %r, starting: %s", pattern, command)
        await self.msg("exec", command)
        loop = asyncio.get_running_loop()
        end = loop.time() + wait_s
        while loop.time() < end:
            await asyncio.sleep(0.5)
            if await self.focus_window(pattern, workspace):
                return True
        log.warning("window matching %r did not appear within %.0fs (check app_id patterns in apps.*)", pattern, wait_s)
        return False


def session_bus_env() -> dict[str, str]:
    env = dict(os.environ)
    rt = env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={rt}/bus")
    return env


async def _busctl(*args: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec("busctl", *args, env=session_bus_env(),
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), 5.0)
    except asyncio.TimeoutError:
        proc.kill()
        return 1, "", "busctl timed out"
    return proc.returncode, out.decode(), err.decode().strip()


async def osk(action: str) -> bool:
    """Show/hide/toggle squeekboard. False if the call failed (not running, no session bus)."""
    if action == "toggle":
        rc, out, err = await _busctl(*OSK_ARGS, "get-property", *OSK_TARGET, "Visible")
        vis = parse_visible(out) if rc == 0 else None
        if vis is None:
            log.warning("osk toggle: cannot read Visible (exit %s) %s", rc, err)
            return False
        action = "hide" if vis else "show"
    rc, _, err = await _busctl(*osk_args(action))
    if rc != 0:
        log.warning("osk %s: busctl exit %s %s", action, rc, err)
        return False
    log.info("osk %s", action)
    return True


def tilde(p: Any) -> str:
    return str(Path(str(p)).expanduser())


class Desktop:
    """What the controller calls: the sign-in window, home and keyboard. cfg() returns the effective settings dict."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.sway = Sway(lambda: self.cfg())

    async def open_login(self) -> bool:
        """Spotify Web API sign-in: an app window on the panel; the page redirects to accounts.spotify.com and back."""
        a = self.cfg()["apps"]
        spec = a["spotify_login"]
        return await self.sway.launch(f"{tilde(a['launcher'])} --app={spec['url']}", spec["app_id"], APP_WS)

    async def close_login(self) -> bool:
        found = await self.sway.windows(self.cfg()["apps"]["spotify_login"]["app_id"])
        for w in found:
            await self.sway.msg(f"[con_id={w['con_id']}] kill")
        return bool(found)

    async def home(self) -> bool:
        await self.osk("hide")
        ok = await self.sway.focus_window(self.cfg()["apps"]["shell"]["app_id"], SHELL_WS)
        if not ok:
            log.warning("app.home: shell window not found (check apps.shell.app_id)")
        return ok

    async def osk(self, action: str) -> bool:
        return await osk(action)

    async def reveal_shell(self) -> bool:
        """The shell window starts invisible (system/home/.config/sway/config: opacity 0, so Chromium's blank first frame is never
        shown); the page reports `shell.ready` after its first paint and this makes it visible."""
        pattern = self.cfg()["apps"]["shell"]["app_id"]
        out = await self.sway.msg(f'[app_id="{pattern}"] opacity 1')
        try:
            ok = all(r.get("success") for r in json.loads(out))
        except (ValueError, AttributeError, TypeError):
            ok = False
        if not ok:                                   # swaymsg exits 0 even when no window matched (shell.sh reveals it after 20 s)
            log.warning("shell window not revealed: sway matched no window (%s)", out.strip()[:120])
            return False
        log.info("shell window revealed")
        return True

    async def display(self, on: bool) -> bool:
        """Real screen blanking: sway DPMS for every output (HDMI signal off: the panel cuts its backlight). Touch
        keeps working while the outputs are off, and the first touch wakes them (the shell swallows that tap)."""
        await self.sway.msg("output", "*", "power", "on" if on else "off")
        return True

    def player_env(self) -> dict[str, str]:
        """Environment for mpv: the login user's sway/Wayland session and PipeWire socket."""
        return self.sway._env()

    async def show_player(self) -> bool:
        """The YouTube mpv window (app_id amber-mpv) onto the app workspace, focused. mpv may map it a moment before it is configured."""
        for _ in range(10):
            if await self.sway.focus_window(r"^amber-mpv$", APP_WS):
                return True
            await asyncio.sleep(0.3)
        log.warning("mpv window (app_id amber-mpv) did not appear")
        return False


class MockDesktop:
    def __init__(self):
        self.calls: list[tuple] = []

    async def open_login(self) -> bool:
        self.calls.append(("open_login",))
        return True

    async def close_login(self) -> bool:
        self.calls.append(("close_login",))
        return True

    async def home(self) -> bool:
        self.calls.append(("home",))
        return True

    async def display(self, on: bool) -> bool:
        self.calls.append(("display", on))
        return True

    async def reveal_shell(self) -> bool:
        self.calls.append(("reveal_shell",))
        return True

    async def show_player(self) -> bool:
        self.calls.append(("show_player",))
        return True

    async def osk(self, action: str) -> bool:
        if action not in ("show", "hide", "toggle"):
            raise ValueError(f"unknown osk action {action!r}")
        self.calls.append(("osk", action))
        return True
