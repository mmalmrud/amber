"""NAS source: parsers (avahi, showmount, smbclient, SSDP, DIDL-Lite), the server registry and secrets, mounts through MPD, browse, search,
play actions and the MPD queue. Everything runs against fakes: MockMpd's in-memory library, a fake `run` for the helper programs and a fake
`http` / `ssdp` for DLNA."""
import asyncio
import json
import os
import stat

import pytest

from amber.backend import nas as N
from amber.backend import nas_dlna as D
from amber.backend.camilla import MockCamilla
from amber.backend.controller import CommandError, Controller
from amber.backend.mpd import MockMpd, MpdError

pytestmark = pytest.mark.asyncio

SMB_URI = "smb://nas.lan/Music"
NFS_URI = "nfs://10.0.0.9/export/music"


def song(file, title, artist, album, track, dur=200, albumartist=None):
    return {"file": file, "title": title, "artist": artist, "albumartist": albumartist or artist, "album": album, "track": str(track), "duration": str(dur)}


SONGS = [
    song("Miles Davis/Kind of Blue/01 So What.flac", "So What", "Miles Davis", "Kind of Blue", 1, 545),
    song("Miles Davis/Kind of Blue/02 Freddie Freeloader.flac", "Freddie Freeloader", "Miles Davis", "Kind of Blue", 2, 589),
    song("Miles Davis/Sketches of Spain/01 Concierto.flac", "Concierto de Aranjuez", "Miles Davis", "Sketches of Spain", 1, 980),
    song("Sade/Love Deluxe/01 No Ordinary Love.flac", "No Ordinary Love", "Sade", "Love Deluxe", 1, 440),
]

AVAHI = """\
+;eth0;IPv4;fileserver;_smb._tcp;local
=;eth0;IPv4;File\\032Server;_smb._tcp;local;fileserver.local;192.168.1.20;445;
=;eth0;IPv6;File\\032Server;_smb._tcp;local;fileserver.local;fe80::1;445;
=;eth0;IPv4;Pi\\032NAS;_smb._tcp;local;pinas.local;192.168.1.30;445;"txtvers=1"
"""
SHOWMOUNT = "/export/music 192.168.1.0/24\n/export/video *\n"
SMBCLIENT = "Disk|Music|Family music\nDisk|IPC$|IPC Service\nPrinter|hp|Printer\nDisk|photos|\nDisk|print$|drivers\n"
SSDP = ("HTTP/1.1 200 OK\r\nCACHE-CONTROL: max-age=1800\r\nLOCATION: http://192.168.1.40:8200/rootDesc.xml\r\n"
        "ST: urn:schemas-upnp-org:device:MediaServer:1\r\nUSN: uuid:abc-123::urn:schemas-upnp-org:device:MediaServer:1\r\nSERVER: Linux DLNADOC/1.50\r\n\r\n")
DESC = """<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device>
<deviceType>urn:schemas-upnp-org:device:MediaServer:1</deviceType><friendlyName>Living Room MiniDLNA</friendlyName>
<manufacturer>Justin</manufacturer><modelName>MiniDLNA</modelName><UDN>uuid:abc-123</UDN>
<serviceList><service><serviceType>urn:schemas-upnp-org:service:ContentDirectory:1</serviceType><controlURL>/ctl/ContentDir</controlURL></service></serviceList>
</device></root>"""


def didl(*els):
    return ('<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" xmlns:dc="http://purl.org/dc/elements/1.1/" '
            'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/">' + "".join(els) + "</DIDL-Lite>")


ALBUM_C = ('<container id="64$1" parentID="64" childCount="2" restricted="1"><dc:title>Blue Train</dc:title><upnp:class>object.container.album.musicAlbum</upnp:class>'
           '<upnp:artist>John Coltrane</upnp:artist></container>')
FOLDER_C = '<container id="64" parentID="0" childCount="1"><dc:title>Albums</dc:title><upnp:class>object.container.storageFolder</upnp:class></container>'


def track_i(n, title="Moment's Notice"):
    return (f'<item id="64$1${n}" parentID="64$1" restricted="1"><dc:title>{title}</dc:title><upnp:class>object.item.audioItem.musicTrack</upnp:class>'
            f'<upnp:artist>John Coltrane</upnp:artist><upnp:album>Blue Train</upnp:album><upnp:albumArtURI>http://192.168.1.40:8200/art/{n}.jpg</upnp:albumArtURI>'
            f'<res protocolInfo="http-get:*:audio/flac:*" duration="0:09:05.000">http://192.168.1.40:8200/MediaItems/{n}.flac</res></item>')


def soap(result, n, total):
    from xml.sax.saxutils import escape
    return (f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><u:BrowseResponse xmlns:u="{D.CD_SERVICE}">'
            f'<Result>{escape(result)}</Result><NumberReturned>{n}</NumberReturned><TotalMatches>{total}</TotalMatches></u:BrowseResponse></s:Body></s:Envelope>').encode()


