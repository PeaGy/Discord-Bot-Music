"""Draw the joke ID card behind ``/hoso``. Pure Pillow work: call it in a thread."""

from __future__ import annotations

import io
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


WIDTH, HEIGHT = 1200, 760
MAX_ROWS = 5
VIETNAM = timezone(timedelta(hours=7))

INK = (38, 43, 64)
MUTED = (118, 122, 140)
PAPER = (250, 246, 233)
BAND = (43, 58, 103)
GOLD = (240, 196, 92)
RED = (200, 45, 52)
ORANGE = (214, 122, 30)
GREEN = (43, 138, 87)

# Font có đủ dấu tiếng Việt sẵn trên Ubuntu và Windows.
_FONT_FILES = {
    False: (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/segoeui.ttf",
    ),
    True: (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
    ),
}
_ACTIONS = {
    "warn": ("ĂN GẬY", ORANGE),
    "mute": ("CẤM NÓI", BAND),
    "jail": ("ĐI TÙ", RED),
}


@dataclass(frozen=True, slots=True)
class CardRow:
    case_no: int
    action: str
    reason: str
    created_at: int
    length: str = ""
    revoked: bool = False


@dataclass(frozen=True, slots=True)
class CardData:
    name: str
    username: str
    title: str
    joined_at: datetime | None
    active_warnings: int
    warning_limit: int
    warnings: int
    jails: int
    jail_time: str
    mutes: int
    in_jail: bool
    avatar: bytes | None = None
    rows: list[CardRow] = field(default_factory=list)


@lru_cache(maxsize=32)
def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    for path in _FONT_FILES[bold]:
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    raise RuntimeError("Không tìm thấy font có dấu tiếng Việt để vẽ thẻ")


@lru_cache(maxsize=4096)
def _drawable(char: str) -> bool:
    if char == " ":
        return True
    if ord(char) >= 0x1F000 or unicodedata.category(char)[0] in "CMZ":
        return False
    font = _font(40)
    glyph, missing = font.getmask(char), font.getmask("\U0010ffff")
    return glyph.getbbox() is not None and not (
        glyph.size == missing.size and bytes(glyph) == bytes(missing)
    )


