"""Drawing for a 16x16 display: fonts, icons, scrolling text, the speed-limit sign, and the display's pixel commands."""
from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

W = H = 16
FONT = ImageFont.load_default_imagefont()          # the crisp built-in bitmap font, about 6 x 11 pixels

# 3x5 font: 5 rows of 3 bits, high bit on the left
TINY = {
    " ": [0, 0, 0, 0, 0], "0": [7, 5, 5, 5, 7], "1": [2, 6, 2, 2, 7], "2": [7, 1, 7, 4, 7], "3": [7, 1, 7, 1, 7], "4": [5, 5, 7, 1, 1],
    "5": [7, 4, 7, 1, 7], "6": [7, 4, 7, 5, 7], "7": [7, 1, 2, 2, 2], "8": [7, 5, 7, 5, 7], "9": [7, 5, 7, 1, 7],
    "A": [2, 5, 7, 5, 5], "B": [6, 5, 6, 5, 6], "C": [7, 4, 4, 4, 7], "D": [6, 5, 5, 5, 6], "E": [7, 4, 6, 4, 7], "F": [7, 4, 6, 4, 4],
    "G": [7, 4, 5, 5, 7], "H": [5, 5, 7, 5, 5], "I": [7, 2, 2, 2, 7], "J": [1, 1, 1, 5, 7], "K": [5, 5, 6, 5, 5], "L": [4, 4, 4, 4, 7],
    "M": [5, 7, 7, 5, 5], "N": [6, 5, 5, 5, 5], "O": [7, 5, 5, 5, 7], "P": [6, 5, 6, 4, 4], "Q": [7, 5, 5, 7, 1], "R": [6, 5, 6, 5, 5],
    "S": [7, 4, 7, 1, 7], "T": [7, 2, 2, 2, 2], "U": [5, 5, 5, 5, 7], "V": [5, 5, 5, 5, 2], "W": [5, 5, 7, 7, 5], "X": [5, 5, 2, 5, 5],
    "Y": [5, 5, 2, 2, 2], "Z": [7, 1, 2, 4, 7], ":": [0, 2, 0, 2, 0], "%": [5, 1, 2, 4, 5], "-": [0, 0, 7, 0, 0], ".": [0, 0, 0, 0, 2],
    "°": [2, 5, 2, 0, 0], "/": [1, 1, 2, 4, 4], "?": [7, 1, 2, 0, 2], "!": [2, 2, 2, 0, 2], "+": [0, 2, 7, 2, 0], "=": [0, 7, 0, 7, 0],
    "<": [1, 2, 4, 2, 1], ">": [4, 2, 1, 2, 4], "'": [2, 2, 0, 0, 0], "#": [5, 7, 5, 7, 5], "*": [5, 2, 7, 2, 5], "~": [0, 3, 6, 0, 0],
    ",": [0, 0, 0, 2, 4], ";": [0, 2, 0, 2, 4], "(": [1, 2, 2, 2, 1], ")": [4, 2, 2, 2, 4], "&": [2, 5, 2, 5, 3], "$": [3, 6, 2, 3, 6],
    "@": [2, 5, 7, 4, 3], "_": [0, 0, 0, 0, 7], '"': [5, 5, 0, 0, 0], "[": [3, 2, 2, 2, 3], "]": [6, 2, 2, 2, 6], "·": [0, 0, 2, 0, 0],
}
# 1-pixel-wide glyphs keep "I", "!", "." from leaving a wide hole in scrolled text
NARROW = {"I": [1, 1, 1, 1, 1], "!": [1, 1, 1, 0, 1], ".": [0, 0, 0, 0, 1], ":": [0, 1, 0, 1, 0], "'": [1, 1, 0, 0, 0],
          ",": [0, 0, 0, 1, 1], "1": [3, 1, 1, 1, 1]}
LETTER_GAP = 2          # blank columns between letters: what makes small scrolling text readable
WORD_GAP = 4

