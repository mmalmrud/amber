from pathlib import Path

REAL_REPO = Path(__file__).resolve().parents[2]


def snapshot(*roots: Path) -> dict:
    snap = {}
    for r in roots:
        for p in sorted(r.rglob("*")):
            snap[str(p)] = p.read_bytes() if p.is_file() else None
    return snap


# The real Pi 5 config.txt (trixie): ends in conditional sections.
TRIXIE_CONFIG = """# For more options see https://www.raspberrypi.com/documentation/computers/config_txt.html
dtparam=audio=on
camera_auto_detect=1
display_auto_detect=1
auto_initramfs=1
dtoverlay=vc4-kms-v3d
max_framebuffers=2
disable_fw_kms_setup=1
arm_64bit=1
disable_overscan=1
arm_boost=1

[cm4]
otg_mode=1

[cm5]
dtoverlay=dwc2,dr_mode=host

[pi5]
dtoverlay=nospi10

[all]
"""