def clean_text(text: str) -> str:
    """Bỏ emoji và chữ font không có, để thẻ không đầy ô vuông."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    return " ".join("".join(char if _drawable(char) else " " for char in text).split())


def _fit(draw: ImageDraw.ImageDraw, text: str, font, width: int) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _date(value: datetime | int | None) -> str:
    if value is None:
        return "không rõ"
    if not isinstance(value, datetime):
        value = datetime.fromtimestamp(value, timezone.utc)
    return value.astimezone(VIETNAM).strftime("%d/%m/%Y")


def _photo(data: CardData, size: int) -> Image.Image:
    photo = None
    if data.avatar:
        try:
            with Image.open(io.BytesIO(data.avatar)) as source:
                photo = ImageOps.fit(source.convert("RGBA"), (size, size))
        except (OSError, ValueError):
            photo = None
    base = Image.new("RGBA", (size, size), (201, 208, 226, 255))
    if photo is None:
        letter = (clean_text(data.name) or clean_text(data.username) or "?")[0].upper()
        ImageDraw.Draw(base).text(
            (size / 2, size / 2), letter, font=_font(size // 2, True), fill=BAND, anchor="mm"
        )
    else:
        base.alpha_composite(photo)
    if data.in_jail:
        bars = Image.new("RGBA", base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(bars)
        for x in range(size // 10, size, size // 5):
            draw.rectangle((x - 6, 0, x + 6, size), fill=(48, 51, 60, 235))
            draw.rectangle((x - 3, 0, x - 1, size), fill=(150, 154, 166, 235))
        for y in (size // 6, size - size // 6):
            draw.rectangle((0, y - 6, size, y + 6), fill=(48, 51, 60, 235))
        base.alpha_composite(bars)
    return base


def _stamp(text: str, color: tuple[int, int, int]) -> Image.Image:
    font = _font(33, True)
    width = int(font.getlength(text)) + 48
    stamp = Image.new("RGBA", (width, 80), (*color, 0))
    draw = ImageDraw.Draw(stamp)
    ink = (*color, 205)
    draw.rounded_rectangle((3, 3, width - 4, 76), 14, outline=ink, width=6)
    draw.rounded_rectangle((13, 13, width - 14, 66), 8, outline=ink, width=2)
    draw.text((width / 2, 39), text, font=font, fill=ink, anchor="mm")
    return stamp.rotate(11, expand=True, resample=Image.Resampling.BICUBIC)


def _background() -> Image.Image:
    card = Image.new("RGBA", (WIDTH, HEIGHT), (*PAPER, 255))
    lines = Image.new("RGBA", card.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(lines)
    for radius in range(60, 900, 22):
        draw.ellipse(
            (WIDTH - 180 - radius, 420 - radius, WIDTH - 180 + radius, 420 + radius),
            outline=(*GOLD, 46), width=2,
        )
    card.alpha_composite(lines)
    return card


def render_card(data: CardData) -> bytes:
    card = _background()
    draw = ImageDraw.Draw(card)

    # Đầu thẻ
    draw.rectangle((0, 0, WIDTH, 112), fill=BAND)
    draw.rectangle((0, 112, WIDTH, 119), fill=GOLD)
    draw.text((48, 56), "THẺ LÝ LỊCH", font=_font(46, True), fill=(255, 255, 255), anchor="lm")

    # Ảnh thẻ và danh hiệu
    size = 236
    draw.rectangle((44, 148, 52 + size, 156 + size), fill=(255, 255, 255), outline=INK, width=3)
    card.paste(_photo(data, size), (48, 152))
    title = clean_text(data.title)
    title_font = next(
        (font for font in (_font(points, True) for points in (22, 20, 18, 16))
         if draw.textlength(title, font=font) <= size),
        _font(15, True),
    )
    draw.rounded_rectangle((44, 404, 52 + size, 448), 10, fill=RED if data.in_jail else BAND)
    draw.text((48 + size / 2, 426), title, font=title_font, fill=(255, 255, 255), anchor="mm")

    # Thông tin
    left, label = 332, _font(18)
    name = clean_text(data.name) or clean_text(data.username) or "Vô danh"
    draw.text((left, 146), "HỌ VÀ TÊN", font=label, fill=MUTED)
    name_font = _font(44, True)
    draw.text((left, 168), _fit(draw, name, name_font, WIDTH - left - 48), font=name_font, fill=INK)

    value = _font(27, True)
    for x, caption, text in (
        (left, "BIỆT DANH", _fit(draw, "@" + (clean_text(data.username) or "ẩn danh"), value, 330)),
        (650, "NHẬP TRẠI TỪ", _date(data.joined_at)),
    ):
        draw.text((x, 246), caption, font=label, fill=MUTED)
        draw.text((x, 270), text, font=value, fill=INK)

    draw.text((left, 330), "GẬY HIỆN TẠI", font=label, fill=MUTED)
    for index in range(data.warning_limit):
        x = left + index * 46
        active = index < data.active_warnings
        draw.rounded_rectangle(
            (x, 358, x + 34, 384), 6,
            fill=ORANGE if active else None, outline=ORANGE if active else (196, 190, 170), width=3,
        )
    draw.text(
        (left + data.warning_limit * 46 + 6, 371), f"{data.active_warnings}/{data.warning_limit}",
        font=value, fill=INK, anchor="lm",
    )
    for x, caption, text in (
        (650, "SỐ LẦN ĐI TÙ", str(data.jails)),
        (left, "TỔNG SỐ GẬY", str(data.warnings)),
        (510, "BỊ CẤM NÓI", f"{data.mutes} lần"),
        (650, "TỔNG ÁN", data.jail_time if data.jails else "chưa có"),
    ):
        y = 330 if caption == "SỐ LẦN ĐI TÙ" else 400
        draw.text((x, y), caption, font=label, fill=MUTED)
        draw.text((x, y + 24), text, font=value, fill=INK)

    # Tiền án tiền sự
    draw.rectangle((44, 474, WIDTH - 44, 512), fill=INK)
    draw.text((62, 493), "TIỀN ÁN TIỀN SỰ", font=_font(21, True), fill=(255, 255, 255), anchor="lm")
    row_font, tag_font, date_font = _font(22), _font(17, True), _font(19)
    if not data.rows:
        draw.text(
            (WIDTH / 2, 612), "Sạch sẽ tới mức đáng ngờ.",
            font=_font(28), fill=MUTED, anchor="mm",
        )
    for index, row in enumerate(data.rows[:MAX_ROWS]):
        middle = 535 + index * 42
        if index % 2 == 0:
            draw.rectangle((44, middle - 21, WIDTH - 44, middle + 21), fill=(241, 234, 212))
        tag, color = _ACTIONS.get(row.action, (row.action.upper(), INK))
        if row.revoked:
            tag, color = "ĐÃ GỠ", (160, 160, 165)
        draw.text((62, middle), f"#{row.case_no}", font=date_font, fill=MUTED, anchor="lm")
        draw.rounded_rectangle((136, middle - 15, 246, middle + 15), 7, fill=color)
        draw.text((191, middle), tag, font=tag_font, fill=(255, 255, 255), anchor="mm")
        reason = clean_text(row.reason) or "không đọc được lời khai"
        if row.length:
            reason = f"{row.length}: {reason}"
        reason = _fit(draw, reason, row_font, 730)
        draw.text((264, middle), reason, font=row_font, fill=MUTED if row.revoked else INK, anchor="lm")
        if row.revoked:
            draw.line((264, middle, 264 + draw.textlength(reason, font=row_font), middle), fill=MUTED, width=2)
        draw.text((WIDTH - 62, middle), _date(row.created_at), font=date_font, fill=MUTED, anchor="rm")

    if data.in_jail:
        stamp = _stamp("ĐANG BÓC LỊCH", RED)
    elif data.rows and any(not row.revoked for row in data.rows):
        stamp = _stamp("CÓ TIỀN ÁN", ORANGE)
    else:
        stamp = _stamp("TRONG SẠCH", GREEN)
    card.alpha_composite(stamp, (WIDTH - stamp.width - 26, 232))

    output = io.BytesIO()
    card.convert("RGB").save(output, "PNG", optimize=True)
    return output.getvalue()