# 5x7 digits for the speed-limit number: 7 rows of 5 bits
BIG = {
    "0": [14, 17, 19, 21, 25, 17, 14], "1": [4, 12, 4, 4, 4, 4, 14], "2": [14, 17, 1, 2, 4, 8, 31], "3": [31, 2, 4, 2, 1, 17, 14],
    "4": [2, 6, 10, 18, 31, 2, 2], "5": [31, 16, 30, 1, 1, 17, 14], "6": [6, 8, 16, 30, 17, 17, 14], "7": [31, 1, 2, 4, 8, 8, 8],
    "8": [14, 17, 17, 14, 17, 17, 14], "9": [14, 17, 17, 15, 1, 2, 12], "-": [0, 0, 0, 31, 0, 0, 0], " ": [0] * 7,
}

ICONS = {   # 16x16, '#' = on
    "warning": ["       ##       ", "      ####      ", "      ####      ", "     ##  ##     ", "     ##  ##     ", "    ###  ###    ",
                "    ###  ###    ", "   ####  ####   ", "   ####  ####   ", "  ############  ", "  ######  ####  ", " #######  ##### ",
                " ############## ", "################", "################", "                "],
    "shield": ["    ########    ", "  ############  ", " ############## ", " ############## ", " ###########  # ", " ##########  ## ",
               " ##  #####  ### ", " ###  ###  #### ", " ####  #  ##### ", "  ####   #####  ", "  ###### #####  ", "   ##########   ",
               "    ########    ", "     ######     ", "      ####      ", "       ##       "],
    "check": ["                ", "               #", "              ##", "             ###", "            ### ", "           ###  ",
              "#         ###   ", "##       ###    ", "###     ###     ", " ###   ###      ", "  ### ###       ", "   #####        ",
              "    ###         ", "     #          ", "                ", "                "],
    "x": ["##            ##", "###          ###", " ###        ### ", "  ###      ###  ", "   ###    ###   ", "    ###  ###    ",
          "     ######     ", "      ####      ", "      ####      ", "     ######     ", "    ###  ###    ", "   ###    ###   ",
          "  ###      ###  ", " ###        ### ", "###          ###", "##            ##"],
    "heart": ["                ", "  ####    ####  ", " ######  ###### ", "################", "################", "################",
              "################", " ############## ", "  ############  ", "   ##########   ", "    ########    ", "     ######     ",
              "      ####      ", "       ##       ", "                ", "                "],
    "wifi": ["                ", "    ########    ", "  ############  ", " ####      #### ", "###          ###", "##   ######   ##",
             "    ########    ", "   ###    ###   ", "   #        #   ", "      ####      ", "     ######     ", "     ##  ##     ",
             "                ", "       ##       ", "      ####      ", "       ##       "],
    "thermo": ["      ###       ", "     ## ##      ", "     ## ## ##   ", "     ## ##      ", "     ## ## ##   ", "     ## ##      ",
               "     ##### ##   ", "     #####      ", "     #####      ", "    #######     ", "   #########    ", "   #########    ",
               "   #########    ", "    #######     ", "     #####      ", "                "],
    "bell": ["       ##       ", "     ######     ", "    ########    ", "   ##########   ", "   ##########   ", "   ##########   ",
             "   ##########   ", "   ##########   ", "  ############  ", "  ############  ", " ############## ", "################",
             "                ", "      ####      ", "       ##       ", "                "],
    "smile": ["     ######     ", "   ##########   ", "  ############  ", " ####  ##  #### ", " ####  ##  #### ", "################",
              "################", "################", "##  ########  ##", "###  ######  ###", " ###        ### ", " ############## ",
              "  ############  ", "   ##########   ", "     ######     ", "                "],
    "car": ["                ", "                ", "                ", "    ########    ", "   ##########   ", "  ##  ####  ##  ",
            "  ##  ####  ##  ", " ############## ", "################", "################", "################", "################",
            "  ###      ###  ", "  ###      ###  ", "                ", "                "],
    "satellite": ["##              ", "###     ##      ", " ###   ####     ", "  ### ######    ", "   ##########   ", "    ##########  ",
                  "    ########### ", "   ######## ### ", "  ########   ## ", "   ######       ", "    ####   ##   ", "     ##   ##  # ",
                  "         ##  ## ", "        ##  ##  ", "           ##   ", "                "],
}
ICON_COLORS = {"warning": (255, 40, 0), "shield": (40, 120, 255), "check": (0, 220, 60), "x": (255, 0, 0), "heart": (255, 0, 60),
               "wifi": (0, 160, 255), "thermo": (255, 120, 0), "bell": (255, 200, 0), "smile": (255, 200, 0), "car": (0, 180, 255),
               "satellite": (180, 180, 255)}


