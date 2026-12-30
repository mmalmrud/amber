"""Favourite playlists: the store (per account, cached name/cover, persistence) and the Spotify provider's pages and command."""
import json

import pytest

from amber.backend.browse import BrowseError, BrowseHub, SpotifyProvider
from amber.backend.favourites import MAX_FAVOURITES, FavouritesError, FavouritesStore
from amber.backend.spotify_api import SpotifyApiError

pytestmark = []


def pl(i, name=None, image="http://img/%d"):
    return {"uri": f"spotify:playlist:p{i}", "id": f"p{i}", "type": "playlist", "name": name or f"List {i}",
            "subtitle": f"Me · {i} tracks", "image": image % i if "%d" in image else image}


class Web:
    """Fake SpotifyWeb: `me` and a paged playlists list (3 per page)."""

    def __init__(self, n=7, account="alice"):
        self.account, self.n, self.fail_me, self.calls = account, n, False, []

    async def me(self):
        if self.fail_me:
            raise SpotifyApiError("offline")
        return {"id": self.account}

    async def browse(self, what, ident=None, offset=0, **kw):
        self.calls.append((what, offset))
        assert what == "playlists"
        items = [pl(i) for i in range(self.n)][offset:offset + 3]
        return {"items": items, "next_offset": offset + 3 if offset + 3 < self.n else None, "unavailable": []}


def provider(tmp_path, **kw):
    store = FavouritesStore(tmp_path / "fav.json")
    return SpotifyProvider(Web(**kw), store), store


# ---------------------------------------------------------------- store
def test_store_add_remove_persist_and_order(tmp_path):
    s = FavouritesStore(tmp_path / "f.json")
    assert s.list("a") == []
    assert s.add("a", "spotify:playlist:x1", {"name": "One", "image": "http://i/1", "subtitle": "Me"}) is True
    assert s.add("a", "spotify:playlist:x2", {"name": "Two"}) is True
    assert s.add("a", "spotify:playlist:x1", {"name": "One renamed"}) is False          # already there: refreshed, not duplicated
    s2 = FavouritesStore(tmp_path / "f.json")                                           # a fresh process reads the file
    got = s2.list("a")
    assert [i["uri"] for i in got] == ["spotify:playlist:x1", "spotify:playlist:x2"]
    assert got[0]["name"] == "One renamed" and got[0]["image"] == "http://i/1" and got[0]["id"] == "x1"
    assert s2.remove("a", "spotify:playlist:x1") is True and s2.remove("a", "spotify:playlist:x1") is False
    assert [i["uri"] for i in FavouritesStore(tmp_path / "f.json").list("a")] == ["spotify:playlist:x2"]


def test_store_is_per_account(tmp_path):
    s = FavouritesStore(tmp_path / "f.json")
    s.add("a", "spotify:playlist:x1")
    s.add("b", "spotify:playlist:x2")
    assert [i["uri"] for i in s.list("a")] == ["spotify:playlist:x1"]
    assert [i["uri"] for i in s.list("b")] == ["spotify:playlist:x2"]
    assert s.list("c") == []


def test_store_rejects_bad_uris_and_caps(tmp_path):
    s = FavouritesStore(tmp_path / "f.json")
    for bad in ("spotify:album:x", "spotify:playlist:", "spotify:playlist:a b", "", None, "nas:dir:1"):
        with pytest.raises(FavouritesError):
            s.add("a", bad)
    for i in range(MAX_FAVOURITES):
        s.add("a", f"spotify:playlist:q{i}")
    with pytest.raises(FavouritesError):
        s.add("a", "spotify:playlist:over")


def test_store_survives_a_corrupt_or_odd_file(tmp_path):
    p = tmp_path / "f.json"
    p.write_text("{not json")
    assert FavouritesStore(p).list("a") == []
    p.write_text(json.dumps({"accounts": {"a": [{"uri": "spotify:playlist:ok"}, {"uri": "bogus"}, 5], "b": "x"}, "last": 3}))
    s = FavouritesStore(p)
    assert [i["uri"] for i in s.list("a")] == ["spotify:playlist:ok"] and s.list("b") == [] and s.last_account is None


def test_store_refresh_updates_cache_only_on_change(tmp_path):
    s = FavouritesStore(tmp_path / "f.json")
    s.add("a", "spotify:playlist:p1", {"name": "Old", "image": "http://i/old"})
    mtime = (tmp_path / "f.json").stat().st_mtime_ns
    s.refresh("a", [{"uri": "spotify:playlist:p1", "name": "Old", "image": "http://i/old"}, {"uri": "spotify:playlist:zz", "name": "x"}])
    assert (tmp_path / "f.json").stat().st_mtime_ns == mtime
    s.refresh("a", [{"uri": "spotify:playlist:p1", "name": "New", "image": "http://i/new"}])
    got = FavouritesStore(tmp_path / "f.json").list("a")[0]
    assert got["name"] == "New" and got["image"] == "http://i/new"


# ---------------------------------------------------------------- provider
@pytest.mark.asyncio
async def test_first_run_shows_an_empty_tiles_page(tmp_path):
    p, _ = provider(tmp_path)
    page = await p.browse("spotify:playlists")
    assert page["items"] == [] and page["view"] == "tiles" and page["add_path"] == "spotify:playlists_all" and page["next_offset"] is None


