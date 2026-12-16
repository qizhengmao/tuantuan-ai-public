"""Check the actual cacheable idle loops shipped to Chromium."""
from hashlib import sha256
from pathlib import Path
import re

from PIL import Image
import pytest

WEB = Path(__file__).resolve().parents[1] / "web"


@pytest.mark.parametrize("skin", ["tuan", "ling"])
@pytest.mark.parametrize("pose", ["idle", "look", "stretch"])
def test_idle_loop_has_motion_and_no_rectangular_background(skin, pose):
    frames = {"idle": 75 if skin == "tuan" else 90, "look": 72, "stretch": 68}[pose]
    with Image.open(WEB / f"{pose}-{skin}.webp") as anim:
        assert anim.is_animated and anim.n_frames == frames
        assert anim.size == (264, 300) and anim.mode == "RGBA" and anim.info["loop"] == 0
        poses = set()
        for k in range(frames):
            anim.seek(k)
            anim.load()
            assert anim.info["duration"] == 50
            for x in (0, anim.width-1):
                for y in (0, anim.height-1):
                    assert anim.getpixel((x, y))[3] == 0
            assert anim.getpixel((132, 161))[3] == 255
            poses.add(sha256(anim.tobytes()).digest())
        assert len(poses) >= frames // 2


def test_desktop_asset_versions_are_current():
    html = (WEB / "pet.html").read_text(encoding="utf-8")
    paths = re.findall(r'/static/([\w./-]+\.(?:js|css|svg|webp))(?:\?v=([\da-f]+))?(?=")', html)
    assert {"idle-tuan.webp", "idle-ling.webp", "pet.js", "daily.js"} <= {name for name, _ in paths}
    for name, tag in paths:
        assert tag == sha256((WEB / name).read_bytes()).hexdigest()[:16], name