class FakeNet:
    """Fake `run` (smbclient/showmount/avahi-browse), `http` (DLNA) and `ssdp`."""

    def __init__(self):
        self.runs = []
        self.rc = {}                     # program -> (rc, out, err)
        self.http_calls = []
        self.dlna_up = True
        self.search_caps = "dc:title,upnp:class"

    async def run(self, argv, env=None, timeout=0):
        self.runs.append((argv, dict(env or {})))
        prog = argv[0]
        if prog in self.rc:
            return self.rc[prog]
        if prog == "avahi-browse":
            return 0, AVAHI if "_smb._tcp" in argv[-1] else "", ""
        if prog == "showmount":
            return 0, SHOWMOUNT, ""
        if prog == "smbclient":
            return 0, SMBCLIENT, ""
        raise FileNotFoundError(prog)

    async def ssdp(self, st, timeout):
        return [SSDP, SSDP]

    async def http(self, method, url, body=None, headers=None, timeout=0, limit=0):
        self.http_calls.append((method, url, body))
        if not self.dlna_up:
            raise OSError("down")
        if url.endswith("rootDesc.xml"):
            return 200, DESC.encode()
        if url.endswith("/ctl/ContentDir"):
            b = (body or b"").decode()
            if "GetSearchCapabilities" in b:
                return 200, f'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><u:GetSearchCapabilitiesResponse xmlns:u="{D.CD_SERVICE}"><SearchCaps>{self.search_caps}</SearchCaps></u:GetSearchCapabilitiesResponse></s:Body></s:Envelope>'.encode()
            if "<Search " in b or "<u:Search" in b:
                return 200, soap(didl(track_i(1)), 1, 1)
            if "BrowseMetadata" in b:
                oid = b.split("<ObjectID>")[1].split("</ObjectID>")[0]
                return 200, soap(didl(ALBUM_C if oid == "64$1" else track_i(1)), 1, 1)
            oid = b.split("<ObjectID>")[1].split("</ObjectID>")[0]
            if oid == "0":
                return 200, soap(didl(FOLDER_C), 1, 1)
            if oid == "64":
                return 200, soap(didl(ALBUM_C), 1, 1)
            if oid == "64$1":
                return 200, soap(didl(track_i(1), track_i(2, "Locomotion")), 2, 2)
        if "/art/" in url:
            return 200, b"\xff\xd8\xff\xe0jpegdata"
        return 404, b""


@pytest.fixture
def net():
    return FakeNet()


@pytest.fixture
def ctrl(env, net):
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    c.nas.run, c.nas.http, c.nas.ssdp = net.run, net.http, net.ssdp
    c.mpd.lib.storages[SMB_URI] = SONGS
    c.mpd.lib.storages[NFS_URI] = [song("Jazz/Take Five.flac", "Take Five", "Dave Brubeck", "Time Out", 1, 324)]
    return c


async def add_smb(ctrl, **kw):
    a = {"type": "smb", "name": "Fileserver", "host": "nas.lan", "share": "Music", "username": "", **kw}
    return (await ctrl.handle_cmd(None, "nas.add", a))["id"]


# ------------------------------------------------------------------ parsers
async def test_parse_avahi_unescapes_names_and_keeps_ipv4_only():
    r = N.parse_avahi(AVAHI)
    assert [(x["name"], x["host"], x["port"]) for x in r] == [("File Server", "192.168.1.20", 445), ("Pi NAS", "192.168.1.30", 445)]


async def test_parse_showmount_and_smb_shares():
    assert N.parse_showmount(SHOWMOUNT) == [{"path": "/export/music", "clients": "192.168.1.0/24"}, {"path": "/export/video", "clients": "*"}]
    assert N.parse_smb_shares(SMBCLIENT) == [{"name": "Music", "comment": "Family music"}, {"name": "photos", "comment": ""}]
    assert N.smb_error("session setup failed: NT_STATUS_LOGON_FAILURE") == "WRONG USERNAME OR PASSWORD"
    assert N.smb_error("tree connect failed: NT_STATUS_BAD_NETWORK_NAME") == "NO SUCH SHARE"


async def test_parse_ssdp_and_description():
    r = D.parse_ssdp(SSDP)
    assert r["location"] == "http://192.168.1.40:8200/rootDesc.xml" and D.udn_of_usn(r["usn"]) == "uuid:abc-123"
    assert D.parse_ssdp("HTTP/1.1 200 OK\r\nST: x\r\n\r\n") is None
    d = D.parse_description(DESC, r["location"])
    assert d == {"udn": "uuid:abc-123", "name": "Living Room MiniDLNA", "manufacturer": "Justin", "model": "MiniDLNA",
                 "control_url": "http://192.168.1.40:8200/ctl/ContentDir"}
    assert D.parse_description(DESC.replace("MediaServer", "MediaRenderer"), "http://x/") is None


async def test_parse_didl_and_browse_response():
    objs, n, total = D.parse_browse_response(soap(didl(ALBUM_C, track_i(7)), 2, 9), "http://192.168.1.40:8200/ctl/ContentDir")
    assert (n, total) == (2, 9)
    alb, tr = objs
    assert alb["kind"] == "container" and D.is_album_like(alb) and alb["children"] == 2 and alb["artist"] == "John Coltrane"
    assert tr["kind"] == "item" and D.is_audio(tr) and tr["duration"] == 545.0 and tr["url"].endswith("/MediaItems/7.flac")
    assert tr["art"] == "http://192.168.1.40:8200/art/7.jpg" and tr["mime"] == "audio/flac"
    fault = b'<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body><s:Fault><faultstring>UPnPError</faultstring></s:Fault></s:Body></s:Envelope>'
    with pytest.raises(D.DlnaError):
        D.parse_browse_response(fault)
    with pytest.raises(D.DlnaError):
        D.parse_didl(b'<!DOCTYPE x [<!ENTITY a "b">]><DIDL-Lite/>')


# ------------------------------------------------------------------ discovery
async def test_discover_smb_nfs_dlna(ctrl, net):
    r = await ctrl.handle_cmd(None, "nas.discover", {"type": "smb"})
    assert [s["host"] for s in r["servers"]] == ["192.168.1.20", "192.168.1.30"] and all(s["type"] == "smb" for s in r["servers"])
    r = await ctrl.handle_cmd(None, "nas.discover", {"type": "dlna"})
    assert len(r["servers"]) == 1 and r["servers"][0]["udn"] == "uuid:abc-123" and r["servers"][0]["name"] == "Living Room MiniDLNA"
    st = ctrl.snapshot()["nas"]
    assert {d["type"] for d in st["discovered"]} == {"smb", "dlna"} and st["discovering"] is False
    net.rc["avahi-browse"] = (0, "", "")
    assert (await ctrl.handle_cmd(None, "nas.discover", {"type": "nfs"}))["servers"] == []
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "nas.discover", {"type": "ftp"})


