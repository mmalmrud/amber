"""Spotify Web API: PKCE, token store/refresh, 401/429 handling, compact mappers, routes (fake token + API server)."""
import asyncio
import json
import os
import stat
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from amber.backend import spotify_api as sa
from amber.backend.app import create_app
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd

FIX = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "spotify-api.json").read_text())
REDIRECT = "http://127.0.0.1:8080/spotify/callback"


# ------------------------------------------------------------------ pure helpers
def test_pkce_challenge_rfc7636_vector():
    assert sa.challenge_for("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"


def test_verifier_and_state_shape():
    v = sa.make_verifier()
    assert 43 <= len(v) <= 128 and set(v) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    assert sa.make_verifier() != v and sa.make_state() != sa.make_state()


def test_load_env(tmp_path):
    f = tmp_path / "spotify.env"
    f.write_text("# c\nSPOTIFY_CLIENT_ID='abc'\nSPOTIFY_REDIRECT_URI=http://x/cb\n\nbad line\n")
    assert sa.load_env(f) == {"SPOTIFY_CLIENT_ID": "abc", "SPOTIFY_REDIRECT_URI": "http://x/cb"}
    assert sa.load_env(tmp_path / "none") == {}


def test_pick_image():
    imgs = [{"url": "L", "width": 640}, {"url": "M", "width": 300}, {"url": "S", "width": 64}]
    assert sa.pick_image(imgs) == "M"                                       # smallest >= 160
    assert sa.pick_image([{"url": "a", "width": 64}, {"url": "b", "width": 100}]) == "b"   # else largest
    assert sa.pick_image([{"url": "u", "width": None}]) == "u" and sa.pick_image([]) is None and sa.pick_image(None) is None


def test_compact_mappers_on_fixtures():
    pls = [sa.compact(x) for x in FIX["playlists"]["items"]]
    assert pls[0] == {"uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M", "id": "37i9dQZF1DXcBWIGoYBM5M", "type": "playlist", "name": "Evening Jazz",
                      "subtitle": "Wizzler · 42 tracks", "image": "https://i.scdn.co/image/pl640"}
    assert pls[1]["subtitle"] == "Spotify · 7 tracks" and pls[1]["image"] is None          # old `tracks` shape, no images
    t = sa.playlist_entry(FIX["playlist_items"]["items"][0])
    assert t == {"uri": "spotify:track:4uLU6hMCjMI75M1A2tKUQC", "id": "4uLU6hMCjMI75M1A2tKUQC", "type": "track", "name": "So What",
                 "subtitle": "Miles Davis, John Coltrane", "image": "https://i.scdn.co/image/b300", "duration_ms": 562000}
    assert sa.playlist_entry(FIX["playlist_items"]["items"][1]) is None                    # removed track (null)
    assert sa.playlist_entry(FIX["playlist_items"]["items"][2])["name"] == "Old shape"     # old `track` key
    assert sa.compact({"uri": "spotify:local:a:b:c:1", "is_local": True, "type": "track"}) is None
    art = sa.compact(FIX["following"]["artists"]["items"][0])
    assert art["subtitle"] == "cool jazz, bebop" and "duration_ms" not in art
    assert sa.header(FIX["album"]) | {"image": 0} == {**sa.compact(FIX["album"]), "total_tracks": 5, "year": "1959", "image": 0}


def test_page_wrapper():
    p = sa.page(FIX["playlists"], [], 0)
    assert (p["total"], p["next_offset"]) == (51, 2)
    assert sa.page(FIX["playlist_items"], [], 0)["next_offset"] is None


# ------------------------------------------------------------------ fake Spotify (accounts + API)
class Fake:
    def __init__(self):
        self.token_calls: list[dict] = []
        self.api_calls: list[tuple[str, str]] = []              # (path, bearer)
        self.queue: list[tuple[int, dict]] = []                 # forced API responses (status, headers)
        self.expire = 3600
        self.token_status = 200
        self.counter = 0
        self.routes: dict[str, object] = {
            "/v1/me": FIX["me"], "/v1/me/playlists": FIX["playlists"], "/v1/me/tracks": FIX["saved_tracks"],
            "/v1/me/albums": FIX["saved_albums"], "/v1/me/following": FIX["following"],
            "/v1/me/player/recently-played": FIX["recent"], "/v1/search": FIX["search"],
            "/v1/playlists/37i9dQZF1DXcBWIGoYBM5M": {**FIX["playlists"]["items"][0]},
            "/v1/playlists/37i9dQZF1DXcBWIGoYBM5M/items": FIX["playlist_items"],
            "/v1/albums/al1": FIX["album"], "/v1/albums/al1/tracks": FIX["album_tracks"],
            "/v1/albums/al3": {"id": "al3", "uri": "spotify:album:al3", "type": "album", "name": "Giant Steps", "images": []},
        }
        self.status_for: dict[str, int] = {}
        self.transfer_lands = True
        self.player_calls: list[tuple[str, str, dict, object]] = []   # (method, path, query, json body)
        self.player_status: list[tuple[int, str]] = []                # forced answers for the next player calls
        self.routes["/v1/me/player"] = {"device": {"id": "dev1", "name": "Amber", "is_active": True}, "is_playing": False}   # Amber is the active device
        self.routes["/v1/me/player/devices"] = {"devices": [{"id": "dev1", "name": "Amber", "is_active": False}, {"id": "dev2", "name": "Phone"}]}

    async def token(self, request):
        form = dict(await request.post())
        self.token_calls.append(form)
        if self.token_status != 200:
            return web.json_response({"error": "invalid_grant", "error_description": "Refresh token revoked"}, status=self.token_status)
        self.counter += 1
        out = {"access_token": f"AT{self.counter}", "token_type": "Bearer", "expires_in": self.expire,
               "scope": "user-library-read playlist-read-private user-read-playback-state user-modify-playback-state"}
        if form["grant_type"] == "authorization_code":
            out["refresh_token"] = "RT1"
        return web.json_response(out)

    async def player(self, request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        self.player_calls.append((request.method, request.path, dict(request.query), body))
        if request.method == "PUT" and request.path == "/v1/me/player" and isinstance(body, dict) and not self.player_status and self.transfer_lands:
            self.routes["/v1/me/player"] = {"device": {"id": body["device_ids"][0], "is_active": True}, "is_playing": body["play"]}   # the transfer lands
        if self.player_status:
            status, reason, *message = self.player_status.pop(0)
            err = {"status": status, "message": message[0] if message else "forced"}
            if reason:
                err["reason"] = reason
            return web.json_response({"error": err}, status=status)
        return web.Response(status=204)

    async def api(self, request):
        self.api_calls.append((request.path, request.headers.get("Authorization", "")))
        if self.queue:
            status, headers = self.queue.pop(0)
            return web.json_response({"error": {"status": status, "message": "forced"}}, status=status, headers=headers)
        if request.path in self.status_for:
            return web.json_response({"error": {"status": self.status_for[request.path], "message": "nope"}}, status=self.status_for[request.path])
        if request.path == "/v1/me/playlists" and request.query.get("offset", "0") != "0":
            return web.json_response({**FIX["playlists"], "items": [], "next": None})          # the fixture has a single real page
        if request.path not in self.routes:
            return web.json_response({"error": {"status": 404, "message": "not found"}}, status=404)
        if self.routes[request.path] is None:
            return web.Response(status=204)                                  # e.g. GET /me/player with no active device
        return web.json_response(self.routes[request.path])


@pytest_asyncio.fixture
async def fake():
    f = Fake()
    app = web.Application()
    app.router.add_post("/api/token", f.token)
    app.router.add_get("/v1/{tail:.*}", f.api)
    app.router.add_put("/v1/me/player", f.player)
    app.router.add_put("/v1/me/player/{tail:.*}", f.player)
    app.router.add_post("/v1/me/player/{tail:.*}", f.player)
    srv = TestServer(app)
    await srv.start_server()
    f.base = str(srv.make_url("")).rstrip("/")
    yield f
    await srv.close()


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def env_file(env):
    (env / "data" / "secrets").mkdir(parents=True)
    f = env / "data" / "secrets" / "spotify.env"
    f.write_text(f"SPOTIFY_CLIENT_ID=cid123\nSPOTIFY_REDIRECT_URI={REDIRECT}\n")
    return f


def make_web(fake, env, clock=None, sleeps=None):
    async def sleep(s):
        sleeps.append(s)
    return sa.SpotifyWeb(token_url=fake.base + "/api/token", authorize_url=fake.base + "/authorize", api_base=fake.base + "/v1",
                         clock=clock or Clock(), sleep=sleep if sleeps is not None else asyncio.sleep)


async def sign_in(web_, fake):
    url = web_.begin_login()
    q = parse_qs(urlparse(url).query)
    await web_.finish_login(q["state"][0], "CODE")
    return q


# ------------------------------------------------------------------ login flow
@pytest.mark.asyncio
async def test_authorize_url_and_code_exchange(fake, env, env_file):
    w = make_web(fake, env)
    try:
        q = await sign_in(w, fake)
        assert q["client_id"] == ["cid123"] and q["response_type"] == ["code"] and q["redirect_uri"] == [REDIRECT]
        assert q["code_challenge_method"] == ["S256"] and "client_secret" not in q
        assert set(q["scope"][0].split()) == set(sa.SCOPES) and "user-read-private" not in q["scope"][0]
        call = fake.token_calls[0]
        assert call["grant_type"] == "authorization_code" and call["code"] == "CODE" and call["client_id"] == "cid123"
        assert "client_secret" not in call and call["redirect_uri"] == REDIRECT
        assert sa.challenge_for(call["code_verifier"]) == q["code_challenge"][0]       # verifier matches the challenge sent earlier
        tok = json.loads(w.store.path.read_text())
        assert tok["refresh_token"] == "RT1" and tok["access_token"] == "AT1" and tok["expires_at"] == 1_003_600.0
        assert stat.S_IMODE(os.stat(w.store.path).st_mode) == 0o600
        assert w.signed_in and w.display_name == "Wizzler" and w.status()["scopes"] == ["playlist-read-private", "user-library-read", "user-modify-playback-state", "user-read-playback-state"]
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_state_validation(fake, env, env_file):
    now = Clock()
    w = make_web(fake, env, now)
    try:
        url = w.begin_login()
        state = parse_qs(urlparse(url).query)["state"][0]
        with pytest.raises(sa.SpotifyApiError):
            await w.finish_login("wrong", "CODE")
        with pytest.raises(sa.SpotifyApiError):
            await w.finish_login(None, "CODE")
        assert fake.token_calls == []
        now.t += 601                                              # expired
        with pytest.raises(sa.SpotifyApiError, match="expired"):
            await w.finish_login(state, "CODE")
        state = parse_qs(urlparse(w.begin_login()).query)["state"][0]
        await w.finish_login(state, "CODE")
        with pytest.raises(sa.SpotifyApiError):                   # one-shot
            await w.finish_login(state, "CODE")
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_missing_config_is_a_readable_error(fake, env):
    w = make_web(fake, env)
    with pytest.raises(sa.SpotifyApiError, match="spotify.env"):
        w.begin_login()


@pytest.mark.asyncio
async def test_refresh_60s_before_expiry_keeps_refresh_token(fake, env, env_file):
    now = Clock()
    w = make_web(fake, env, now)
    try:
        await sign_in(w, fake)
        n = len(fake.token_calls)
        now.t += 3600 - 61
        await w._get("x", "/me/tracks")
        assert len(fake.token_calls) == n                          # still fresh
        now.t += 2                                                 # inside the 60 s margin
        await w._get("y", "/me/playlists")
        assert fake.token_calls[-1] == {"grant_type": "refresh_token", "refresh_token": "RT1", "client_id": "cid123"}
        assert fake.api_calls[-1][1] == "Bearer AT2"
        tok = json.loads(w.store.path.read_text())
        assert tok["access_token"] == "AT2" and tok["refresh_token"] == "RT1" and tok["scope"]   # old refresh token + scope kept
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_401_refreshes_once_and_retries(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        fake.queue = [(401, {})]
        d = await w.playlists()
        assert d["total"] == 51
        paths = [(p, a) for p, a in fake.api_calls if p == "/v1/me/playlists"]
        assert [a for _, a in paths] == ["Bearer AT1", "Bearer AT2", "Bearer AT2"]     # + page 2 (the list is read whole for the activity ordering)
        fake.queue = [(401, {}), (401, {})]                         # a second 401 is not retried again
        with pytest.raises(sa.SpotifyApiError) as e:
            await w.saved_tracks()
        assert e.value.status == 401
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_revoked_refresh_token_signs_out(fake, env, env_file):
    now = Clock()
    w = make_web(fake, env, now)
    try:
        await sign_in(w, fake)
        now.t += 4000
        fake.token_status = 400
        with pytest.raises(sa.NotSignedIn):
            await w.playlists()
        assert not w.signed_in and not w.store.path.exists()
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_429_honours_retry_after_then_gives_up(fake, env, env_file):
    sleeps: list[float] = []
    w = make_web(fake, env, sleeps=sleeps)
    try:
        await sign_in(w, fake)
        fake.queue = [(429, {"Retry-After": "2"}), (429, {"Retry-After": "500"})]
        assert (await w.playlists())["total"] == 51
        assert sleeps == [2.0, sa.MAX_RETRY_AFTER_S]                # capped
        sleeps.clear()
        fake.queue = [(429, {"Retry-After": "1"})] * 4
        with pytest.raises(sa.SpotifyApiError) as e:
            await w.saved_tracks()
        assert e.value.status == 429 and len(sleeps) == sa.MAX_429_RETRIES
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_cache_ttl(fake, env, env_file):
    now = Clock()
    w = make_web(fake, env, now)
    try:
        await sign_in(w, fake)
        count = lambda p: sum(1 for c, _ in fake.api_calls if c == p)
        await w._playlists_page(0); await w._playlists_page(0)
        assert count("/v1/me/playlists") == 1
        await w._playlists_page(50)                                       # other offset: other cache key
        assert count("/v1/me/playlists") == 2
        now.t += 61
        await w._playlists_page(0)
        assert count("/v1/me/playlists") == 3
        await w.album("al1"); now.t += 300; await w.album("al1")
        assert count("/v1/albums/al1") == 1                         # albums live 10 minutes
        now.t += 400
        await w.album("al1")
        assert count("/v1/albums/al1") == 2
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_not_signed_in(fake, env, env_file):
    w = make_web(fake, env)
    with pytest.raises(sa.NotSignedIn):
        await w.browse("playlists")
    assert w.status() == {"signed_in": False, "display_name": None, "needs_reauth": False, "auth": "signed_out", "online": None,
                          "scopes": [], "unavailable": [], "endpoints": {}}


# ------------------------------------------------------------------ helpers against the fake API
@pytest.mark.asyncio
async def test_helpers_shapes(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        assert (await w.me())["display_name"] == "Wizzler"
        pl = await w.playlists()
        assert pl["next_offset"] is None and pl["items"][0]["name"] == "Evening Jazz"
        items = await w.playlist_items("37i9dQZF1DXcBWIGoYBM5M")
        assert [i["name"] for i in items["items"]] == ["So What", "UNAVAILABLE", "Old shape"] and items["next_offset"] is None
        assert [bool(i.get("unplayable")) for i in items["items"]] == [False, True, False]      # removed track kept, dimmed, position intact
        assert [c for p, _ in fake.api_calls for c in [p] if "/tracks" in p and "playlists" in p] == []      # never the removed /tracks endpoint
        at = await w.album_tracks("al1", image="IMG")
        assert at["items"][0]["image"] == "IMG" and at["items"][1]["duration_ms"] == 589000
        assert (await w.saved_tracks())["items"][0]["image"] == "https://i.scdn.co/image/s300"
        assert (await w.saved_albums())["items"][0]["subtitle"] == "Miles Davis"
        fa = await w.followed_artists()
        assert fa["next_after"] == "a1" and fa["items"][0]["name"] == "Miles Davis"
        r = await w.recently_played()
        assert r["items"][0]["context_uri"] == "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M" and r["items"][2]["context_uri"] is None
        s = await w.search("miles", ["track", "playlist", "bogus"], offset=10)
        assert set(s) == {"tracks", "playlists"} and [i["name"] for i in s["playlists"]["items"]] == ["Jazz"]
        assert s["tracks"]["next_offset"] == 11 and s["tracks"]["total"] == 400        # offset 10 + 1 returned
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_search_params(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        await w.search("miles davis", ["album"], offset=20)
        assert ("/search", (("limit", 10), ("offset", 20), ("q", "miles davis"), ("type", "album"))) in w._cache
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_recent_contexts_dedupe_and_resolve(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        ctx = await w.recent_contexts()
        # playlist (x2 plays, resolved via /playlists/{id}) then album al3 (no context -> track's album)
        assert [c["uri"] for c in ctx] == ["spotify:playlist:37i9dQZF1DXcBWIGoYBM5M", "spotify:album:al3"]
        assert ctx[0]["name"] == "Evening Jazz" and ctx[1]["image"] == "https://i.scdn.co/image/g300"
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_optional_endpoints_tolerate_403_404(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        fake.status_for["/v1/me/albums"] = 403
        fake.status_for["/v1/me/following"] = 404
        assert (await w.saved_albums())["items"] == [] and (await w.followed_artists())["items"] == []
        assert w.unavailable == {"saved_albums", "followed_artists"}
        out = await w.browse("saved_albums")
        assert out["items"] == [] and out["unavailable"] == ["followed_artists", "saved_albums"]
        assert w.status()["endpoints"]["saved_albums"] == 403
        home = await w.browse("home")
        assert [s["id"] for s in home["sections"]] == ["recent", "playlists"]
        fake.status_for["/v1/me/playlists"] = 403                    # a required endpoint failing is an error
        w._cache.clear()
        with pytest.raises(sa.SpotifyApiError) as e:
            await w.browse("playlists")
        assert e.value.status == 403
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_browse_targets(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        home = await w.browse("home")
        assert [s["id"] for s in home["sections"]] == ["recent", "playlists", "saved_albums"]
        assert (await w.browse("playlist", "37i9dQZF1DXcBWIGoYBM5M"))["header"]["name"] == "Evening Jazz"
        alb = await w.browse("album", "al1")
        assert alb["header"]["year"] == "1959" and alb["items"][0]["image"] == "https://i.scdn.co/image/b300"
        assert (await w.browse("search", q="miles", types=["album"]))["results"]["albums"]["items"][0]["name"] == "Kind of Blue"
        assert (await w.browse("search", q=" "))["results"]["tracks"]["items"] == []
        for what in ("saved_tracks", "recent", "artists", "playlists"):
            assert "items" in await w.browse(what)
        with pytest.raises(sa.SpotifyApiError):
            await w.browse("nope")
        with pytest.raises(sa.SpotifyApiError):
            await w.browse("album", "../../me")                      # ids are validated
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_probe_reports_statuses(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        fake.status_for["/v1/me/albums"] = 403
        res = await w.probe()
        assert res["saved_albums"] == 403 and res["me"] == 200 and res["followed_artists"] == 200 and res["playlist_items"] == 200
    finally:
        await w.close()


# ------------------------------------------------------------------ routes + commands
async def make_app(fake, env):
    w = make_web(fake, env)
    ctrl = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t", spotify_web=w)
    ctrl.login_close_delay_s = 0.01
    client = TestClient(TestServer(create_app(ctrl, mock=True)))
    await client.start_server()
    return ctrl, client


@pytest.mark.asyncio
async def test_login_callback_routes(fake, env, env_file):
    ctrl, client = await make_app(fake, env)
    try:
        r = await client.get("/spotify/login", allow_redirects=False)
        assert r.status == 302
        loc = urlparse(r.headers["Location"])
        assert loc.path == "/authorize"
        q = parse_qs(loc.query)
        bad = await client.get("/spotify/callback?code=C&state=bogus")
        assert bad.status == 200 and "Sign-in failed" in await bad.text()
        assert not ctrl.spotify_web.signed_in
        ok = await client.get("/spotify/callback", params={"code": "C", "state": q["state"][0]})
        assert ok.status == 200 and "Signed in" in await ok.text() and "returning" in await ok.text()
        assert ctrl.spotify_web.signed_in and _core(ctrl.snapshot()["spotify"]) == {"signed_in": True, "display_name": "Wizzler", "needs_reauth": False, "auth": "ok"}
        await asyncio.sleep(0.2)                                    # the after-login task closes the window and goes home
        assert ("close_login",) in ctrl.desktop.calls and ("home",) in ctrl.desktop.calls
        denied = await client.get("/spotify/callback?error=access_denied&state=x")
        assert "access_denied" in await denied.text()
        await asyncio.sleep(0.2)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_login_route_without_config(fake, env):
    ctrl, client = await make_app(fake, env)
    try:
        r = await client.get("/spotify/login", allow_redirects=False)
        assert r.status == 200 and "spotify.env" in await r.text()
        with pytest.raises(CommandError, match="spotify.env"):
            await ctrl.handle_cmd(None, "spotify.login", {})
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_commands(fake, env, env_file):
    ctrl, client = await make_app(fake, env)
    try:
        st = await ctrl.handle_cmd(None, "spotify.auth_status", {})
        assert st["signed_in"] is False and _core(ctrl.snapshot()["spotify"]) == {"signed_in": False, "display_name": None, "needs_reauth": False, "auth": "signed_out"}
        with pytest.raises(CommandError, match="not signed in"):
            await ctrl.handle_cmd(None, "browse.open", {"path": "spotify:playlists"})
        await ctrl.handle_cmd(None, "spotify.login", {})
        assert [c for c in ctrl.desktop.calls if c[0] != "display"] == [("close_login",), ("open_login",)]
        await sign_in(ctrl.spotify_web, fake)
        st = await ctrl.handle_cmd(None, "spotify.auth_status", {})
        assert st["signed_in"] and st["display_name"] == "Wizzler" and "user-library-read" in st["scopes"]
        out = await ctrl.handle_cmd(None, "browse.open", {"path": "spotify:playlists_all", "offset": 0})
        assert out["items"][0]["name"] == "Evening Jazz" and "unavailable" not in out
        out = await ctrl.handle_cmd(None, "browse.open", {"path": "spotify:playlists"})              # favourites only: none yet
        assert out["items"] == [] and out["view"] == "tiles"
        uri = "spotify:playlist:abc"
        assert await ctrl.handle_cmd(None, "browse.favourite", {"uri": uri, "name": "Abc"}) == {"favourite": True, "count": 1}
        assert [i["name"] for i in (await ctrl.handle_cmd(None, "browse.open", {"path": "spotify:playlists"}))["items"]] == ["Abc"]
        assert await ctrl.handle_cmd(None, "browse.favourite", {"uri": uri, "on": False}) == {"favourite": False, "count": 0}
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "browse.favourite", {"uri": "spotify:album:abc", "on": True})
        out = await ctrl.handle_cmd(None, "browse.search", {"q": "x", "source": "spotify", "types": "album,artist"})
        assert [s["title"] for s in out["sections"]] == ["ALBUMS", "ARTISTS"]
        for bad in ({"path": "spotify:bogus"}, {}, {"path": "x"}, {"path": "zzz:home"}):
            with pytest.raises(CommandError):
                await ctrl.handle_cmd(None, "browse.open", bad)
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "spotify.browse", {"what": "playlists"})     # replaced by browse.open
        path = ctrl.spotify_web.store.path
        assert path.exists()
        await ctrl.handle_cmd(None, "spotify.logout", {})
        assert not path.exists() and ctrl.snapshot()["spotify"]["signed_in"] is False
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "spotify.nothing", {})
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_commands_over_websocket_and_logging_hygiene(fake, env, env_file, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    ctrl, client = await make_app(fake, env)
    try:
        await sign_in(ctrl.spotify_web, fake)
        async with client.ws_connect("/ws", headers={"Origin": "http://127.0.0.1:8080"}) as ws:
            await ws.receive_json(); await ws.receive_json()
            await ws.send_json({"type": "cmd", "id": 1, "cmd": "browse.open", "args": {"path": "spotify:playlists_all"}})
            while True:
                m = await ws.receive_json()
                if m.get("type") == "reply":
                    break
            assert m["ok"] and m["result"]["items"]
        # there is no HTTP command endpoint any more (it only existed for the removed Chromium extension)
        r = await client.post("/api/cmd", data=json.dumps({"cmd": "browse.open", "args": {"path": "spotify:playlists_all"}}))
        assert r.status in (404, 405)
        text = caplog.text
        assert "AT1" not in text and "RT1" not in text and "CODE" not in text
    finally:
        await client.close()


def _core(sp):
    """The snapshot's spotify section without the engine/online extras (covered in test_errors.py)."""
    return {k: v for k, v in sp.items() if k not in ("engine", "online")}


def test_login_window_is_not_mistaken_for_the_shell():
    from amber import settings
    from amber.backend import wm
    apps = settings.load_defaults()["apps"]
    tree = {"id": 1, "type": "root", "nodes": [{"id": 2, "type": "workspace", "floating_nodes": [], "nodes": [
        {"id": 10, "type": "con", "app_id": "chrome-127.0.0.1__spotify_login-Default", "pid": 1, "nodes": [], "floating_nodes": []},
        {"id": 11, "type": "con", "app_id": "chrome-127.0.0.1__-Default", "pid": 2, "nodes": [], "floating_nodes": []}]}], "floating_nodes": []}
    assert [w["con_id"] for w in wm.find_windows(tree, apps["shell"]["app_id"])] == [11]
    assert [w["con_id"] for w in wm.find_windows(tree, apps["spotify_login"]["app_id"])] == [10]


@pytest.mark.asyncio
async def test_desktop_open_and_close_login(monkeypatch):
    from amber import settings
    from amber.backend import wm
    d = wm.Desktop(settings.effective)
    sent = []

    async def launch(cmd, pattern, ws, wait_s=15.0):
        sent.append(("launch", cmd, pattern, ws))
        return True

    async def windows(pattern):
        return [{"con_id": 10, "app_id": "x", "name": None, "focused": False}]

    async def msg(*a, **k):
        sent.append(("msg", a))
        return ""
    monkeypatch.setattr(d.sway, "launch", launch)
    monkeypatch.setattr(d.sway, "windows", windows)
    monkeypatch.setattr(d.sway, "msg", msg)
    assert await d.open_login() and sent[0][1].endswith("--app=http://127.0.0.1:8080/spotify/login")
    assert await d.close_login() and sent[1] == ("msg", ("[con_id=10] kill",))


# ------------------------------------------------------------------ shared browse layer
@pytest.mark.asyncio
async def test_spotify_provider_pages(fake, env, env_file):
    from amber.backend.browse import BrowseError, BrowseHub, SpotifyProvider
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        hub = BrowseHub({"spotify": SpotifyProvider(w)})
        home = await hub.open("spotify:home")
        assert home["items"] == [] and [s["title"] for s in home["sections"]] == ["RECENTLY PLAYED", "LIBRARY", "YOUR PLAYLISTS", "SAVED ALBUMS"]
        assert [s.get("path") for s in home["sections"]] == ["spotify:recent", None, "spotify:playlists", "spotify:saved_albums"]
        lib = home["sections"][1]["items"]        # UX2-23: LIKED SONGS, ARTISTS right under the recents
        assert [(i["uri"], i["browsable"], i["playable"]) for i in lib][0] == ("spotify:saved_tracks", True, False)
        assert [i["uri"] for i in lib] == ["spotify:saved_tracks", "spotify:artists"]     # saved albums: the SAVED ALBUMS section + SEE ALL
        pl = (await hub.open("spotify:playlists"))["items"][0]
        assert pl == {"id": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M", "uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M", "type": "playlist",
                      "name": "Evening Jazz", "subtitle": "Wizzler · 42 tracks", "image": "https://i.scdn.co/image/pl640",
                      "duration_ms": None, "browsable": True, "playable": True}
        page = await hub.open("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M")
        assert page["title"] == "Evening Jazz" and page["next_offset"] is None
        tr = page["items"][0]
        assert tr["type"] == "track" and tr["browsable"] is False and tr["playable"] and tr["duration_ms"] == 562000
        alb = await hub.open("spotify:album:al1")
        assert alb["title"] == "Kind of Blue" and len(alb["items"]) == 2
        assert (await hub.open("spotify:playlists"))["next_offset"] is None
        arts = await hub.open("spotify:artists")
        assert arts["next_offset"] == 1 and w._cache                      # cursor-paged: our offset maps to `after`
        assert (await hub.open("spotify:artists", 1))["items"][0]["type"] == "artist"
        s1 = await hub.search("miles", "spotify", ["track"])
        assert s1["title"] == "SEARCH: MILES" and s1["items"][0]["name"] == "So What" and s1["next_offset"] == 10
        s2 = await hub.open("spotify:search?q=miles&types=album,artist")
        assert [s["title"] for s in s2["sections"]] == ["ALBUMS", "ARTISTS"]
        for bad in ("spotify:album", "spotify:wat"):
            with pytest.raises((BrowseError, sa.SpotifyApiError)):
                await hub.open(bad)
        with pytest.raises(BrowseError):
            await hub.search("x", "tidal")
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_browse_play_sends_uri_to_soloist(fake, env, env_file):
    class Solo:
        connected, logged_in, now = True, True, {}
        def __init__(self): self.sent = []
        async def send(self, c, **a): self.sent.append((c, a)); return True
        async def run(self): pass
        async def close(self): pass
    ctrl, client = await make_app(fake, env)
    try:
        ctrl.spotify = solo = Solo()
        await ctrl.handle_cmd(None, "browse.play", {"path": "spotify:album:al1"})
        await ctrl.handle_cmd(None, "browse.play", {"uri": "spotify:track:t1"})
        await ctrl.handle_cmd(None, "browse.play", {"path": "spotify:playlist:pl1", "action": "now", "from_item_id": "spotify:track:t2"})
        # not signed in to the Web API: Soloist fallback (context only, shuffle off for contexts)
        assert solo.sent == [("play", {"uri": "spotify:album:al1"}), ("set_shuffle", {"enabled": False}),
                             ("play", {"uri": "spotify:track:t1"}), ("set_shuffle", {"enabled": False}),
                             ("play", {"uri": "spotify:playlist:pl1"}), ("set_shuffle", {"enabled": False})]
        for bad in ({"path": "nas:album:a/b"}, {"path": "garbage"}, {}):
            with pytest.raises(CommandError):
                await ctrl.handle_cmd(None, "browse.play", bad)
    finally:
        ctrl.spotify = None
        await client.close()


# ------------------------------------------------------------------ Web API player
@pytest.mark.asyncio
async def test_scopes_and_needs_reauth(fake, env, env_file):
    assert "user-modify-playback-state" in sa.SCOPES and "user-read-playback-state" in sa.SCOPES
    w = make_web(fake, env)
    try:
        q = await sign_in(w, fake)
        assert "user-modify-playback-state" in q["scope"][0] and not w.needs_reauth and w.status()["needs_reauth"] is False
        w._tok["scope"] = "user-library-read user-read-playback-state"          # an old token without the new permission
        assert w.needs_reauth and w.status()["needs_reauth"] is True
        with pytest.raises(sa.NeedsReauth):
            await w.play("Amber", context_uri="spotify:album:al1")
        assert fake.player_calls == []
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_player_calls_and_device_cache(fake, env, env_file, monkeypatch):
    monkeypatch.setattr(sa, "SHUFFLE_REAPPLY_DELAY", 0)
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        await w.play("Amber", context_uri="spotify:playlist:pl1", offset={"uri": "spotify:track:t2"}, shuffle=False)
        await w.play("Amber", uris=["spotify:track:t9"])
        await w.queue("Amber", "spotify:track:t5")
        assert fake.player_calls == [
            ("PUT", "/v1/me/player/shuffle", {"state": "false", "device_id": "dev1"}, None),
            ("PUT", "/v1/me/player/play", {"device_id": "dev1"}, {"context_uri": "spotify:playlist:pl1", "offset": {"uri": "spotify:track:t2"}}),
            # starting a context re-applies Spotify's remembered shuffle, so shuffle is set again after play
            ("PUT", "/v1/me/player/shuffle", {"state": "false", "device_id": "dev1"}, None),
            ("PUT", "/v1/me/player/play", {"device_id": "dev1"}, {"uris": ["spotify:track:t9"]}),
            ("POST", "/v1/me/player/queue", {"uri": "spotify:track:t5", "device_id": "dev1"}, None)]
        assert sum(1 for p, _ in fake.api_calls if p == "/v1/me/player/devices") == 1        # cached
        await w.play("Amber", context_uri="spotify:album:al1", shuffle=True)
        assert fake.player_calls[-3][2]["state"] == "true" and fake.player_calls[-1][2]["state"] == "true"
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_play_takes_over_when_another_device_is_active(fake, env, env_file, monkeypatch):
    monkeypatch.setattr(sa, "SHUFFLE_REAPPLY_DELAY", 0)
    fake.routes["/v1/me/player"] = {"device": {"id": "dev2", "name": "Phone", "is_active": True}}
    sleeps, hooks = [], []
    w = make_web(fake, env, sleeps=sleeps)
    w.on_transfer = hooks.append
    try:
        await sign_in(w, fake)
        await w.play("Amber", context_uri="spotify:album:al1", shuffle=False)
        assert fake.player_calls == [
            ("PUT", "/v1/me/player", {}, {"device_ids": ["dev1"], "play": False}),          # transfer first, no device_id parameter
            ("PUT", "/v1/me/player/shuffle", {"state": "false", "device_id": "dev1"}, None),
            ("PUT", "/v1/me/player/play", {"device_id": "dev1"}, {"context_uri": "spotify:album:al1"}),
            ("PUT", "/v1/me/player/shuffle", {"state": "false", "device_id": "dev1"}, None)]
        assert hooks == ["before", "after"] and len(sleeps) <= sa.TRANSFER_POLLS
        # now active: a second play makes no transfer
        n = len(fake.player_calls)
        await w.play("Amber", uris=["spotify:track:t9"])
        assert [c[1] for c in fake.player_calls[n:]] == ["/v1/me/player/play"] and hooks == ["before", "after"]
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_play_with_no_active_device_does_not_transfer(fake, env, env_file):
    fake.routes["/v1/me/player"] = None                      # 204: nothing is active, a transfer would 500; play with device_id starts it
    w = make_web(fake, env, sleeps=[])
    try:
        await sign_in(w, fake)
        await w.play("Amber", uris=["spotify:track:t9"])
        assert [(c[0], c[1]) for c in fake.player_calls] == [("PUT", "/v1/me/player/play")]
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_failed_transfer_is_not_fatal(fake, env, env_file):
    fake.routes["/v1/me/player"] = {"device": {"id": "dev2", "is_active": True}}
    w = make_web(fake, env, sleeps=[])
    try:
        await sign_in(w, fake)
        fake.player_status.append((500, "x"))
        assert await w.ensure_active("Amber", play=True) is False
        await w.play("Amber", uris=["spotify:track:t9"])      # carries on to the play call
        assert fake.player_calls[-1][1] == "/v1/me/player/play"
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_play_when_active_makes_no_transfer(fake, env, env_file):
    w = make_web(fake, env)                                  # the fake's default: Amber is the active device
    try:
        await sign_in(w, fake)
        assert await w.ensure_active("Amber", play=True) is False
        await w.play("Amber", uris=["spotify:track:t9"])
        assert [c[1] for c in fake.player_calls] == ["/v1/me/player/play"]
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_next_while_inactive_transfers_then_skips(fake, env, env_file):
    fake.routes["/v1/me/player"] = {"device": {"id": "dev2", "is_active": True}}
    w = make_web(fake, env, sleeps=[])
    try:
        await sign_in(w, fake)
        assert await w.ensure_active("Amber", play=True) is True
        await w.skip("Amber", "next")
        assert fake.player_calls == [("PUT", "/v1/me/player", {}, {"device_ids": ["dev1"], "play": True}),
                                     ("POST", "/v1/me/player/next", {"device_id": "dev1"}, None)]
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_transfer_poll_is_bounded(fake, env, env_file):
    fake.routes["/v1/me/player"] = {"device": {"id": "dev2", "is_active": True}}
    fake.transfer_lands = False                              # the transfer is accepted but never shows in /me/player
    sleeps = []
    w = make_web(fake, env, sleeps=sleeps)
    try:
        await sign_in(w, fake)
        assert await w.ensure_active("Amber") is True        # gives up quietly, the caller goes on
        assert len(sleeps) == sa.TRANSFER_POLLS and sum(sleeps) <= 3.0
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_transfer_403_needs_reauth_and_404_refreshes_device(fake, env, env_file):
    fake.routes["/v1/me/player"] = {"device": {"id": "dev2", "is_active": True}}
    w = make_web(fake, env, sleeps=[])
    try:
        await sign_in(w, fake)
        fake.player_status.append((404, "NO_ACTIVE_DEVICE"))
        fake.routes["/v1/me/player/devices"] = {"devices": [{"id": "dev9", "name": "Amber"}]}
        w._device = ("Amber", "dev1")
        assert await w.ensure_active("Amber") is True
        assert [c[3]["device_ids"] for c in fake.player_calls] == [["dev1"], ["dev9"]]
        fake.routes["/v1/me/player"] = {"device": {"id": "dev2", "is_active": True}}
        fake.player_status.append((403, "", "Insufficient client scope"))
        with pytest.raises(sa.NeedsReauth):
            await w.ensure_active("Amber")
        assert w.needs_reauth
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_player_404_refreshes_device_list_once(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        await w.play("Amber", context_uri="spotify:album:al1")
        fake.routes["/v1/me/player/devices"] = {"devices": [{"id": "dev9", "name": "Amber"}]}
        fake.player_status.append((404, "NO_ACTIVE_DEVICE"))
        await w.play("Amber", context_uri="spotify:album:al1")
        assert [c[2]["device_id"] for c in fake.player_calls] == ["dev1", "dev1", "dev9"]
        fake.player_status.extend([(404, "NO_ACTIVE_DEVICE")] * 2)                       # still failing: no endless retry
        with pytest.raises(sa.SpotifyApiError) as ei:
            await w.play("Amber", context_uri="spotify:album:al1")
        assert ei.value.status == 404
        fake.routes["/v1/me/player/devices"] = {"devices": [{"id": "x", "name": "Other"}]}
        w._device = None
        with pytest.raises(sa.SpotifyApiError, match="not found"):
            await w.queue("Amber", "spotify:track:t1")
    finally:
        await w.close()


def test_reauth_403_classification():
    assert sa.reauth_403("", "Insufficient client scope") and sa.reauth_403("UNKNOWN", "Insufficient client scope")
    assert sa.reauth_403("", "Permissions missing")
    assert not sa.reauth_403("NO_PREV_TRACK", "Player command failed: No previous track")
    assert not sa.reauth_403("UNKNOWN", "Player command failed: Restriction violated")
    assert not sa.reauth_403("", "Player command failed: Restriction violated")
    assert not sa.reauth_403("", "User not registered in the Developer Dashboard")


@pytest.mark.asyncio
async def test_transfer_player_refusal_is_not_reauth(fake, env, env_file):
    fake.routes["/v1/me/player"] = {"device": {"id": "dev2", "is_active": True}}
    w = make_web(fake, env, sleeps=[])
    try:
        await sign_in(w, fake)
        fake.player_status.append((403, "UNKNOWN", "Player command failed: Restriction violated"))
        assert await w.ensure_active("Amber") is False                     # logged, goes on without the transfer
        assert not w.needs_reauth
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_player_403_needs_reauth_and_offset_fallback(fake, env, env_file):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        fake.player_status.append((400, "INVALID"))
        await w.play("Amber", context_uri="spotify:playlist:pl1", offset={"uri": "spotify:track:gone"}, fallback_offset={"position": 7})
        assert [c[3].get("offset") for c in fake.player_calls] == [{"uri": "spotify:track:gone"}, {"position": 7}]
        for reason, message in (("NO_NEXT_TRACK", "Player command failed: No next track"),
                                ("UNKNOWN", "Player command failed: Restriction violated"), ("PREMIUM_REQUIRED", "Premium required")):
            fake.player_status.append((403, reason, message))
            with pytest.raises(sa.SpotifyApiError) as ei:                  # a player refusal: not a sign-in problem
                await w.queue("Amber", "spotify:track:t1")
            assert not isinstance(ei.value, sa.NeedsReauth) and ei.value.status == 403
        assert not w.needs_reauth
        fake.player_status.append((403, "", "Insufficient client scope"))
        with pytest.raises(sa.NeedsReauth):
            await w.queue("Amber", "spotify:track:t1")
        assert w.needs_reauth                         # remembered until the next sign-in
        await sign_in(w, fake)
        assert not w.needs_reauth
    finally:
        await w.close()


# ------------------------------------------------------------------ recent-activity ordering
def _pl(i):
    return {"id": f"p{i}", "uri": f"spotify:playlist:p{i}", "type": "playlist", "name": f"PL{i}", "owner": {"display_name": "me"},
            "items": {"total": 3}, "images": []}


def _recent(*entries):
    return {"items": [{"played_at": ts, "track": {"uri": "spotify:track:x", "id": "x", "type": "track", "name": "x", "artists": [],
                                                 "album": {"uri": alb, "id": alb[-3:], "type": "album", "name": "A", "images": []}},
                       "context": {"uri": ctx, "type": (ctx or "").split(":")[1]} if ctx else None} for ts, ctx, alb in entries]}


@pytest.mark.asyncio
async def test_playlists_sorted_by_recent_activity(fake, env, env_file):
    fake.routes["/v1/me/playlists"] = {"items": [_pl(i) for i in range(1, 6)], "total": 5, "limit": 50, "offset": 0, "next": None}
    fake.routes["/v1/me/player/recently-played"] = _recent(
        ("2026-12-01T10:00:00Z", "spotify:playlist:p4", "spotify:album:aaa"),
        ("2026-12-03T10:00:00Z", "spotify:playlist:p2", "spotify:album:aaa"),
        ("2026-11-01T10:00:00Z", "spotify:playlist:p4", "spotify:album:aaa"))
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        names = lambda d: [i["name"] for i in d["items"]]
        assert names(await w.playlists()) == ["PL2", "PL4", "PL1", "PL3", "PL5"]            # played ones newest first, rest in API order
        # Amber's own record (a context started here, newer than anything the Web API knows) goes first, and persists across calls
        w.local_activity = lambda: {"spotify:playlist:p5": sa.played_epoch("2026-12-05T00:00:00Z"),
                                    "spotify:playlist:p4": sa.played_epoch("2026-12-02T00:00:00Z")}
        assert names(await w.playlists()) == ["PL5", "PL2", "PL4", "PL1", "PL3"]
        assert [i["name"] for s in (await w.home())["sections"] if s["id"] == "playlists" for i in s["items"]] == ["PL5", "PL2", "PL4", "PL1", "PL3"]
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_saved_albums_sorted_and_paged_by_activity(fake, env, env_file):
    albums = [{"added_at": "x", "album": {"id": f"a{i}", "uri": f"spotify:album:a{i}", "type": "album", "name": f"AL{i}", "artists": [], "images": []}}
              for i in range(1, 4)]
    fake.routes["/v1/me/albums"] = {"items": albums, "total": 3, "limit": 50, "offset": 0, "next": None}
    fake.routes["/v1/me/player/recently-played"] = _recent(("2026-12-01T10:00:00Z", None, "spotify:album:a3"))   # no context: the track's album
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        assert [i["name"] for i in (await w.saved_albums())["items"]] == ["AL3", "AL1", "AL2"]
        fake.status_for["/v1/me/player/recently-played"] = 403                       # ordering must survive a missing scope
        w._cache.clear()
        assert [i["name"] for i in (await w.saved_albums())["items"]] == ["AL1", "AL2", "AL3"]
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_activity_ordering_pages_over_50(fake, env, env_file):
    fake.routes["/v1/me/playlists"] = {"items": [_pl(i) for i in range(60)], "total": 60, "limit": 50, "offset": 0, "next": None}
    fake.routes["/v1/me/player/recently-played"] = _recent(("2026-12-01T10:00:00Z", "spotify:playlist:p59", "spotify:album:aaa"))
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        p1 = await w.playlists()
        assert p1["items"][0]["name"] == "PL59" and len(p1["items"]) == 50 and p1["next_offset"] == 50 and p1["total"] == 60
        p2 = await w.playlists(50)
        assert len(p2["items"]) == 10 and p2["next_offset"] is None
    finally:
        await w.close()


# ------------------------------------------------------------------ S5: error states (auth_state, online, timeouts)
@pytest.mark.asyncio
async def test_auth_state_signed_out_expired_reauth_refresh_failed(fake, env, env_file):
    now = Clock()
    w = make_web(fake, env, now)
    changes = []
    w.on_change = lambda: changes.append(w.auth_state)
    try:
        assert w.auth_state == "signed_out" and w.status()["auth"] == "signed_out"
        await sign_in(w, fake)
        assert w.auth_state == "ok"
        w._tok["scope"] = "user-library-read"                       # a token from before the playback permission existed
        assert w.auth_state == "reauth" and w.needs_reauth
        w._tok["scope"] = "user-read-playback-state user-modify-playback-state"
        now.t += 4000
        fake.token_status = 503                                     # the token endpoint is up but refuses: not a revoked token
        with pytest.raises(sa.SpotifyApiError):
            await w.playlists()
        assert w.signed_in and w.auth_state == "refresh_failed" and "refresh_failed" in changes
        fake.token_status = 200                                     # the next successful refresh clears it
        await w.playlists()
        assert w.auth_state == "ok"
        now.t += 4000
        fake.token_status = 400                                     # invalid_grant: Spotify revoked the session
        with pytest.raises(sa.NotSignedIn):
            await w.playlists()
        assert w.auth_state == "expired" and not w.signed_in
        w.logout()                                                  # an explicit sign-out is a plain "signed out"
        assert w.auth_state == "signed_out"
        fake.token_status = 200
        await sign_in(w, fake)
        assert w.auth_state == "ok" and not w.session_expired
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_network_down_sets_online_false_and_maps_timeouts_to_api_errors(fake, env, env_file, monkeypatch):
    w = make_web(fake, env)
    try:
        await sign_in(w, fake)
        assert w.online is True and w.status()["online"] is True
        good_base = w.api_base
        w.api_base = "http://127.0.0.1:1/v1"                        # nothing listens there: connection refused
        with pytest.raises(sa.SpotifyApiError, match="unreachable"):
            await w._get("x", "/me/tracks")
        assert w.online is False
        w.api_base = good_base
        await w._get("y", "/me/playlists")
        assert w.online is True

        class Hang:                                                 # a request that times out raises asyncio.TimeoutError, not ClientError
            def get(self, *a, **k): raise asyncio.TimeoutError()
            def request(self, *a, **k): raise asyncio.TimeoutError()
            def post(self, *a, **k): raise asyncio.TimeoutError()
        monkeypatch.setattr(w, "_http", lambda: Hang())
        for call in (w._get("t", "/me/tracks"), w._send("PUT", "player", "/me/player/pause")):
            with pytest.raises(sa.SpotifyApiError, match="unreachable"):
                await call
        w._tok["expires_at"] = 0
        with pytest.raises(sa.SpotifyApiError, match="unreachable"):   # the refresh itself
            await w._get("u", "/me/tracks")
        assert w.signed_in and w.auth_state == "ok"                 # offline is not a token problem
    finally:
        await w.close()


@pytest.mark.asyncio
async def test_pending_sign_ins_are_bounded(fake, env, env_file):
    w = make_web(fake, env)
    try:
        for _ in range(sa.PENDING_MAX * 3):
            w.begin_login()
        assert len(w._pending) <= sa.PENDING_MAX
    finally:
        await w.close()


def test_access_log_is_off_so_the_oauth_code_never_reaches_the_journal():
    from amber.backend import __main__ as main
    assert main.RUN_KWARGS["access_log"] is None                            # aiohttp would log `GET /spotify/callback?code=...&state=...`


@pytest.mark.asyncio
async def test_followed_artist_cursors_are_bounded():
    from amber.backend import browse as B

    class Web:
        async def browse(self, what, ident, offset, after=None):
            return {"what": what, "items": [{"uri": f"spotify:artist:a{offset}", "type": "artist", "name": "A"}], "next_after": f"c{offset}",
                    "unavailable": []}
    p = B.SpotifyProvider(Web())
    for i in range(B.CURSOR_MAX * 3):
        await p.browse("spotify:artists", i)
    assert len(p._cursors) <= B.CURSOR_MAX
