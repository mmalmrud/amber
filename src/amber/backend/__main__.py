"""python -m amber.backend [--host 127.0.0.1] [--port 8080] [--mock-hw]"""
from __future__ import annotations

import argparse
import logging
import time

from aiohttp import web

from amber import settings
from amber.backend.app import create_app
from amber.backend.bluetooth import BluetoothService, DbusFastBus, MockBluetooth
from amber.backend.bridges import BridgeManager, MockBridges
from amber.backend.camilla import CamillaClient, MockCamilla
from amber.backend.controller import Controller
from amber.backend.hardware import DeviceWatcher
from amber.backend.inputs import EvdevInputs, MockInputs
from amber.backend.wm import Desktop
from amber.backend import usbin as usbin_mod
from amber.backend import roomcorr as rc_mod
from amber.backend.network import MockNetworkBackend, NetworkService, NmcliBackend
from amber.backend.mpd import MockMpd, MpdService
from amber.backend.spotify import SoloistClient
from amber.backend.youtube import MockYoutube
from amber.backend.updates import MockUpdates, UpdateService


# aiohttp's access log prints the whole request line, i.e. the query of /spotify/callback (?code=...&state=...): the OAuth code must
# never reach the journal, so the access log is off (the backend logs what matters itself).
RUN_KWARGS = {"print": None, "access_log": None}


def build(mock: bool, network=None) -> Controller:
    cfg = settings.effective()
    svc = cfg["services"]
    if mock:
        ctrl = Controller(MockCamilla(), MockMpd(), poweroff=_log_poweroff, reboot=_log_reboot, restart=_log_restart,
                          youtube=MockYoutube(lambda: ctrl.cfg))
        ctrl.inputs = MockInputs(ctrl.on_input)
        ctrl.bridges = MockBridges()
    else:
        ctrl = Controller(CamillaClient(svc["camilla_host"], svc["camilla_port"]), MpdService(svc["mpd_host"], svc["mpd_port"]),
                          desktop=Desktop(settings.effective),
                          spotify=SoloistClient("127.0.0.1", cfg["spotify"]["ws_port"]) if cfg["spotify"]["enabled"] else None)
        ctrl.inputs = EvdevInputs(ctrl.on_input)
        ctrl.devices = DeviceWatcher(ctrl.on_devices)
        ctrl.bridges = BridgeManager()
    if mock:
        ctrl.usb = usbin_mod.MockUsbIn(lambda: ctrl.cfg, lambda: ctrl._cards, ctrl._usb_changed, source=lambda: ctrl.now["source"],
                                            playing=ctrl.is_playing, trigger=ctrl._usb_auto)
    kw = dict(auto=lambda: bool(ctrl.cfg["system"]["auto_update"]), playing=ctrl.is_playing)
    ctrl.updates = MockUpdates(**kw) if mock else UpdateService(**kw)
    if cfg["bluetooth"]["enabled"]:
        # the live settings (ctrl.cfg), so bluetooth.pair_window_s changes apply to the next window
        ctrl.bluetooth = (MockBluetooth(ctrl.on_bluetooth_change, lambda: ctrl.cfg) if mock
                          else BluetoothService(DbusFastBus(), lambda: ctrl.cfg, ctrl.on_bluetooth_change))
    if mock:      # a synthetic room, a fifth of the real duration: the whole wizard can be clicked through on a dev machine
        ctrl.attach_roomcorr(rc_mod.FakeAudio(realtime=0.05, serial=None), clock=time.monotonic)
    else:
        ctrl.attach_roomcorr(rc_mod.AlsaAudio())
    ctrl.network = NetworkService(network or (MockNetworkBackend() if mock else NmcliBackend()))
    return ctrl


async def _log_poweroff() -> None:
    logging.getLogger("amber").warning("mock-hw: would run `systemctl poweroff`")


async def _log_reboot() -> None:
    logging.getLogger("amber").warning("mock-hw: would run `systemctl reboot`")


async def _log_restart() -> None:
    logging.getLogger("amber").warning("mock-hw: would restart the backend")


def main() -> None:
    ap = argparse.ArgumentParser(prog="python -m amber.backend")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--mock-hw", action="store_true", help="fake CamillaDSP, MPD and inputs (dev machines)")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    origins = tuple(f"http://{h}:{args.port}" for h in ("127.0.0.1", "localhost"))
    web.run_app(create_app(build(args.mock_hw), mock=args.mock_hw, allowed_origins=origins), host=args.host, port=args.port, **RUN_KWARGS)


if __name__ == "__main__":
    main()