async def test_discover_without_avahi_says_so(ctrl, net):
    async def missing(argv, env=None, timeout=0):
        raise FileNotFoundError(argv[0])
    ctrl.nas.run = missing
    r = await ctrl.handle_cmd(None, "nas.discover", {"type": "smb"})
    assert r["servers"] == [] and "AVAHI" in r["message"]


async def test_shares_and_exports(ctrl, net):
    r = await ctrl.handle_cmd(None, "nas.shares", {"type": "smb", "host": "nas.lan", "username": "me", "password": "pw"})
    assert [s["name"] for s in r] == ["Music", "photos"]
    argv, env = net.runs[-1]
    assert "pw" not in " ".join(argv) and env["PASSWD"] == "pw"                      # the password never rides on the command line
    r = await ctrl.handle_cmd(None, "nas.shares", {"type": "nfs", "host": "10.0.0.9"})
    assert [e["path"] for e in r] == ["/export/music", "/export/video"]
    net.rc["smbclient"] = (1, "", "session setup failed: NT_STATUS_LOGON_FAILURE")
    with pytest.raises(CommandError, match="WRONG USERNAME"):
        await ctrl.handle_cmd(None, "nas.shares", {"type": "smb", "host": "nas.lan", "username": "me", "password": "bad"})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "nas.shares", {"type": "smb", "host": "bad host!"})


# ------------------------------------------------------------------ test / add / remove, secrets
async def test_test_does_not_save_anything(ctrl, net, env):
    r = await ctrl.handle_cmd(None, "nas.test", {"type": "smb", "host": "nas.lan", "share": "Music", "username": "me", "password": "pw"})
    assert r["ok"] and ctrl.nas.servers == [] and not (env / "data" / "nas.json").exists()
    net.rc["smbclient"] = (1, "", "NT_STATUS_ACCESS_DENIED")
    with pytest.raises(CommandError, match="ACCESS DENIED"):
        await ctrl.handle_cmd(None, "nas.test", {"type": "smb", "host": "nas.lan", "share": "Music"})
    r = await ctrl.handle_cmd(None, "nas.test", {"type": "nfs", "host": "10.0.0.9", "path": "/export/music/sub"})
    assert r["ok"]
    with pytest.raises(CommandError, match="DOES NOT EXPORT"):
        await ctrl.handle_cmd(None, "nas.test", {"type": "nfs", "host": "10.0.0.9", "path": "/other"})
    r = await ctrl.handle_cmd(None, "nas.test", {"type": "dlna", "udn": "uuid:abc-123", "location": "http://192.168.1.40:8200/rootDesc.xml"})
    assert "LIVING ROOM" in r["message"]
    net.dlna_up = False
    with pytest.raises(CommandError, match="DOES NOT ANSWER"):
        await ctrl.handle_cmd(None, "nas.test", {"type": "dlna", "udn": "uuid:abc-123", "location": "http://192.168.1.40:8200/rootDesc.xml"})


async def test_add_smb_mounts_in_mpd_and_keeps_the_password_secret(ctrl, env, caplog):
    sid = await add_smb(ctrl, username="me", password="p@ss/w:rd")
    assert sid == "fileserver"
    mounts = ctrl.mpd.lib.mounts
    # (lib.mounts is the FAKE MPD's own state: the real MPD gets the login in its storage uri, that is not Amber state)
    assert mounts == {"nas-fileserver": "smb://me:p%40ss%2Fw%3Ard@nas.lan/Music"}        # credentials ride in the MPD storage uri, percent-encoded
    assert ctrl.snapshot()["nas"]["servers"] == [{"id": "fileserver", "name": "Fileserver", "type": "smb", "host": "nas.lan", "detail": "Music", "status": "ok"}]
    # the secret is only in the secrets file (mode 600), never in the registry, the state snapshot or the logs
    sec = env / "data" / "secrets" / "nas.json"
    assert json.loads(sec.read_text()) == {"fileserver": "p@ss/w:rd"} and stat.S_IMODE(sec.stat().st_mode) == 0o600
    assert stat.S_IMODE(sec.parent.stat().st_mode) == 0o700
    assert "p@ss" not in (env / "data" / "nas.json").read_text()
    assert "p@ss" not in json.dumps(ctrl.snapshot()) and "p%40ss" not in json.dumps(ctrl.snapshot()) and "p@ss" not in caplog.text
    assert ("update", "nas-fileserver") in ctrl.mpd.lib.calls                           # the new mount is scanned


async def test_mount_errors_never_leak_the_password(ctrl):
    ctrl.mpd.lib.mount_errors["smb://me:s3cr3t@nas.lan/Music"] = "Failed to mount: login smb://me:s3cr3t@nas.lan/Music: s3cr3t refused"
    await add_smb(ctrl, username="me", password="s3cr3t")
    st = ctrl.snapshot()["nas"]["servers"][0]
    assert st["status"] == "offline" and "s3cr3t" not in json.dumps(ctrl.snapshot())
    ctrl.mpd.lib.mount_errors["smb://me:s3cr3t@nas.lan/Music"] = "Failed to mount: NT_STATUS_LOGON_FAILURE for s3cr3t"
    ctrl.nas._retry_at.clear()
    await ctrl.nas.poll()
    st = ctrl.snapshot()["nas"]["servers"][0]
    assert st["status"] == "error" and "s3cr3t" not in json.dumps(ctrl.snapshot()) and "***" in st["error"]


