"""Defold editor GUI automation helper (OS level).

Runs under an external Python interpreter that has ``mss``, ``pyautogui``,
``Pillow`` and ``pywinauto`` installed (see README). The MCP server invokes
this script with one subcommand and reads a JSON payload from stdout.

Subcommands::

    screenshot --out <path>            Capture the editor window as PNG
    ocr [--max N] [--grep TEXT]        Locate UI text via Tesseract OCR
    click X Y [--button b] [--double]  Click at window-relative coordinates
    type TEXT                          Type into the focused control
    key COMBO                          Press a key or chord ("ctrl+s")

Coordinates reported by ``ocr`` (bounding boxes and centers) are window-
relative pixels; ``click``/``type``/``key`` apply the window offset internally.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def _fail(message: str) -> None:
    print(json.dumps({"ok": False, "error": message}, ensure_ascii=True))
    sys.exit(1)


def _set_dpi_aware() -> None:
    """Make mss report physical pixels so OCR boxes match pyautogui input."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwarenessContext(-4)  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _find_defold_window():
    """Return the (largest) visible window whose title contains 'Defold'."""
    from pywinauto import Desktop

    best = None
    best_area = 0
    for w in Desktop(backend="win32").windows():
        try:
            title = w.window_text() or ""
            if "defold" not in title.lower():
                continue
            rect = w.rectangle()
            if rect.width() < 400 or rect.height() < 300:
                continue
            area = rect.width() * rect.height()
            if area > best_area:
                best, best_area = w, area
        except Exception:
            continue
    if best is None:
        _fail("No Defold editor window found (title must contain 'Defold').")
    return best


def _window_info(win) -> dict:
    rect = win.rectangle()
    try:
        foreground = bool(win.isForeground())
    except Exception:
        foreground = None
    return {
        "window_title": win.window_text(),
        "size": [rect.width(), rect.height()],
        "offset": [rect.left, rect.top],
        "foreground": foreground,
    }


def _tesseract_exe() -> str:
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for cand in candidates:
        if Path(cand).exists():
            return cand
    found = shutil.which("tesseract")
    if found:
        return found
    _fail("Tesseract not found. Install it (e.g. winget install UB-Mannheim.TesseractOCR).")
    return ""


def _ocr_words(png_path: Path, psm: int = 3, image=None) -> list[dict]:
    """Run Tesseract in TSV mode and return word boxes (window-relative)."""
    tess = _tesseract_exe()
    source = str(png_path) if image is None else image
    proc = subprocess.run(
        [tess, source, "stdout", "--psm", str(psm), "tsv"],
        capture_output=True, text=True, timeout=60,
    )
    if proc.returncode != 0:
        _fail(f"tesseract failed (rc={proc.returncode}): {proc.stderr[-300:]}")
    words: list[dict] = []
    for line in proc.stdout.splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) < 12 or cols[0] != "5":
            continue
        text = cols[11].strip()
        if not text:
            continue
        try:
            conf = float(cols[10])
        except ValueError:
            conf = 0.0
        if conf < 30:
            continue
        x, y, w, h = int(cols[6]), int(cols[7]), int(cols[8]), int(cols[9])
        words.append({
            "text": text,
            "box": [x, y, x + w, y + h],
            "center": [x + w // 2, y + h // 2],
            "confidence": round(conf, 1),
        })
    return words


def _capture_window(win) -> tuple:
    """Grab the window region; return (PIL image, path to temp PNG)."""
    import mss
    from PIL import Image

    _set_dpi_aware()
    rect = win.rectangle()
    with mss.mss() as sct:
        shot = sct.grab({
            "left": rect.left, "top": rect.top,
            "width": rect.width(), "height": rect.height(),
        })
    img = Image.frombytes("RGB", shot.size, shot.rgb)
    tmp = Path(tempfile.mkdtemp(prefix="defold_gui_")) / "capture.png"
    img.save(str(tmp))
    return img, tmp


def _cmd_screenshot(args) -> None:
    win = _find_defold_window()
    _, tmp = _capture_window(win)
    target = Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(tmp, target)
    print(json.dumps({"ok": True, **_window_info(win)}, ensure_ascii=True))


def _cmd_ocr(args) -> None:
    win = _find_defold_window()
    img, tmp = _capture_window(win)

    words = _ocr_words(tmp, psm=3)

    # Second pass on the menu-bar strip (low contrast, small font).
    try:
        strip = img.crop((0, 0, img.width, min(48, img.height)))
        strip = strip.resize((strip.width * 2, strip.height * 2))
        from PIL import ImageEnhance
        strip = ImageEnhance.Contrast(strip).enhance(2.0)
        strip_path = tmp.with_name("menubar.png")
        strip.save(str(strip_path))
        menu_words = _ocr_words(None, psm=7, image=str(strip_path))
        for mw in menu_words:
            box = [v // 2 for v in mw["box"]]
            center = [v // 2 for v in mw["center"]]
            mw["box"], mw["center"] = box, center
        for mw in menu_words:
            dup = any(
                w["text"].lower() == mw["text"].lower()
                and abs(w["box"][0] - mw["box"][0]) < 8
                and abs(w["box"][1] - mw["box"][1]) < 8
                for w in words
            )
            if not dup:
                words.append(mw)
    except Exception:
        pass  # menu pass is best-effort

    if args.grep:
        needle = args.grep.lower()
        words = [w for w in words if needle in w["text"].lower()]
    words = words[: args.max]
    print(json.dumps({"ok": True, "count": len(words), "words": words}, ensure_ascii=True))


def _cmd_click(args) -> None:
    import pyautogui

    win = _find_defold_window()
    offset = _window_info(win)["offset"]
    pyautogui.click(
        offset[0] + args.x, offset[1] + args.y,
        button=args.button, clicks=2 if args.double else 1,
    )
    print(json.dumps({"ok": True, "clicked": [args.x, args.y], **_window_info(win)},
                     ensure_ascii=True))


def _cmd_type(args) -> None:
    import pyautogui

    _find_defold_window()  # ensure the editor exists before typing
    pyautogui.typewrite(args.text, interval=0.02)
    print(json.dumps({"ok": True, "typed": args.text}, ensure_ascii=True))


def _cmd_key(args) -> None:
    import pyautogui

    _find_defold_window()
    keys = [k.strip() for k in args.combo.split("+") if k.strip()]
    if not keys:
        _fail(f"Empty key combo: {args.combo!r}")
    if len(keys) == 1:
        pyautogui.press(keys[0])
    else:
        pyautogui.hotkey(*keys)
    print(json.dumps({"ok": True, "pressed": keys}, ensure_ascii=True))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_shot = sub.add_parser("screenshot")
    p_shot.add_argument("--out", required=True)

    p_ocr = sub.add_parser("ocr")
    p_ocr.add_argument("--max", type=int, default=50)
    p_ocr.add_argument("--grep", default=None)

    p_click = sub.add_parser("click")
    p_click.add_argument("x", type=int)
    p_click.add_argument("y", type=int)
    p_click.add_argument("--button", default="left", choices=["left", "right", "middle"])
    p_click.add_argument("--double", action="store_true")

    p_type = sub.add_parser("type")
    p_type.add_argument("text")

    p_key = sub.add_parser("key")
    p_key.add_argument("combo")

    args = parser.parse_args()
    if os.name != "nt":
        _fail("editor_gui.py is Windows-only (SendInput / pywinauto).")
    {"screenshot": _cmd_screenshot, "ocr": _cmd_ocr, "click": _cmd_click,
     "type": _cmd_type, "key": _cmd_key}[args.command](args)


if __name__ == "__main__":
    main()