def blank() -> Image.Image:
    return Image.new("RGB", (W, H))


def icon(name: str, color=None) -> Image.Image:
    img = blank()
    c = tuple(color) if color else ICON_COLORS.get(name, (255, 255, 255))
    for y, row in enumerate(ICONS[name]):
        for x, ch in enumerate(row[:W]):
            if ch == "#":
                img.putpixel((x, y), c)
    return img


def hex_color(s, default=(255, 255, 255)) -> tuple[int, int, int]:
    if isinstance(s, (list, tuple)) and len(s) == 3:
        return tuple(max(0, min(255, int(v))) for v in s)
    try:
        s = (s or "").lstrip("#")
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)) if len(s) == 6 else default
    except (ValueError, TypeError):
        return default


def tiny(img: Image.Image, text: str, x: int, y: int, color) -> int:
    """Draw 3x5 text; returns the x after the last glyph."""
    for ch in text:
        glyph = TINY.get(ch.upper(), TINY["?"])
        for gy, bits in enumerate(glyph):
            for gx in range(3):
                if bits >> (2 - gx) & 1 and 0 <= x + gx < W and 0 <= y + gy < H:
                    img.putpixel((x + gx, y + gy), color)
        x += 4
    return x


def tiny_width(text: str) -> int:
    return max(0, len(text) * 4 - 1)