async def test_mpd_without_smb_support_is_reported(ctrl):
    ctrl.mpd.lib.mount_errors[SMB_URI] = "Unrecognized storage URI"
    await add_smb(ctrl)
    s = ctrl.snapshot()["nas"]["servers"][0]
    assert s["status"] == "error" and s["error"] == "THIS MPD HAS NO SMB SUPPORT"


async def test_offline_server_is_retried_by_the_poll_loop(ctrl):
    ctrl.mpd.lib.mount_errors[SMB_URI] = "Failed to mount: connection timed out"
    await add_smb(ctrl)
    assert ctrl.snapshot()["nas"]["servers"][0]["status"] == "offline"
    del ctrl.mpd.lib.mount_errors[SMB_URI]
    await ctrl.nas.poll()                                       # inside the retry back-off: nothing happens
    assert ctrl.snapshot()["nas"]["servers"][0]["status"] == "offline"
    ctrl.nas._retry_at.clear()
    await ctrl.nas.poll()
    assert ctrl.snapshot()["nas"]["servers"][0]["status"] == "ok"


async def test_add_validates_and_refuses_duplicates(ctrl):
    for bad in ({"type": "smb", "host": "nas.lan"}, {"type": "smb", "host": "a b", "share": "x"}, {"type": "nfs", "host": "h", "path": "rel"},
                {"type": "nfs", "host": "h", "path": "/a/../b"}, {"type": "dlna", "udn": "u", "location": "ftp://x"}, {"type": "afp", "host": "h"},
                {"type": "smb", "host": "nas.lan", "share": "x", "password": "bad\npw"}):
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "nas.add", bad)
    await add_smb(ctrl)
    with pytest.raises(CommandError, match="ALREADY"):
        await add_smb(ctrl, name="again")
    nfs = await ctrl.handle_cmd(None, "nas.add", {"type": "nfs", "host": "10.0.0.9", "path": "/export/music"})
    assert ctrl.mpd.lib.mounts["nas-" + nfs["id"]] == NFS_URI
    assert not (await ctrl.handle_cmd(None, "queue.get", {"source": "nas"}))["upcoming"]


async def test_password_without_username_is_refused(ctrl):
    with pytest.raises(CommandError, match="PASSWORD NEEDS A USERNAME"):
        await add_smb(ctrl, password="pw")
    with pytest.raises(CommandError, match="PASSWORD NEEDS A USERNAME"):
        await ctrl.handle_cmd(None, "nas.test", {"type": "smb", "host": "nas.lan", "share": "Music", "password": "pw"})
    assert ctrl.nas.servers == []


async def test_registry_survives_a_restart_without_secrets_in_it(ctrl, env):
    await add_smb(ctrl, username="me", password="pw1")
    c2 = Controller(MockCamilla(), MockMpd(), version="t")
    assert [s["id"] for s in c2.nas.servers] == ["fileserver"] and c2.nas.servers[0]["username"] == "me"
    assert "password" not in json.dumps(c2.nas.servers)
    assert c2.nas.secrets.get("fileserver") == "pw1"


async def test_remove_unmounts_and_deletes_the_secret(ctrl, env):
    sid = await add_smb(ctrl, username="me", password="pw1")
    await ctrl.handle_cmd(None, "nas.remove", {"id": sid})
    assert ctrl.mpd.lib.mounts == {} and ctrl.snapshot()["nas"]["servers"] == []
    assert json.loads((env / "data" / "secrets" / "nas.json").read_text()) == {}
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "nas.remove", {"id": sid})


async def test_remove_deletes_the_cache_file_named_after_the_login_uri(ctrl, tmp_path):
    ctrl.nas.cache_dir = tmp_path
    sid = await add_smb(ctrl, username="me", password="p@ss:w/d%1")
    name = N.cache_file_name(N.storage_uri(ctrl.nas.get(sid), "p@ss:w/d%1"))
    assert name == "smb___me_p%40ss%3Aw%2Fd%251_nas_lan_Music"
    other = tmp_path / "unrelated"
    (tmp_path / name).write_text("db")
    other.write_text("keep")
    await ctrl.handle_cmd(None, "nas.remove", {"id": sid})
    assert not (tmp_path / name).exists() and other.exists()


async def test_mpd_restart_remounts_the_servers_at_once(ctrl):
    """MPD aborts (libsmbclient) or restarts and forgets its mounts: when the backend sees it connected again it re-mounts without waiting for the 15 s poll."""
    sid = await add_smb(ctrl, username="me", password="pw1")
    assert "nas-" + sid in ctrl.mpd.lib.mounts
    ctrl.mpd.connected = False
    ctrl.mpd.lib.mounts.clear()
    await ctrl._mpd_step()
    assert ctrl.mpd.lib.mounts == {}
    ctrl.mpd.connected = True
    await ctrl._mpd_step()
    await ctrl._nas_kick
    assert "nas-" + sid in ctrl.mpd.lib.mounts and ctrl.snapshot()["nas"]["servers"][0]["status"] == "ok"


async def test_mount_unmount_update_never_overlap(ctrl):
    """libsmbclient inside MPD is not thread-safe: poll, rescan and remove must not send mount/update/unmount commands at the same time."""
    sid = await add_smb(ctrl)
    busy, worst, real = 0, 0, ctrl.mpd.lib.call

    async def slow(name, *args):
        nonlocal busy, worst
        if name not in ("mount", "unmount", "update"):
            return await real(name, *args)
        busy += 1
        worst = max(worst, busy)
        await asyncio.sleep(0.02)
        try:
            return await real(name, *args)
        finally:
            busy -= 1
    ctrl.mpd.lib.call = slow
    ctrl.mpd.lib.mounts.clear()
    await asyncio.gather(ctrl.nas.poll(), ctrl.nas.rescan(), ctrl.nas.rescan(sid), ctrl.nas.remove(sid))
    assert worst == 1


