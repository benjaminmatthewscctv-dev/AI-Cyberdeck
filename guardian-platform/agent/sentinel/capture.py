"""Tier-2 capture — pixels, only of the remote tool's own window, only once per session.

Preconditions (all enforced by the caller):
    * config.capture_pixels is true
    * a hard rule identified an unsigned / unknown remote-control tool the person does not normally use
    * nothing has been captured yet in this session

What it does: locate the window by title, grab that rectangle only (never the full screen), downscale
to <= 640 px wide, JPEG at quality 60, and hand back bytes. The caller seals the bytes into the
session envelope at once. Nothing is written to disk unsealed, and a failed grab is just None.
"""
from __future__ import annotations

import io

from . import collector


def window_shot(title_substring: str, max_w: int = 640, pid: int | None = None) -> bytes | None:
    rect = collector.window_rect(title_substring, pid=pid)
    if not rect:
        return None
    left, top, w, h = rect
    if w < 80 or h < 60:
        return None
    try:
        import mss
        from PIL import Image
        with mss.mss() as sct:
            raw = sct.grab({"left": left, "top": top, "width": w, "height": h})
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        return None
    if img.width > max_w:
        img = img.resize((max_w, int(img.height * max_w / img.width)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=60)
    return buf.getvalue()