def small_text(lines: list[tuple[str, tuple]]) -> Image.Image:
    """Up to two short centred lines in the 3x5 font."""
    img = blank()
    for row, (s, color) in enumerate(lines[:2]):
        tiny(img, s, max(0, (W - tiny_width(s)) // 2), 2 + row * 7, color)
    return img


def big_digits(img: Image.Image, text: str, x: int, y: int, color) -> None:
    for ch in text:
        for gy, bits in enumerate(BIG.get(ch, BIG[" "])):
            for gx in range(5):
                if bits >> (4 - gx) & 1 and 0 <= x + gx < W and 0 <= y + gy < H:
                    img.putpixel((x + gx, y + gy), color)
        x += 6


def text_strip(text: str, color, y: int = 5) -> Image.Image:
    """The text in the 3x5 font with LETTER_GAP between letters, padded so it scrolls in from the right edge and out
    of the left. Rows y..y+4 (centred on the 16-row display by default)."""
    cols: list[list[int]] = []                           # one 5-bit column (top bit first) per x
    for ch in " ".join(str(text).upper().split()):
        if ch == " ":
            cols += [[0] * 5] * (WORD_GAP - LETTER_GAP)
            continue
        if ch in NARROW:
            glyph, width = NARROW[ch], 1
        else:
            glyph, width = TINY.get(ch, TINY["?"]), 3
        for gx in range(width):
            cols.append([(row >> (width - 1 - gx)) & 1 for row in glyph])
        cols += [[0] * 5] * LETTER_GAP
    strip = Image.new("RGB", (len(cols) + 2 * W, H))
    c = tuple(color)
    for x, col in enumerate(cols):
        for gy, on in enumerate(col):
            if on:
                strip.putpixel((W + x, y + gy), c)
    return strip


def scroll(text: str, color, step: int = 1) -> list[Image.Image]:
    """Frames that move the text one pixel at a time (play them at TEXT_FPS)."""
    strip = text_strip(text, color)
    return [strip.crop((x, 0, x + W, H)) for x in range(0, strip.width - W + 1, step)]


TEXT_FPS = 7.0          # 1 px per frame: the display redraws only the pixels that change, few with the small font


def speed_sign(limit: int | None, speed: float | None, *, estimated: bool = False, over_margin: float = 5,
               blink: bool = False, no_fix: bool = False, sats: int | None = None) -> Image.Image:
    """A US-style limit sign: white frame, the limit in large digits, your speed underneath.
    Amber frame and digits = the limit is estimated from the road type, not mapped. Red, blinking frame = over the limit."""
    img = blank()
    d = ImageDraw.Draw(img)
    over = limit is not None and speed is not None and speed > limit + over_margin
    near = limit is not None and speed is not None and speed > limit
    frame = (255, 0, 0) if over else ((200, 120, 0) if estimated else (200, 200, 200))
    if not (over and blink):
        d.rectangle((0, 0, W - 1, H - 1), outline=frame)
    if no_fix:
        # waiting for a lock: "GPS" over one dot per satellite heard (up to 12). Never digits here: in the 3x5 font
        # "S12" read as a speed of 512 on the road.
        tiny(img, "GPS", 3, 3, (120, 120, 160))
        n = max(0, min(int(sats or 0), 12))
        for k in range(n):
            img.putpixel((3 + (k % 6) * 2, 10 + (k // 6) * 2), (255, 170, 0))
        if n == 0:
            d.line((4, 11, 11, 11), fill=(70, 70, 90))       # a flat dim line: nothing heard yet
        return img
    if limit is None and speed is not None:
        # no limit known here (no road nearby, map still loading): your speed is the big number, "MPH" under it
        s = str(int(round(speed)))
        if len(s) <= 2:
            big_digits(img, s.rjust(2), 2, 2, (0, 220, 90))
        else:
            tiny(img, s, (W - tiny_width(s)) // 2, 4, (0, 220, 90))
        tiny(img, "MPH", 2, 10, (110, 110, 110))
        return img
    num = "--" if limit is None else str(int(limit))
    color = (255, 170, 0) if estimated else (255, 255, 255)
    if limit is None:
        color = (110, 110, 110)
    if len(num) <= 2:
        big_digits(img, num.rjust(2), 2, 2, color)
    else:
        tiny(img, num, (W - tiny_width(num)) // 2, 4, color)
    if speed is not None:
        s = str(int(round(speed)))
        tiny(img, s, (W - tiny_width(s)) // 2, 10, (255, 40, 40) if over else ((255, 190, 0) if near else (0, 220, 90)))
    return img


def gps_status(heard: int | None, used: int | None, locked: bool) -> Image.Image:
    """Parked readout: GPS on top, then heard/locked satellites, e.g. 12/9 (heard amber, locked green, red 0 with no
    lock). The slash keeps it from reading as a speed; the speed sign only appears while driving."""
    img = blank()
    tiny(img, "GPS", 3, 2, (120, 120, 160))
    h = "--" if heard is None or heard < 0 else str(min(int(heard), 99))
    u = str(min(int(used or 0), 99)) if locked else "0"
    width = tiny_width(h) + 4 + tiny_width(u)
    x = max(0, (W - width) // 2)
    x = tiny(img, h, x, 9, (255, 170, 0))
    x = tiny(img, "/", x, 9, (110, 110, 110))
    tiny(img, u, x, 9, (0, 220, 90) if locked else (255, 40, 40))
    return img


def scale(img: Image.Image, brightness: float) -> Image.Image:
    return img.point(lambda v: int(v * brightness))


def pixels_of(img: Image.Image) -> list[tuple[int, int, int]]:
    img = img.convert("RGB").resize((W, H)) if img.size != (W, H) else img.convert("RGB")
    raw = img.tobytes()                       # R,G,B per pixel, row by row from the top left: the display's order
    return [tuple(raw[i:i + 3]) for i in range(0, len(raw), 3)]


def pixel_command(i: int, r: int, g: int, b: int) -> bytes:
    """Graffiti-mode pixel: BC 01 01 00 <index> R G B <index+1, or FF for index 0> 55."""
    end = 0xFF if i == 0 else (i + 1) % 256
    return bytes([0xBC, 0x01, 0x01, 0x00, i, r, g, b, end, 0x55])
