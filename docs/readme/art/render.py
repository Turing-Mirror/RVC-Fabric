"""把截图渲染成 README 配图（stage.html + 无界面 Chrome）。

用法：python render.py <配置.json>
配置是一个列表，每项包含 out（输出 PNG）、shot（截图），可选 logo、logoh、title、bg1、bg2。
路径相对配置文件所在目录。输出图的透明外边会被裁掉。
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from PIL import Image

CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
]
STAGE = Path(__file__).with_name("stage.html")


def chrome() -> Path:
    for p in CHROME_CANDIDATES:
        if p.exists():
            return p
    raise SystemExit("未找到 Chrome 或 Edge")


def render(item: dict, base: Path) -> None:
    params = {k: v for k, v in item.items() if k != "out"}
    for key in ("shot", "logo"):
        if key in params:
            params[key] = (base / params[key]).resolve().as_uri()
    url = STAGE.resolve().as_uri() + "?" + urlencode(params)
    out = (base / item["out"]).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "raw.png"
        subprocess.run(
            [str(chrome()), "--headless=new", "--disable-gpu", "--hide-scrollbars",
             "--allow-file-access-from-files", "--default-background-color=00000000",
             "--window-size=1400,1400", f"--screenshot={raw}", url],
            check=True, capture_output=True,
        )
        img = Image.open(raw).convert("RGBA")
        img.crop(img.getbbox()).save(out, optimize=True)
    print(f"{out}")


def main() -> None:
    cfg = Path(sys.argv[1])
    for item in json.loads(cfg.read_text(encoding="utf-8")):
        render(item, cfg.parent)


if __name__ == "__main__":
    main()
