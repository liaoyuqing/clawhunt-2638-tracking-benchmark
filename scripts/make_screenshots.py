"""Render report and log pages to PNG with a headless browser.

Optional helper: it needs a Chromium-based browser on this machine and is not
required by the benchmark itself. Run it after python -m bench.run.

    python scripts/make_screenshots.py
"""

from __future__ import annotations

import html
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKS = ROOT / "docs" / "checks"

def _installed_browsers() -> list[str]:
    roots = [
        os.environ.get("ProgramFiles(x86)", ""),
        os.environ.get("ProgramFiles", ""),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    relatives = [
        r"Microsoft\Edge\Application\msedge.exe",
        r"Google\Chrome\Application\chrome.exe",
    ]
    return [str(Path(root) / rel) for root in roots if root for rel in relatives]


BROWSERS = _installed_browsers()


def find_browser() -> str:
    override = os.environ.get("BENCH_BROWSER", "").strip()
    if override and Path(override).exists():
        return override
    for candidate in BROWSERS:
        if Path(candidate).exists():
            return candidate
    found = shutil.which("msedge") or shutil.which("chrome") or shutil.which("chromium")
    if found:
        return found
    raise SystemExit("no Chromium-based browser found; skip the screenshot step")


def _ascii(path: Path) -> bool:
    try:
        str(path).encode("ascii")
    except UnicodeEncodeError:
        return False
    return True


def shoot(browser: str, page: Path, out: Path, height: int) -> None:
    """Screenshot page into out.

    A Chromium command line and file:// URI do not survive a non-ASCII working
    path (the argument is re-encoded in the console code page), so when the
    repository lives under a non-ASCII path the page and the output are staged
    in an ASCII temporary directory and the result is moved back.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    stage = None
    if _ascii(page) and _ascii(out):
        page_arg, out_arg = page, out
    else:
        stage = Path(tempfile.mkdtemp(prefix="bench-shot-"))
        page_arg = stage / "page.html"
        shutil.copyfile(page, page_arg)
        if page.suffix.lower() != ".html":
            page_arg = page_arg.with_suffix(page.suffix)
            shutil.copyfile(page, page_arg)
        out_arg = stage / "shot.png"
    args = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--allow-file-access-from-files",
        "--force-device-scale-factor=1",
        "--window-size=1500," + str(height),
        "--screenshot=" + str(out_arg),
        page_arg.as_uri(),
    ]
    subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
    # Edge on Windows can return before the renderer has flushed the PNG, so
    # wait for a non-empty, size-stable file instead of assuming it is there.
    deadline = time.time() + 120
    last_size = -1
    while time.time() < deadline:
        if out_arg.exists():
            size = out_arg.stat().st_size
            if size > 0 and size == last_size:
                break
            last_size = size
        time.sleep(1)
    if stage is not None:
        if not out_arg.exists():
            shutil.rmtree(stage, ignore_errors=True)
            raise SystemExit("headless browser produced no screenshot for " + page.name)
        shutil.move(str(out_arg), str(out))
        shutil.rmtree(stage, ignore_errors=True)


def trim(path: Path, pad: int = 24) -> tuple[int, int]:
    """Crop the uniform background strip at the bottom; return the final size."""
    from PIL import Image

    image = Image.open(path).convert("RGB")
    width, height = image.size
    pixels = image.load()
    colors = image.getcolors(maxcolors=1 << 24) or [(1, (0, 0, 0))]
    background = max(colors, key=lambda item: item[0])[1]
    last = 0
    for y in range(height - 1, -1, -1):
        row_has_content = any(pixels[x, y] != background for x in range(0, width, 3))
        if row_has_content:
            last = y
            break
    bottom = min(height, last + pad)
    if bottom < height:
        image.crop((0, 0, width, bottom)).save(path)
    return (width, bottom)


def terminal_page(log_path: Path, out_page: Path) -> None:
    text = log_path.read_text(encoding="utf-8")
    body = (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<style>"
        "body{margin:0;background:#0f141b;color:#d7e1ee;font-family:Consolas,'Courier New',monospace;}"
        ".bar{background:#1b2330;color:#9fb0c6;padding:10px 16px;font-size:13px;border-bottom:1px solid #2a3546;}"
        "pre{margin:0;padding:16px 18px;font-size:13px;line-height:1.5;white-space:pre-wrap;}"
        "</style></head><body><div class=\"bar\">python -m bench.run --sizes 10000,100000,500000  ·  "
        + html.escape(log_path.name)
        + "</div><pre>"
        + html.escape(text)
        + "</pre></body></html>"
    )
    out_page.write_text(body, encoding="utf-8")


def main() -> int:
    browser = find_browser()
    report_html = ROOT / "docs" / "bench-report.html"
    if not report_html.exists():
        raise SystemExit("docs/bench-report.html missing; run python -m bench.run first")
    report_png = CHECKS / "bench-report.png"
    shoot(browser, report_html, report_png, 9000)
    print("bench-report.png", trim(report_png))
    biggest = sorted(CHECKS.glob("bench-[0-9]*.log"))[-1]
    page = CHECKS / "terminal-view.html"
    terminal_page(biggest, page)
    terminal_png = CHECKS / "bench-run-terminal.png"
    shoot(browser, page, terminal_png, 5000)
    print("bench-run-terminal.png", trim(terminal_png))
    print("screenshots written to docs/checks")
    return 0


if __name__ == "__main__":
    sys.exit(main())
