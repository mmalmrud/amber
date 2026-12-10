"""DLNA / UPnP MediaServer access: SSDP discovery, device description, ContentDirectory Browse/Search (SOAP over HTTP), DIDL-Lite parsing.

Everything network-facing is injected (`http(method, url, body, headers) -> (status, bytes)` and `ssdp(st, timeout) -> [response text]`),
so the tests feed canned XML. The parsers are pure functions.
"""
from __future__ import annotations

import asyncio
import re
import socket
import xml.etree.ElementTree as ET
from typing import Any, Awaitable, Callable
from urllib.parse import urljoin, urlparse

MEDIA_SERVER = "urn:schemas-upnp-org:device:MediaServer:1"
CD_SERVICE = "urn:schemas-upnp-org:service:ContentDirectory:1"
SSDP_ADDR = ("239.255.255.250", 1900)
MAX_XML = 4_000_000
PAGE = 100

NS = {"d": "urn:schemas-upnp-org:device-1-0", "didl": "urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/",
      "dc": "http://purl.org/dc/elements/1.1/", "upnp": "urn:schemas-upnp-org:metadata-1-0/upnp/",
      "s": "http://schemas.xmlsoap.org/soap/envelope/"}

Http = Callable[..., Awaitable[tuple[int, bytes]]]


class DlnaError(Exception):
    pass


def _xml(data: bytes | str) -> ET.Element:
    if len(data) > MAX_XML:
        raise DlnaError("response too large")
    if isinstance(data, bytes) and re.search(rb"<!ENTITY", data[:4096], re.I):
        raise DlnaError("refused: XML entities")
    try:
        return ET.fromstring(data)
    except ET.ParseError as e:
        raise DlnaError(f"bad XML ({e})") from e


# ---------------------------------------------------------------- SSDP
def parse_ssdp(text: str) -> dict | None:
    """One SSDP response (or NOTIFY) -> {st, usn, location, server}; None when it has no LOCATION."""
    head, *_ = text.replace("\r\n", "\n").split("\n\n", 1)
    lines = head.split("\n")
    h = {}
    for line in lines[1:]:
        k, sep, v = line.partition(":")
        if sep:
            h[k.strip().lower()] = v.strip()
    if not h.get("location"):
        return None
    return {"st": h.get("st") or h.get("nt", ""), "usn": h.get("usn", ""), "location": h["location"], "server": h.get("server", "")}


def udn_of_usn(usn: str) -> str:
    return usn.split("::", 1)[0]


def parse_description(xml: bytes | str, base: str) -> dict | None:
    """Device description -> {udn, name, manufacturer, model, control_url} for a MediaServer with a ContentDirectory service."""
    root = _xml(xml)
    dev = root.find("d:device", NS)
    if dev is None:
        return None
    if MEDIA_SERVER.rsplit(":", 1)[0] not in (dev.findtext("d:deviceType", "", NS) or ""):
        return None
    control = None
    for svc in dev.iter("{%s}service" % NS["d"]):
        if (svc.findtext("d:serviceType", "", NS) or "").startswith(CD_SERVICE.rsplit(":", 1)[0]):
            control = svc.findtext("d:controlURL", "", NS)
    if not control:
        return None
    return {"udn": (dev.findtext("d:UDN", "", NS) or "").strip(), "name": (dev.findtext("d:friendlyName", "", NS) or "").strip(),
            "manufacturer": (dev.findtext("d:manufacturer", "", NS) or "").strip(), "model": (dev.findtext("d:modelName", "", NS) or "").strip(),
            "control_url": urljoin(base, control.strip())}


async def ssdp_search(st: str = MEDIA_SERVER, timeout: float = 3.0) -> list[str]:
    """M-SEARCH on the LAN: the raw responses received within `timeout` seconds."""
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setblocking(False)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
           f"ST: {st}\r\nUSER-AGENT: amber/1.0 UPnP/1.1\r\n\r\n").encode()
    out: list[str] = []
    try:
        for _ in range(2):
            sock.sendto(msg, SSDP_ADDR)
        end = loop.time() + timeout
        while (left := end - loop.time()) > 0:
            try:
                data, _addr = await asyncio.wait_for(loop.sock_recvfrom(sock, 4096), left)
            except asyncio.TimeoutError:
                break
            out.append(data.decode("utf-8", "replace"))
    finally:
        sock.close()
    return out


# ---------------------------------------------------------------- DIDL-Lite
def _dur(s: str | None) -> float | None:
    m = re.match(r"^(\d+):(\d{1,2}):(\d{1,2})(?:\.(\d+))?$", (s or "").strip())
    if not m:
        return None
    return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + (float("0." + m[4]) if m[4] else 0)


def parse_didl(xml: bytes | str, base: str = "") -> list[dict]:
    """DIDL-Lite -> [{id, parent, kind: container|item, title, cls, artist, album, track, duration, url, mime, art, children}]."""
    root = _xml(xml)
    out = []
    for el in root:
        tag = el.tag.rsplit("}", 1)[-1]
        if tag not in ("container", "item"):
            continue
        t = lambda path: (el.findtext(path, "", NS) or "").strip()
        cls = t("upnp:class")
        res = None
        for r in el.findall("didl:res", NS):
            proto = r.get("protocolInfo", "")
            if res is None or ("audio" in proto and "audio" not in res[1]):
                res = ((r.text or "").strip(), proto, r.get("duration"))
        art = t("upnp:albumArtURI")
        o = {"id": el.get("id", ""), "parent": el.get("parentID", ""), "kind": tag, "title": t("dc:title") or el.get("id", ""), "cls": cls,
             "artist": t("upnp:artist") or t("dc:creator"), "album": t("upnp:album"), "track": t("upnp:originalTrackNumber"),
             "duration": _dur(res[2]) if res else None, "url": urljoin(base, res[0]) if res and res[0] else None,
             "mime": (res[1].split(":")[2] if res and res[1].count(":") >= 2 else ""), "art": urljoin(base, art) if art else None}
        if tag == "container":
            cc = el.get("childCount")
            o["children"] = int(cc) if cc and cc.isdigit() else None
        out.append(o)
    return out