async def test_rescan_sets_scanning_until_mpd_is_done(ctrl):
    sid = await add_smb(ctrl)
    r = await ctrl.handle_cmd(None, "nas.rescan", {"id": sid})
    assert r == {"started": 1} and ctrl.snapshot()["nas"]["scanning"] is True
    await ctrl.nas.poll()                                      # MPD reports no updating_db: finished
    assert ctrl.snapshot()["nas"]["scanning"] is False
    ctrl.mpd.lib.updating = 1
    await ctrl.nas.poll()
    assert ctrl.snapshot()["nas"]["scanning"] is True


async def test_dlna_add_and_status(ctrl, net):
    r = await ctrl.handle_cmd(None, "nas.add", {"type": "dlna", "name": "MiniDLNA", "udn": "uuid:abc-123", "location": "http://192.168.1.40:8200/rootDesc.xml"})
    assert ctrl.snapshot()["nas"]["servers"][0]["status"] == "ok" and ctrl.mpd.lib.mounts == {}
    net.dlna_up = False
    ctrl.nas._dlna_at.clear()
    await ctrl.nas.poll()
    s = ctrl.snapshot()["nas"]["servers"][0]
    assert s["status"] == "offline" and r["id"] == "minidlna"


# ------------------------------------------------------------------ browse (SMB / NFS over MPD)
async def test_browse_smb_library(ctrl):
    sid = await add_smb(ctrl)
    home = await ctrl.handle_cmd(None, "browse.open", {"path": "nas:home"})             # one server: its own page
    assert home["title"] == "Fileserver" and [i["name"] for i in home["items"]] == ["ARTISTS", "ALBUMS", "FOLDERS"]
    arts = await ctrl.handle_cmd(None, "browse.open", {"path": home["items"][0]["uri"]})
    assert [i["name"] for i in arts["items"]] == ["Miles Davis", "Sade"] and arts["items"][0]["type"] == "artist" and arts["items"][0]["playable"]
    miles = await ctrl.handle_cmd(None, "browse.open", {"path": arts["items"][0]["uri"]})
    assert [i["name"] for i in miles["items"]] == ["Kind of Blue", "Sketches of Spain"] and miles["header"]["type"] == "artist"
    alb = await ctrl.handle_cmd(None, "browse.open", {"path": miles["items"][0]["uri"]})
    assert alb["title"] == "Kind of Blue" and [i["name"] for i in alb["items"]] == ["So What", "Freddie Freeloader"]
    assert alb["header"]["type"] == "album" and alb["header"]["subtitle"] == "Miles Davis" and alb["header"]["uri"] == miles["items"][0]["uri"]
    t = alb["items"][0]
    assert t["uri"] == f"nas:file:{sid}:Miles%20Davis/Kind%20of%20Blue/01%20So%20What.flac" and t["duration_ms"] == 545000 and t["image"].startswith("/nas/art?s=")
    albums = await ctrl.handle_cmd(None, "browse.open", {"path": f"nas:albums:{sid}"})
    assert [i["name"] for i in albums["items"]] == ["Kind of Blue", "Love Deluxe", "Sketches of Spain"]


async def test_fake_mpd_behaves_like_the_real_one_for_or_and_grouped_lists(ctrl):
    """Pi finding with MPD 0.24: no OR in filters (ACK "'AND' expected"), and a grouped list folds repeated keys: {albumartist: X, album: [A, B]}."""
    await add_smb(ctrl)
    with pytest.raises(MpdError, match="'AND' expected"):
        await ctrl.mpd.call("find", '((base "nas-fileserver") AND ((artist == "a") OR (albumartist == "a")))')
    rows = await ctrl.mpd.call("list", "album", '(base "nas-fileserver")', "group", "albumartist")
    assert rows == [{"albumartist": "Miles Davis", "album": ["Kind of Blue", "Sketches of Spain"]}, {"albumartist": "Sade", "album": "Love Deluxe"}]


async def test_browse_artist_matches_artist_or_albumartist_with_two_queries(ctrl):
    ctrl.mpd.lib.storages[SMB_URI] = [*SONGS,
        song("Various/Comp/01 Guest.flac", "Guest Spot", "Sade", "Compilation", 1, albumartist="Various Artists"),
        song("Various/Comp/02 Other.flac", "Other", "Someone Else", "Compilation", 2, albumartist="Various Artists")]
    sid = await add_smb(ctrl)
    sade = await ctrl.handle_cmd(None, "browse.open", {"path": f"nas:artist:{sid}:Sade"})
    assert [i["name"] for i in sade["items"]] == ["Compilation", "Love Deluxe"]
    va = await ctrl.handle_cmd(None, "browse.open", {"path": f"nas:artist:{sid}:Various%20Artists"})
    assert [i["name"] for i in va["items"]] == ["Compilation"]
    comp = await ctrl.handle_cmd(None, "browse.open", {"path": va["items"][0]["uri"]})
    assert [i["name"] for i in comp["items"]] == ["Guest Spot", "Other"]
    found = await ctrl.handle_cmd(None, "browse.search", {"source": "nas", "q": "various"})
    assert [s["title"] for s in found["sections"]] == ["ARTISTS"] and found["sections"][0]["items"][0]["name"] == "Various Artists"


