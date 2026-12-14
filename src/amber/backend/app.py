"""aiohttp application: static shell, /api/state, /api/settings, /ws, Spotify sign-in pages, /cal stub, mock-hw helpers."""
from __future__ import annotations

import collections
import asyncio
import json
import html
import logging
import time

from aiohttp import WSCloseCode, WSMsgType, web

from amber import paths
from amber.backend import roomcorr as rc_mod
from amber.backend.controller import Client, CommandError, Controller
from amber.backend.spotify_api import SpotifyApiError

log = logging.getLogger("amber.app")
CTRL = web.AppKey("controller", Controller)
ORIGINS = web.AppKey("allowed_origins", tuple)
LOG_TIMES = web.AppKey("log_times", collections.deque)
LOCAL_ORIGINS = ("http://127.0.0.1:8080", "http://localhost:8080")


@web.middleware
async def no_cache(request: web.Request, handler):
    resp = await handler(request)
    resp.headers.setdefault("Cache-Control", "no-cache")
    return resp


async def api_state(request: web.Request) -> web.Response:
    return web.json_response(request.app[CTRL].snapshot())


async def api_settings(request: web.Request) -> web.Response:
    return web.json_response(request.app[CTRL].settings_payload())


async def api_dsp_stats(request: web.Request) -> web.Response:
    """Counters of the DSP apply strategy (sent / skipped / restarts / ducks / last set_config ms), for verification."""
    return web.json_response(request.app[CTRL].dsp_stats)


LOG_LIMIT = 30                                   # shell log lines per minute (a reload loop must not flood the journal)


async def api_log(request: web.Request) -> web.Response:
    """POST /api/log: the shell's boot watchdog reports why it is about to reload (failed module, startup exception, no first render).
    Lands in the journal as one WARNING line; same-origin only, small, rate limited."""
    origin = request.headers.get("Origin")
    if origin is not None and origin not in request.app[ORIGINS]:
        return web.Response(status=403, text="origin not allowed")
    now = time.monotonic()
    recent = request.app[LOG_TIMES]
    while recent and now - recent[0] > 60:
        recent.popleft()
    if len(recent) >= LOG_LIMIT:
        return web.Response(status=429)
    recent.append(now)
    body = await request.content.read(4096)
    try:
        d = json.loads(body.decode("utf-8", "replace"))
        d = d if isinstance(d, dict) else {"detail": str(d)}
    except ValueError:
        d = {"detail": body.decode("utf-8", "replace")}
    clean = {str(k)[:20]: str(v).replace("\n", " ")[:600] for k, v in list(d.items())[:8]}
    log.warning("shell %s: %s", clean.pop("kind", "log"), " ".join(f"{k}={v!r}" for k, v in clean.items()))
    return web.Response(status=204)


PAGE_CSS = ("body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#000;"
            "color:#ffb000;font:28px/1.4 monospace;text-align:center}small{display:block;color:#a06a00;font-size:18px;margin-top:12px}")


def _page(title: str, detail: str = "") -> web.Response:
    body = f"<!doctype html><meta charset=utf-8><title>amber</title><style>{PAGE_CSS}</style><div>{html.escape(title)}" \
           f"<small>{html.escape(detail)}</small></div><script>setTimeout(()=>window.close(),2500)</script>"
    return web.Response(text=body, content_type="text/html", headers={"Cache-Control": "no-store"})


async def spotify_login(request: web.Request) -> web.Response:
    try:
        url = request.app[CTRL].spotify_web.begin_login()
    except SpotifyApiError as e:
        return _page("Sign-in unavailable", str(e))
    raise web.HTTPFound(url)


async def spotify_callback(request: web.Request) -> web.Response:
    q = request.query
    ok, msg = await request.app[CTRL].spotify_callback(q.get("state"), q.get("code"), q.get("error"))
    return _page("Signed in — returning…") if ok else _page("Sign-in failed", msg)


async def nas_art(request: web.Request) -> web.Response:
    """Cover art of a NAS track: MPD albumart/readpicture for a share, the albumArtURI (same host as the server only) for DLNA."""
    q = request.query
    try:
        got = await request.app[CTRL].nas.art(q.get("s", ""), q.get("u", ""))
    except Exception as e:                       # unknown server, foreign host, MPD down: no cover
        log.info("nas art: %s", e)
        got = None
    if not got:
        return web.Response(status=404)
    return web.Response(body=got[0], content_type=got[1], headers={"Cache-Control": "max-age=3600"})


async def cal(request: web.Request) -> web.Response:
    """Room-correction mic calibration upload on the local server too (the phone uses the LAN listener, see roomcorr.py)."""
    rc = request.app[CTRL].roomcorr
    if rc is None:
        return web.Response(status=404, text="calibration upload window is not open")
    return await rc.cal_http(request)


