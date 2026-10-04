"""Example custom attachment: days until a date. Copy into ~/ledmatrix/custom/ on the Pi and press Reload."""
from datetime import date

import glyphs
from attachments import Attachment, Show


class Countdown(Attachment):
    kind = "countdown"
    title = "Days until"
    description = "Counts down to a date."
    multiple = True
    settings_schema = {
        "date": {"type": "text", "default": "2026-12-25", "label": "Date (YYYY-MM-DD)"},
        "color": {"type": "color", "default": "#ff3366", "label": "Colour"},
    }

    def render(self, ctx):
        try:
            days = (date.fromisoformat(str(self.s("date"))) - date.today()).days
        except ValueError:
            return None
        img = glyphs.blank()
        n = str(days)
        glyphs.tiny(img, n, max(0, (glyphs.W - glyphs.tiny_width(n)) // 2), 3, glyphs.hex_color(self.s("color")))
        glyphs.tiny(img, "DAYS", 0, 9, (120, 120, 120))
        return Show([img], seconds=5)