def is_audio(o: dict) -> bool:
    return o["kind"] == "item" and o["cls"].startswith("object.item.audioItem") and bool(o["url"])


# Containers that hold no audio: by class anywhere, and the well-known top-level roots of MiniDLNA ("Pictures", "Video") and Plex ("Video", "Photos")
NON_AUDIO_CLASSES = ("object.container.album.photoAlbum", "object.container.channelGroup.videoChannelGroup", "object.container.channelGroup.pictureChannelGroup",
                     "object.container.genre.movieGenre", "object.container.person.movieActor")
NON_AUDIO_ROOTS = {"pictures", "video", "videos", "photos", "photo"}


def is_non_audio_container(o: dict, top: bool = False) -> bool:
    if o["kind"] != "container":
        return False
    return o["cls"].startswith(NON_AUDIO_CLASSES) or (top and o["title"].strip().lower() in NON_AUDIO_ROOTS)


def is_album_like(o: dict) -> bool:
    return o["kind"] == "container" and (o["cls"].startswith("object.container.album") or o["cls"].startswith("object.container.playlistContainer"))


def parse_browse_response(xml: bytes | str, base: str = "") -> tuple[list[dict], int, int]:
    """SOAP BrowseResponse/SearchResponse -> (objects, number returned, total matches). A SOAP fault raises DlnaError."""
    root = _xml(xml)
    fault = root.find(".//s:Fault", NS)
    if fault is not None:
        raise DlnaError("server error " + (fault.findtext(".//{*}errorDescription") or fault.findtext(".//faultstring") or "").strip()[:60])
    resp = next((e for e in root.iter() if e.tag.endswith("BrowseResponse") or e.tag.endswith("SearchResponse")), None)
    if resp is None:
        raise DlnaError("no BrowseResponse")
    result = resp.findtext("Result") or ""
    n = resp.findtext("NumberReturned") or "0"
    total = resp.findtext("TotalMatches") or n
    return parse_didl(result, base) if result.strip() else [], int(n) if n.isdigit() else 0, int(total) if total.isdigit() else 0


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def soap_body(action: str, args: dict[str, Any]) -> bytes:
    inner = "".join(f"<{k}>{_esc(str(v))}</{k}>" for k, v in args.items())
    return ('<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
            's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{CD_SERVICE}">{inner}</u:{action}></s:Body></s:Envelope>').encode()


def search_criteria(q: str, kind: str) -> str:
    q = q.replace("\\", "\\\\").replace('"', '\\"')
    if kind == "album":
        return f'upnp:class derivedfrom "object.container.album" and dc:title contains "{q}"'
    if kind == "artist":
        return f'upnp:class derivedfrom "object.container.person" and dc:title contains "{q}"'
    return f'upnp:class derivedfrom "object.item.audioItem" and dc:title contains "{q}"'


class DlnaClient:
    """ContentDirectory calls against one server (`control_url`)."""

    def __init__(self, http: Http, control_url: str):
        self.http, self.url = http, control_url

    async def _call(self, action: str, args: dict[str, Any]) -> bytes:
        try:
            status, data = await self.http("POST", self.url, soap_body(action, args), {
                "Content-Type": 'text/xml; charset="utf-8"', "SOAPACTION": f'"{CD_SERVICE}#{action}"'})
        except (OSError, asyncio.TimeoutError) as e:
            raise DlnaError(f"cannot reach the server ({type(e).__name__})") from e
        if status >= 500 and b"Fault" not in data:
            raise DlnaError(f"server error {status}")
        if status >= 400 and b"Fault" not in data:
            raise DlnaError(f"server answered {status}")
        return data

    async def browse(self, object_id: str, start: int = 0, count: int = PAGE, flag: str = "BrowseDirectChildren") -> tuple[list[dict], int, int]:
        data = await self._call("Browse", {"ObjectID": object_id, "BrowseFlag": flag, "Filter": "*", "StartingIndex": start,
                                           "RequestedCount": count, "SortCriteria": ""})
        return parse_browse_response(data, self.url)

    async def search_capabilities(self) -> str:
        data = await self._call("GetSearchCapabilities", {})
        el = next((e for e in _xml(data).iter() if e.tag.endswith("SearchCaps")), None)
        return (el.text or "") if el is not None else ""

    async def search(self, criteria: str, start: int = 0, count: int = PAGE, container: str = "0") -> tuple[list[dict], int, int]:
        data = await self._call("Search", {"ContainerID": container, "SearchCriteria": criteria, "Filter": "*", "StartingIndex": start,
                                           "RequestedCount": count, "SortCriteria": ""})
        return parse_browse_response(data, self.url)


def host_of(url: str) -> str:
    return urlparse(url).hostname or ""