async def test_browse_folders_and_two_servers(ctrl):
    a = await add_smb(ctrl)
    b = (await ctrl.handle_cmd(None, "nas.add", {"type": "nfs", "host": "10.0.0.9", "path": "/export/music"}))["id"]
    home = await ctrl.handle_cmd(None, "browse.open", {"path": "nas:home"})
    assert [i["name"] for i in home["items"]] == ["FILESERVER", "MUSIC"] and home["items"][1]["subtitle"] == "NFS"
    root = await ctrl.handle_cmd(None, "browse.open", {"path": f"nas:dir:{a}:"})
    assert [(i["name"], i["type"]) for i in root["items"]] == [("Miles Davis", "folder"), ("Sade", "folder")]
    sub = await ctrl.handle_cmd(None, "browse.open", {"path": root["items"][0]["uri"]})
    assert [i["name"] for i in sub["items"]] == ["Kind of Blue", "Sketches of Spain"]
    files = await ctrl.handle_cmd(None, "browse.open", {"path": sub["items"][0]["uri"]})
    assert [i["type"] for i in files["items"]] == ["track", "track"] and files["header"]["uri"] == sub["items"][0]["uri"]
    nfs = await ctrl.handle_cmd(None, "browse.open", {"path": f"nas:dir:{b}:Jazz"})
    assert nfs["items"][0]["name"] == "Take Five"


async def test_browse_errors_and_empty_states(ctrl):
    home = await ctrl.handle_cmd(None, "browse.open", {"path": "nas:home"})
    assert home["sections"] == [{"title": "NAS NOT CONFIGURED", "items": [], "notice": True}]
    ctrl.mpd.lib.mount_errors[SMB_URI] = "Failed to mount: connection refused"
    sid = await add_smb(ctrl)
    with pytest.raises(CommandError, match="OFFLINE|CANNOT REACH"):
        await ctrl.handle_cmd(None, "browse.open", {"path": f"nas:artists:{sid}"})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "browse.open", {"path": "nas:artists:nope"})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "browse.open", {"path": "nas:wat"})


async def test_search_groups_over_mpd(ctrl):
    await add_smb(ctrl)
    r = await ctrl.handle_cmd(None, "browse.search", {"q": "miles", "source": "nas"})
    assert [s["title"] for s in r["sections"]] == ["ARTISTS"] and r["sections"][0]["items"][0]["name"] == "Miles Davis"
    r = await ctrl.handle_cmd(None, "browse.search", {"q": "so what", "source": "nas"})
    assert [s["title"] for s in r["sections"]] == ["TRACKS"] and r["sections"][0]["items"][0]["uri"].startswith("nas:file:")
    r = await ctrl.handle_cmd(None, "browse.search", {"q": "blue", "source": "nas"})
    assert [s["title"] for s in r["sections"]] == ["ALBUMS"] and r["sections"][0]["items"][0]["name"] == "Kind of Blue"
    r = await ctrl.handle_cmd(None, "browse.search", {"q": "e", "source": "nas", "types": ["track"]})
    assert r["items"] and r["next_offset"] is None


# ------------------------------------------------------------------ play + queue (MPD)
async def test_play_album_then_queue_actions(ctrl):
    await add_smb(ctrl)
    album = "nas:album:fileserver:Miles%20Davis:Kind%20of%20Blue"
    r = await ctrl.handle_cmd(None, "browse.play", {"uri": album, "action": "now"})
    assert r["added"] == 2 and ctrl.now["source"] == "nas"
    lib = ctrl.mpd.lib
    assert [s["title"] for s in lib.queue] == ["So What", "Freddie Freeloader"] and lib.cur == 0 and lib.random == 0
    # next / queue
    await ctrl.handle_cmd(None, "browse.play", {"uri": "nas:artist:fileserver:Sade", "action": "queue"})
    await ctrl.handle_cmd(None, "browse.play", {"uri": "nas:file:fileserver:Miles%20Davis/Sketches%20of%20Spain/01%20Concierto.flac", "action": "next"})
    assert [s["title"] for s in lib.queue] == ["So What", "Concierto de Aranjuez", "Freddie Freeloader", "No Ordinary Love"]
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "nas"})
    assert q["current"]["name"] == "So What" and [i["name"] for i in q["upcoming"]] == ["Concierto de Aranjuez", "Freddie Freeloader", "No Ordinary Love"]
    assert [i["index"] for i in q["upcoming"]] == [0, 1, 2] and all(i["jumpable"] for i in q["upcoming"]) and q["capabilities"]["remove"]
    # move, remove, jump
    await ctrl.handle_cmd(None, "queue.move", {"source": "nas", "from": 2, "to": 0})
    assert [s["title"] for s in lib.queue][1] == "No Ordinary Love"
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "nas"})
    await ctrl.handle_cmd(None, "queue.remove", {"source": "nas", "id": q["upcoming"][1]["id"]})
    assert [s["title"] for s in lib.queue] == ["So What", "No Ordinary Love", "Freddie Freeloader"]
    await ctrl.handle_cmd(None, "queue.jump", {"source": "nas", "index": 1})
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "nas"})
    assert q["current"]["name"] == "Freddie Freeloader" and [i["name"] for i in q["previous"]] == ["So What", "No Ordinary Love"] and q["upcoming"] == []
    # shuffle, repeat
    await ctrl.handle_cmd(None, "queue.shuffle", {"source": "nas", "on": True})
    await ctrl.handle_cmd(None, "queue.repeat", {"source": "nas", "mode": "one"})
    assert (lib.random, lib.repeat, lib.single) == (1, 1, 1)
    assert (await ctrl.handle_cmd(None, "queue.get", {"source": "nas"}))["modes"] == {"random": True, "repeat": "one"}
    await ctrl.handle_cmd(None, "queue.repeat", {"source": "nas", "mode": "all"})
    assert (lib.repeat, lib.single) == (1, 0)
    for bad in ({"source": "nas", "on": "yes"}, ):
        with pytest.raises(CommandError):
            await ctrl.handle_cmd(None, "queue.shuffle", bad)
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "queue.repeat", {"source": "nas", "mode": "sideways"})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "queue.shuffle", {"source": "spotify", "on": True})
    # clear removes what comes after the playing song, never the song itself
    await ctrl.handle_cmd(None, "queue.jump", {"source": "nas", "id": lib.queue[0]["id"]})
    await ctrl.handle_cmd(None, "queue.clear", {"source": "nas"})
    assert [s["title"] for s in lib.queue] == ["So What"] and lib.cur == 0


