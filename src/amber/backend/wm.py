"""Window management through sway IPC (`swaymsg`) and the on-screen keyboard (wvkbd) by signal.

Pure helpers (find_windows, focus_commands, osk_signal) are unit-tested; Sway/Osk do the subprocess work.
Shell and app windows live on different workspaces: sway allows one fullscreen window per workspace, so
focusing a window also switches to its workspace.
"""
from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import re
import signal
from pathlib import Path
from typing import Any

log = logging.getLogger("amber.wm")

SHELL_WS, APP_WS = "1", "2"
# wvkbd: SIGUSR1 hide, SIGUSR2 show, SIGRTMIN toggle
OSK_SIGNALS = {"hide": int(signal.SIGUSR1), "show": int(signal.SIGUSR2), "toggle": int(signal.SIGRTMIN)}


def osk_signal(action: str) -> int:
    try:
        return OSK_SIGNALS[action]
    except KeyError:
        raise ValueError(f"unknown osk action {action!r}") from None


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


def focus_commands(con_id: int, workspace: str, fullscreen: bool = True) -> list[str]:
    """sway commands that put a window on its workspace, fullscreen, and focused."""
    cmds = [f"[con_id={con_id}] move container to workspace {workspace}"]
    if fullscreen:
        cmds.append(f"[con_id={con_id}] fullscreen enable")
    cmds.append(f"[con_id={con_id}] focus")
    return cmds


def find_sway_socket(uid: int | None = None) -> tuple[str | None, str | None]:
    """(SWAYSOCK, WAYLAND_DISPLAY) for the login user's sway session, from /run/user/<uid>."""
    run = Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid if uid is not None else os.getuid()}")
    socks = sorted(glob.glob(str(run / "sway-ipc.*.sock")))
    wl = sorted(p for p in glob.glob(str(run / "wayland-*")) if not p.endswith(".lock"))
    return (socks[-1] if socks else None, Path(wl[0]).name if wl else None)


class Sway:
    def __init__(self, cfg_get):
        self.cfg_get = cfg_get                       # callable: dotted key -> value (live settings)

    def _env(self) -> dict[str, str]:
        sock, wl = find_sway_socket()
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        if sock:
            env["SWAYSOCK"] = sock
        if wl:
            env.setdefault("WAYLAND_DISPLAY", wl)
        return env

    async def msg(self, *args: str, timeout: float = 5.0) -> str:
        proc = await asyncio.create_subprocess_exec("swaymsg", *args, env=self._env(),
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

    async def focus_window(self, pattern: str, workspace: str, fullscreen: bool = True) -> bool:
        found = await self.windows(pattern)
        if not found:
            return False
        for cmd in focus_commands(found[0]["con_id"], workspace, fullscreen):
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


async def osk(action: str, process: str = "wvkbd-mobintl") -> bool:
    """Signal the running keyboard. False if no such process (pkill exit 1)."""
    sig = osk_signal(action)
    proc = await asyncio.create_subprocess_exec("pkill", f"-{sig}", "-x", process,
                                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await proc.communicate()
    if proc.returncode != 0:
        log.warning("osk %s: pkill -%d -x %s exit %s %s", action, sig, process, proc.returncode, err.decode().strip())
        return False
    log.info("osk %s (signal %d)", action, sig)
    return True


def tilde(p: Any) -> str:
    return str(Path(str(p)).expanduser())


class Desktop:
    """What the controller calls: apps, home and keyboard. cfg() returns the effective settings dict."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.sway = Sway(lambda: self.cfg())

    async def launch(self, app: str) -> bool:
        a = self.cfg()["apps"]
        spec = a[app]
        cmd = f"{tilde(a['launcher'])} --app={spec['url']}"
        return await self.sway.launch(cmd, spec["app_id"], APP_WS)

    async def home(self) -> bool:
        await self.osk("hide")
        ok = await self.sway.focus_window(self.cfg()["apps"]["shell"]["app_id"], SHELL_WS)
        if not ok:
            log.warning("app.home: shell window not found (check apps.shell.app_id)")
        return ok

    async def osk(self, action: str) -> bool:
        return await osk(action, self.cfg()["apps"]["osk"]["process"])


class MockDesktop:
    def __init__(self):
        self.calls: list[tuple] = []

    async def launch(self, app: str) -> bool:
        self.calls.append(("launch", app))
        log.info("mock-hw: would launch %s", app)
        return True

    async def home(self) -> bool:
        self.calls.append(("home",))
        return True

    async def osk(self, action: str) -> bool:
        osk_signal(action)
        self.calls.append(("osk", action))
        return True