@pytest.mark.asyncio
async def test_favourites_page_serves_the_cache_without_the_web_api(tmp_path):
    p, store = provider(tmp_path)
    await p.set_favourite("spotify:playlist:p2", True, {"name": "List 2", "image": "http://img/2", "subtitle": "Me"})
    p.web.calls.clear()
    page = await p.browse("spotify:playlists")
    assert [i["name"] for i in page["items"]] == ["List 2"]
    it = page["items"][0]
    assert it["type"] == "playlist" and it["browsable"] and it["playable"] and it["favourite"] and it["image"] == "http://img/2"
    assert p.web.calls == []


@pytest.mark.asyncio
async def test_picker_lists_all_playlists_paged_with_flags(tmp_path):
    p, _ = provider(tmp_path)
    await p.set_favourite("spotify:playlist:p1", True, {"name": "List 1"})
    a = await p.browse("spotify:playlists_all")
    assert a["title"] == "ADD PLAYLISTS" and a["picker"] and a["next_offset"] == 3
    assert [i["favourite"] for i in a["items"]] == [False, True, False] and not any(i["browsable"] for i in a["items"])
    b = await p.browse("spotify:playlists_all", 3)
    c = await p.browse("spotify:playlists_all", 6)
    assert len(b["items"]) == 3 and len(c["items"]) == 1 and c["next_offset"] is None


@pytest.mark.asyncio
async def test_picker_refreshes_the_cached_name_and_cover(tmp_path):
    p, store = provider(tmp_path)
    await p.set_favourite("spotify:playlist:p0", True, {"name": "stale", "image": "http://old"})
    await p.browse("spotify:playlists_all")
    got = store.list("alice")[0]
    assert got["name"] == "List 0" and got["image"] == "http://img/0"


@pytest.mark.asyncio
async def test_toggle_add_remove_and_command_results(tmp_path):
    p, _ = provider(tmp_path)
    assert await p.set_favourite("spotify:playlist:p1", None, {"name": "A"}) == {"favourite": True, "count": 1}
    assert await p.set_favourite("spotify:playlist:p2", True, {"name": "B"}) == {"favourite": True, "count": 2}
    assert await p.set_favourite("spotify:playlist:p1", None) == {"favourite": False, "count": 1}
    assert await p.set_favourite("spotify:playlist:p2", False) == {"favourite": False, "count": 0}
    with pytest.raises(BrowseError):
        await p.set_favourite("spotify:album:zz", True)


@pytest.mark.asyncio
async def test_favourites_follow_the_account_and_survive_offline(tmp_path):
    p, store = provider(tmp_path, account="alice")
    await p.set_favourite("spotify:playlist:p1", True, {"name": "A"})
    p.web.account = "bob"
    assert (await p.browse("spotify:playlists"))["items"] == []                          # another account: its own (empty) list
    p.web.account = "alice"
    assert [i["name"] for i in (await p.browse("spotify:playlists"))["items"]] == ["A"]
    p.web.fail_me = True                                                               # /me unreachable: the last known account
    assert [i["name"] for i in (await p.browse("spotify:playlists"))["items"]] == ["A"]


@pytest.mark.asyncio
async def test_home_playlists_section_is_the_favourites(tmp_path):
    class HomeWeb(Web):
        async def browse(self, what, ident=None, offset=0, **kw):
            if what == "home":
                return {"sections": [{"id": "playlists", "title": "YOUR PLAYLISTS", "items": [pl(5), pl(6)], "total": 2}], "unavailable": []}
            return await super().browse(what, ident, offset, **kw)
    store = FavouritesStore(tmp_path / "f.json")
    p = SpotifyProvider(HomeWeb(), store)
    sec = lambda page: next(s for s in page["sections"] if s.get("path") == "spotify:playlists")
    empty = sec(await p.browse("spotify:home"))["items"]
    assert [i["name"] for i in empty] == ["ADD FAVOURITE PLAYLISTS"] and empty[0]["uri"] == "spotify:playlists"
    await p.set_favourite("spotify:playlist:p6", True, {"name": "Six"})
    assert [i["name"] for i in sec(await p.browse("spotify:home"))["items"]] == ["Six"]


@pytest.mark.asyncio
async def test_without_a_store_playlists_lists_everything(tmp_path):
    p = SpotifyProvider(Web(), None)
    page = await p.browse("spotify:playlists")
    assert len(page["items"]) == 3 and "view" not in page
    with pytest.raises(BrowseError):
        await p.set_favourite("spotify:playlist:p1", True)


@pytest.mark.asyncio
async def test_hub_reaches_the_pages(tmp_path):
    p, _ = provider(tmp_path)
    hub = BrowseHub({"spotify": p})
    assert (await hub.open("spotify:playlists"))["view"] == "tiles"
    assert (await hub.open("spotify:playlists_all", 0))["picker"] is True


@pytest.mark.asyncio
async def test_playlist_page_header_carries_the_favourite_flag(tmp_path):
    class W(Web):
        async def browse(self, what, ident=None, offset=0, **kw):
            if what == "playlist":
                return {"header": pl(1), "items": [], "next_offset": None, "unavailable": []}
            return await super().browse(what, ident, offset, **kw)
    p = SpotifyProvider(W(), FavouritesStore(tmp_path / "f.json"))
    assert (await p.browse("spotify:playlist:p1"))["header"]["favourite"] is False
    await p.set_favourite("spotify:playlist:p1", True, {"name": "x"})
    assert (await p.browse("spotify:playlist:p1"))["header"]["favourite"] is True