async def test_play_from_here_and_shuffle_play(ctrl):
    await add_smb(ctrl)
    album = "nas:album:fileserver:Miles%20Davis:Kind%20of%20Blue"
    t2 = "nas:file:fileserver:Miles%20Davis/Kind%20of%20Blue/02%20Freddie%20Freeloader.flac"
    r = await ctrl.handle_cmd(None, "browse.play", {"path": album, "action": "from_here", "from_item_id": t2, "index": 1})
    lib = ctrl.mpd.lib
    assert r["mode"] == "queue" and lib.cur == 1 and len(lib.queue) == 2
    r = await ctrl.handle_cmd(None, "browse.play", {"uri": "nas:artist:fileserver:Miles%20Davis", "action": "now", "shuffle": True})
    assert lib.random == 1 and len(lib.queue) == 3
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "browse.play", {"uri": "nas:file:fileserver:nope.flac", "action": "now"})
    with pytest.raises(CommandError):
        await ctrl.handle_cmd(None, "browse.play", {"uri": "nas:file:ghost:x.flac", "action": "now"})


async def test_now_playing_gets_a_cover_and_queue_broadcast_follows_mpd(ctrl):
    await add_smb(ctrl)
    await ctrl.handle_cmd(None, "browse.play", {"uri": "nas:album:fileserver:Miles%20Davis:Kind%20of%20Blue", "action": "now"})
    frag = await ctrl.mpd.poll()
    assert frag["title"] == "So What" and frag["cover_url"].startswith("/nas/art?s=fileserver&u=Miles%20Davis")
    await ctrl._mpd_step()
    ctrl.mpd.lib.c_addid("nas-fileserver/Sade/Love Deluxe/01 No Ordinary Love.flac")       # another MPD client changes the queue
    ctrl._queue_sources.clear()
    await ctrl._mpd_step()
    assert "nas" in ctrl._queue_sources


async def test_art_route_proxies_mpd_and_dlna_covers(ctrl, net):
    await add_smb(ctrl)
    ctrl.mpd.lib.art["nas-fileserver/Miles Davis/Kind of Blue/01 So What.flac"] = b"\x89PNG\r\n\x1a\nxxxx"
    data, ctype = await ctrl.nas.art("fileserver", "Miles Davis/Kind of Blue/01 So What.flac")
    assert ctype == "image/png" and data.startswith(b"\x89PNG")
    assert await ctrl.nas.art("fileserver", "Sade/none.flac") is None
    d = (await ctrl.handle_cmd(None, "nas.add", {"type": "dlna", "name": "D", "udn": "uuid:abc-123", "location": "http://192.168.1.40:8200/rootDesc.xml"}))["id"]
    data, ctype = await ctrl.nas.art(d, "http://192.168.1.40:8200/art/1.jpg")
    assert ctype == "image/jpeg"
    with pytest.raises(N.NasError):
        await ctrl.nas.art(d, "http://evil.example/x.jpg")                             # only the server's own host


# ------------------------------------------------------------------ DLNA browse / play
async def test_dlna_browse_search_and_play(ctrl, net):
    sid = (await ctrl.handle_cmd(None, "nas.add", {"type": "dlna", "name": "Mini", "udn": "uuid:abc-123", "location": "http://192.168.1.40:8200/rootDesc.xml"}))["id"]
    home = await ctrl.handle_cmd(None, "browse.open", {"path": "nas:home"})
    assert home["title"] == "Mini" and [(i["name"], i["type"]) for i in home["items"]] == [("Albums", "folder")]
    folder = await ctrl.handle_cmd(None, "browse.open", {"path": home["items"][0]["uri"]})
    alb = folder["items"][0]
    assert alb["type"] == "album" and alb["playable"] and alb["browsable"] and alb["subtitle"] == "John Coltrane"
    page = await ctrl.handle_cmd(None, "browse.open", {"path": alb["uri"]})
    assert [i["name"] for i in page["items"]] == ["Moment's Notice", "Locomotion"] and page["header"]["name"] == "Blue Train"
    assert page["items"][0]["image"].startswith("/nas/art?s=mini&u=http") and page["items"][0]["duration_ms"] == 545000
    r = await ctrl.handle_cmd(None, "browse.search", {"q": "moment", "source": "nas"})
    assert [s["title"] for s in r["sections"]][0] == "TRACKS"
    net.search_caps = "upnp:class"
    ctrl._nas_provider._search.clear()
    with pytest.raises(CommandError, match="SEARCH FAILED"):
        await ctrl.handle_cmd(None, "browse.search", {"q": "moment", "source": "nas"})
    # play the album: http streams with tags, covers and uris kept for the queue
    r = await ctrl.handle_cmd(None, "browse.play", {"uri": alb["uri"], "action": "now"})
    lib = ctrl.mpd.lib
    assert r["added"] == 2 and [s["file"] for s in lib.queue] == ["http://192.168.1.40:8200/MediaItems/1.flac", "http://192.168.1.40:8200/MediaItems/2.flac"]
    assert lib.queue[0]["title"] == "Moment's Notice" and lib.queue[0]["artist"] == "John Coltrane" and lib.queue[0]["album"] == "Blue Train"
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "nas"})
    assert q["current"]["image"].startswith("/nas/art?s=mini") and q["current"]["uri"] == "nas:item:mini:64%241%241"
    frag = await ctrl.mpd.poll()
    assert frag["cover_url"].startswith("/nas/art?s=mini&u=http")
    # a single item
    await ctrl.handle_cmd(None, "browse.play", {"uri": page["items"][1]["uri"], "action": "queue"})
    assert len(lib.queue) == 3