async def index(request: web.Request) -> web.StreamResponse:
    f = paths.SHELL_DIR / "index.html"
    if not f.is_file():
        return web.Response(status=404, text="shell/index.html not found")
    return web.FileResponse(f)


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    ctrl = request.app[CTRL]
    origin = request.headers.get("Origin")
    if origin is not None and origin not in request.app[ORIGINS]:   # a web page on another site must not drive the amp
        log.warning("rejected websocket from origin %r", origin)
        return web.Response(status=403, text="origin not allowed")
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    client = Client(ws)
    ctrl.clients.add(client)
    tasks: set[asyncio.Task] = set()
    try:
        await ws.send_str(json.dumps({"type": "state", "data": ctrl.snapshot()}))
        await ws.send_str(json.dumps({"type": "settings", "data": ctrl.settings_payload()}))
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            t = asyncio.create_task(_run_message(ctrl, client, msg.data))   # one slow command must not block the socket
            tasks.add(t)
            t.add_done_callback(tasks.discard)
    finally:
        for t in list(tasks):
            t.cancel()
        ctrl.clients.discard(client)
        if client.grab:
            ctrl.changed()
    return ws


SLOW_CMD_S = 10.0


async def _run_message(ctrl: Controller, client: Client, text: str) -> None:
    """Run one incoming message as its own task: warn when it takes over SLOW_CMD_S, survive a closed socket.
    Commands may overlap; volume writes are serialized in the controller, the rest are independent or absolute."""
    work = asyncio.ensure_future(_handle_message(ctrl, client, text))
    try:
        while True:
            done, _ = await asyncio.wait({work}, timeout=SLOW_CMD_S)
            if done:
                break
            log.warning("command still running after %.0f s: %s", SLOW_CMD_S, text[:200])
        if not work.cancelled():
            work.result()
    except asyncio.CancelledError:
        work.cancel()
        raise
    except (ConnectionResetError, RuntimeError) as e:          # the socket closed before the reply
        log.debug("reply not sent, socket closed (%s)", e)
    except Exception:
        log.exception("message handling failed")


async def _handle_message(ctrl: Controller, client: Client, text: str) -> None:
    try:
        msg = json.loads(text)
        if msg.get("type") != "cmd":
            raise ValueError("expected a cmd message")
        mid, cmd = msg.get("id"), msg["cmd"]
    except (ValueError, KeyError, AttributeError) as e:
        await client.ws.send_str(json.dumps({"type": "reply", "id": None, "ok": False, "error": f"bad message: {e}"}))
        return
    try:
        result = await ctrl.handle_cmd(client, cmd, msg.get("args") or {})
        reply = {"type": "reply", "id": mid, "ok": True, "result": result}
    except CommandError as e:
        reply = {"type": "reply", "id": mid, "ok": False, "error": str(e)}
        if e.params:
            reply.update(key=e.key, params=e.params)       # the English template and its values, so the shell can translate
    except Exception as e:                       # a bug must not kill the socket
        log.exception("command %s failed", cmd)
        reply = {"type": "reply", "id": mid, "ok": False, "error": f"internal error: {e}"}
    await client.ws.send_str(json.dumps(reply))


# --- mock-hardware helpers (only registered with --mock-hw)
async def mock_input(request: web.Request) -> web.Response:
    ctrl = request.app[CTRL]
    name = request.match_info["name"]
    q = request.query
    if name == "encoder":
        await ctrl.on_input("encoder", int(q.get("delta", "1")))
    elif name in ("push", "long"):
        await ctrl.on_input(name, None)
    elif name == "headphones":
        await ctrl.on_input("headphones", q.get("on", "1") in ("1", "true", "on"))
    elif name == "clip":
        ctrl.camilla.clipped += 5
    elif name == "audio":
        ctrl.camilla.rms_db = float(q.get("db", "-30"))
    else:
        return web.Response(status=404, text="unknown mock input")
    return web.json_response(ctrl.snapshot())


def create_app(ctrl: Controller, *, mock: bool = False, allowed_origins: tuple = LOCAL_ORIGINS) -> web.Application:
    app = web.Application(middlewares=[no_cache])
    app[CTRL] = ctrl
    app[ORIGINS] = tuple(allowed_origins)
    app[LOG_TIMES] = collections.deque()
    app.router.add_get("/", index)
    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/settings", api_settings)
    app.router.add_get("/api/dsp-stats", api_dsp_stats)
    app.router.add_post("/api/log", api_log)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/spotify/login", spotify_login)
    app.router.add_get("/spotify/callback", spotify_callback)
    app.router.add_get("/nas/art", nas_art)
    app.router.add_route("*", "/cal", cal)
    app.router.add_route("*", "/cal/{tail:.*}", cal)
    if mock:
        app.router.add_post("/mock/{name}", mock_input)
    if paths.SHELL_DIR.is_dir():
        app.router.add_static("/", paths.SHELL_DIR, follow_symlinks=False)

    async def on_start(app):
        await ctrl.start()

    async def on_stop(app):
        await ctrl.stop()

    async def on_shutdown(app):
        # close every websocket first (going away): aiohttp would otherwise wait for the pages to hang up, and the shell
        # learns at once that the backend is restarting (it shows RESTARTING instead of waiting for a heartbeat)
        await asyncio.gather(*(c.ws.close(code=WSCloseCode.GOING_AWAY, message=b"restarting") for c in list(ctrl.clients)),
                             return_exceptions=True)

    app.on_startup.append(on_start)
    app.on_shutdown.append(on_shutdown)
    app.on_cleanup.append(on_stop)
    return app