async def test_dlna_hides_pictures_and_video_roots(ctrl, net):
    def folder(i, title, cls="object.container.storageFolder"):
        return f'<container id="{i}" parentID="0" childCount="5"><dc:title>{title}</dc:title><upnp:class>{cls}</upnp:class></container>'
    real = net.http

    async def http(method, url, body=None, *a, **k):
        if url.endswith("/ctl/ContentDir") and b"<ObjectID>0</ObjectID>" in (body or b"") and b"BrowseMetadata" not in body:
            kids = [FOLDER_C, folder("1", "Music"), folder("3", "Pictures"), folder("2", "Video"), folder("p", "Photos"),
                    folder("x", "Holiday", "object.container.album.photoAlbum")]
            return 200, soap(didl(*kids), 6, 6)
        return await real(method, url, body, *a, **k)
    await ctrl.handle_cmd(None, "nas.add", {"type": "dlna", "name": "Mini", "udn": "uuid:abc-123", "location": "http://192.168.1.40:8200/rootDesc.xml"})
    ctrl.nas.http = http
    home = await ctrl.handle_cmd(None, "browse.open", {"path": "nas:home"})
    assert [i["name"] for i in home["items"]] == ["Albums", "Music"]            # only the top level hides "Pictures"/"Video"/"Photos"; a photo album is hidden anywhere
    assert D.is_non_audio_container({"kind": "container", "cls": "object.container.storageFolder", "title": "Video"}, True)
    assert not D.is_non_audio_container({"kind": "container", "cls": "object.container.storageFolder", "title": "Video"}, False)


async def test_avahi_dedupes_by_name_and_drops_loopback():
    text = ("=;lo;IPv4;pi;_smb._tcp;local;pi.local;127.0.0.1;445;\n=;eth0;IPv4;pi;_smb._tcp;local;pi.local;192.168.1.5;445;\n"
            "=;eth0;IPv4;pi;_smb._tcp;local;pi.local;169.254.3.3;445;\n=;lo;IPv4;only-lo;_smb._tcp;local;x.local;127.0.1.1;445;\n")
    assert [(r["name"], r["host"]) for r in N.parse_avahi(text)] == [("pi", "192.168.1.5")]
    text2 = "=;eth0;IPv4;pi;_smb._tcp;local;pi.local;169.254.3.3;445;\n=;eth0;IPv4;pi;_smb._tcp;local;pi.local;192.168.1.5;445;\n"
    assert [r["host"] for r in N.parse_avahi(text2)] == ["192.168.1.5"]


async def test_dlna_discovery_keeps_the_friendly_name_as_given(ctrl):
    r = await ctrl.handle_cmd(None, "nas.discover", {"type": "dlna"})
    assert r["servers"][0]["name"] == "Living Room MiniDLNA"


async def test_dlna_server_down_is_a_clean_error(ctrl, net):
    await ctrl.handle_cmd(None, "nas.add", {"type": "dlna", "name": "Mini", "udn": "uuid:abc-123", "location": "http://192.168.1.40:8200/rootDesc.xml"})
    net.dlna_up = False
    ctrl.nas._dlna_at.clear()
    await ctrl.nas.poll()
    with pytest.raises(CommandError, match="DOES NOT ANSWER|MINI"):
        await ctrl.handle_cmd(None, "browse.open", {"path": "nas:home"})


async def test_cover_and_state_never_carry_passwords_over_websocket(env, net):
    from aiohttp.test_utils import TestClient, TestServer
    from amber.backend.app import create_app
    c = Controller(MockCamilla(), MockMpd(), throttle_s=0.01, state_delay_s=0.01, version="t")
    c.nas.run, c.mpd.lib.storages[SMB_URI] = net.run, SONGS
    c.mpd.lib.art["nas-fileserver/Sade/Love Deluxe/01 No Ordinary Love.flac"] = b"\xff\xd8\xffjpg"
    client = TestClient(TestServer(create_app(c, mock=True)))
    await client.start_server()
    try:
        ws = await client.ws_connect("/ws")
        await ws.receive_json(); await ws.receive_json()
        await ws.send_json({"type": "cmd", "id": 1, "cmd": "nas.add", "args": {"type": "smb", "name": "Fileserver", "host": "nas.lan", "share": "Music", "username": "me", "password": "hunter2"}})
        seen = []
        while True:
            m = await ws.receive_json()
            seen.append(json.dumps(m))
            if m["type"] == "reply":
                break
        assert m["ok"] and not any("hunter2" in x for x in seen)
        state = await (await client.get("/api/state")).text()
        assert "hunter2" not in state and '"nas"' in state
        r = await client.get("/nas/art", params={"s": "fileserver", "u": "Sade/Love Deluxe/01 No Ordinary Love.flac"})
        assert r.status == 200 and r.content_type == "image/jpeg"
        assert (await client.get("/nas/art", params={"s": "ghost", "u": "x"})).status == 404
        await ws.close()
    finally:
        await client.close()


# ---- impl-queue: the same track may be queued several times on NAS too
async def test_nas_can_queue_the_same_track_twice(ctrl):
    await add_smb(ctrl)
    uri = "nas:file:fileserver:Miles%20Davis/Sketches%20of%20Spain/01%20Concierto.flac"
    await ctrl.handle_cmd(None, "browse.play", {"uri": uri, "action": "now"})
    await ctrl.handle_cmd(None, "browse.play", {"uri": uri, "action": "queue"})
    await ctrl.handle_cmd(None, "browse.play", {"uri": uri, "action": "queue"})
    q = await ctrl.handle_cmd(None, "queue.get", {"source": "nas"})
    assert [i["name"] for i in q["upcoming"]] == ["Concierto de Aranjuez"] * 2
