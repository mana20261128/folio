"""Designed covers for PDFs whose first page is only text.

A page with pictures, color, or vector art keeps a render of that page.
Plain text, including a scan that is just black type on white, gets a cover
drawn here. The drawing is seeded from the file, so the same PDF always
gets the same image. Nothing is fetched over the network.
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageDraw, ImageFont, features

log = logging.getLogger("folio.covers")

_FONT_DIR = Path(__file__).resolve().parent / "fonts"
_THAI = re.compile(r"[\u0E00-\u0E7F]")
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'-]{3,}")
_ENGLISH_STOP = {
    "about", "above", "after", "again", "also", "and", "are", "because", "been",
    "before", "being", "beside", "between", "both", "but", "can", "could", "does",
    "during", "each", "else", "fill", "fills", "filled", "for", "from", "had",
    "has", "have", "her", "here", "him", "his", "into", "its", "just", "more",
    "most", "not", "only", "onto", "other", "our", "out", "over", "per", "said",
    "she", "should", "some", "stand", "stands", "such", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those", "through",
    "under", "until", "very", "was", "were", "what", "when", "where", "which",
    "while", "who", "will", "with", "would", "your",
}
_THAI_STOP = {
    "การ", "ความ", "ที่", "และ", "ของ", "ใน", "เป็น", "ได้", "กับ", "หรือ", "ว่า",
    "ให้", "จาก", "โดย", "ซึ่ง", "นี้", "นั้น", "เพื่อ", "ไม่", "อยู่", "แล้ว",
    "อย่าง", "ก็", "จะ", "ไว้", "ไว้ว่า", "ช่วง", "เวลา", "ลด", "ขยาย",
}

# Longest phrases first. Thai matches as a substring; English matches a whole word.
_TOPICS: list[tuple[str, tuple[str, ...]]] = [
    ("medicine", ("โรงพยาบาล", "สุขภาพ", "แพทย์", "ผู้ป่วย", "hospital", "medical", "medicine", "patient", "clinic", "health")),
    ("finance", ("งบประมาณ", "การเงิน", "ธนาคาร", "ภาษี", "รายได้", "budget", "invoice", "revenue", "finance", "financial", "bank", "tax")),
    ("law", ("กฎหมาย", "สัญญา", "ศาล", "statute", "contract", "court", "legal", "lawyer", "law")),
    ("education", ("มหาวิทยาลัย", "การศึกษา", "นักเรียน", "university", "education", "student", "school", "course")),
    ("science", ("วิทยาศาสตร์", "งานวิจัย", "ฟิสิกส์", "เคมี", "research", "science", "physics", "chemistry")),
    ("tech", ("ซอฟต์แวร์", "คอมพิวเตอร์", "อัลกอริทึม", "software", "computer", "algorithm", "database", "data")),
    ("food", ("ร้านอาหาร", "สูตรอาหาร", "อาหาร", "recipe", "restaurant", "cooking", "kitchen", "food")),
    ("travel", ("กรุงเทพมหานคร", "รถไฟฟ้า", "ท่องเที่ยว", "สนามบิน", "lighthouse", "harbor", "harbour", "airport", "travel", "flight", "hotel")),
    ("nature", ("สิ่งแวดล้อม", "มะเขือเทศ", "tomatoes", "tomato", "garden", "forest", "climate", "basil", "plant")),
    ("government", ("กระทรวง", "รัฐบาล", "นโยบาย", "ministry", "government", "policy", "municipal")),
]

_WRAP_EXTRA = (
    "ใน", "ช่วง", "เวลา", "เพื่อ", "ลด", "ขยาย", "แล้ว", "และ", "ที่", "ของ", "เป็น",
    "ได้", "กับ", "หรือ", "ว่า", "ให้", "จาก", "โดย", "ซึ่ง", "นี้", "นั้น", "ไม่",
)
_THAI_WORDS = tuple(sorted({
    phrase
    for _, phrases in _TOPICS
    for phrase in phrases
    if _THAI.search(phrase)
} | {
    "กรุงเทพมหานคร", "รถไฟฟ้า", "เส้นทาง", "ความแออัด", "เร่งด่วน", "ประภาคาร",
    "ท่าเรือ", "สวน", "มะเขือเทศ", "โหระพา", "โรงพยาบาล", "กฎหมาย", "การศึกษา",
    "มหาวิทยาลัย", "วิทยาศาสตร์", "การเงิน", "งบประมาณ", "ธนาคาร", "อาหาร",
    "ท่องเที่ยว", "รัฐบาล", "นโยบาย", "คอมพิวเตอร์", "ซอฟต์แวร์", "สุขภาพ",
}, key=len, reverse=True))
_WRAP_WORDS = tuple(sorted(set(_THAI_WORDS) | set(_WRAP_EXTRA) | set(_THAI_STOP), key=len, reverse=True))

_LABELS = {
    "medicine": ("Health", "สุขภาพ"),
    "finance": ("Finance", "การเงิน"),
    "law": ("Law", "กฎหมาย"),
    "education": ("Study", "การศึกษา"),
    "science": ("Science", "วิทยาศาสตร์"),
    "tech": ("Technology", "เทคโนโลยี"),
    "food": ("Food", "อาหาร"),
    "travel": ("Places", "สถานที่"),
    "nature": ("Nature", "ธรรมชาติ"),
    "government": ("Public", "ราชการ"),
    "abstract": ("Notes", "บันทึก"),
}


def _rgb(value: str) -> tuple[int, int, int]:
    value = value.removeprefix("#")
    return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16))


@dataclass(frozen=True)
class Palette:
    top: tuple[int, int, int]
    bottom: tuple[int, int, int]
    blob: tuple[int, int, int]
    accent: tuple[int, int, int]
    ink: tuple[int, int, int]
    chip_ink: tuple[int, int, int]
    label: str
    label_th: str


def _palette(key: str, label: str, label_th: str, colors: tuple[str, str, str, str, str, str]) -> Palette:
    top, bottom, blob, accent, ink, chip_ink = (_rgb(item) for item in colors)
    return Palette(top, bottom, blob, accent, ink, chip_ink, label, label_th)


_PALETTES = {
    "medicine": _palette("medicine", *_LABELS["medicine"], ("#F8E6E4", "#FBF6F4", "#F0C9C4", "#A85B58", "#2C2422", "#7A4542")),
    "finance": _palette("finance", *_LABELS["finance"], ("#F6EAD8", "#FBF6EE", "#E7CBA4", "#A56B32", "#2C241C", "#7A5430")),
    "law": _palette("law", *_LABELS["law"], ("#E7E5F3", "#F7F6FB", "#D2CCE8", "#534C78", "#241F33", "#4A4568")),
    "education": _palette("education", *_LABELS["education"], ("#E3EEF8", "#F5F8FB", "#C5D9EE", "#3D6490", "#1C2833", "#3A5674")),
    "science": _palette("science", *_LABELS["science"], ("#E3F2F0", "#F4FAF9", "#C5E2DC", "#2F6F68", "#1A2C2A", "#2C5C56")),
    "tech": _palette("tech", *_LABELS["tech"], ("#E8E9F4", "#F6F6FA", "#D0D2EA", "#4E5688", "#222433", "#454B74")),
    "food": _palette("food", *_LABELS["food"], ("#F8E6D8", "#FBF6F2", "#F0C7A8", "#B8613A", "#2E221C", "#8A4A30")),
    "travel": _palette("travel", *_LABELS["travel"], ("#F6E4D8", "#F8F3EE", "#E8C3AE", "#C4785A", "#2C2420", "#6E5348")),
    "nature": _palette("nature", *_LABELS["nature"], ("#E4F0E3", "#F6F7F2", "#C9DEB8", "#3F6B4E", "#1C2A22", "#3E5A46")),
    "government": _palette("government", *_LABELS["government"], ("#E6E4F1", "#F6F5F8", "#D4CDE6", "#4C4670", "#241F33", "#4A4568")),
    "abstract": _palette("abstract", *_LABELS["abstract"], ("#F3E4E1", "#F8F6F4", "#E7CFC8", "#B57B72", "#2C2422", "#7A554E")),
}
_ABSTRACT = (
    _PALETTES["abstract"],
    _palette("abstract", *_LABELS["abstract"], ("#E7EEF6", "#F7F6F4", "#D3DEEE", "#5E7594", "#22262C", "#4C5C72")),
    _palette("abstract", *_LABELS["abstract"], ("#F6E8F0", "#F8F6F4", "#E8D0DE", "#A15E84", "#2C2228", "#7A4A64")),
    _palette("abstract", *_LABELS["abstract"], ("#E8F0E8", "#F6F7F3", "#D0E2CC", "#4E7A58", "#1E2A22", "#3E5C46")),
    _palette("abstract", *_LABELS["abstract"], ("#F6EFE4", "#F8F6F2", "#EAD8BC", "#A07A42", "#2C261C", "#6E5834")),
    _palette("abstract", *_LABELS["abstract"], ("#E8EEF2", "#F4F6F7", "#D0DEE6", "#4E6E80", "#1C262C", "#3E5664")),
)

_PATH = 2
_SHADING = 4
_FORM = 5
_fonts: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def _layout():
    if features.check("raqm"):
        return ImageFont.Layout.RAQM
    return ImageFont.Layout.BASIC


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    key = (name, size)
    cached = _fonts.get(key)
    if cached is not None:
        return cached
    loaded = ImageFont.truetype(str(_FONT_DIR / name), size, layout_engine=_layout())
    _fonts[key] = loaded
    return loaded


def _close(obj: object) -> None:
    close = getattr(obj, "close", None)
    if callable(close):
        close()


def _pixel_stats(image: Image.Image) -> tuple[float, float]:
    sample = image.convert("RGB")
    sample.thumbnail((180, 240), Image.Resampling.BOX)
    raw = sample.tobytes()
    total = max(1, len(raw) // 3)
    ink = 0
    saturated = 0
    for index in range(0, len(raw), 3):
        red, green, blue = raw[index], raw[index + 1], raw[index + 2]
        if red > 248 and green > 248 and blue > 248:
            continue
        ink += 1
        if max(red, green, blue) - min(red, green, blue) > 26:
            saturated += 1
    return ink / total, saturated / total


def _object_kinds(page) -> set[int]:
    kinds: set[int] = set()
    try:
        objects = page.get_objects(max_depth=6)
    except TypeError:
        objects = page.get_objects()
    for obj in objects:
        try:
            kinds.add(int(obj.type))
        finally:
            _close(obj)
    return kinds


def is_text_only_first_page(pdf_path: Path) -> bool:
    """True only when page 1 is confidently plain text. Unsure means False."""
    document = None
    page = None
    bitmap = None
    try:
        document = pdfium.PdfDocument(str(pdf_path))
        if len(document) < 1:
            return False
        page = document[0]
        kinds = _object_kinds(page)
        if kinds & {_PATH, _SHADING, _FORM}:
            return False
        bitmap = page.render(scale=0.7)
        image = bitmap.to_pil()
    except Exception:
        log.warning("could not judge the first page of %s", pdf_path, exc_info=True)
        return False
    finally:
        if bitmap is not None:
            _close(bitmap)
        if page is not None:
            _close(page)
        if document is not None:
            _close(document)
    ink, saturated = _pixel_stats(image)
    if saturated >= 0.012 or ink >= 0.42:
        return False
    return True


def _digest(text: str) -> bytes:
    return hashlib.sha256(text.encode("utf-8")).digest()


def _phrase_in(phrase: str, haystack: str) -> bool:
    if _THAI.search(phrase):
        return phrase in haystack
    return re.search(rf"(?<![A-Za-z]){re.escape(phrase)}(?![A-Za-z])", haystack, re.IGNORECASE) is not None


def _topic_for(haystack: str) -> str:
    best = "abstract"
    best_score = (0, 0)
    for name, phrases in _TOPICS:
        hits = [phrase for phrase in phrases if _phrase_in(phrase, haystack)]
        if not hits:
            continue
        score = (len(hits), sum(len(phrase) for phrase in hits))
        if score > best_score:
            best = name
            best_score = score
    return best


def _segment_thai(text: str) -> list[str]:
    tokens: list[str] = []
    index = 0
    while index < len(text):
        if not _THAI.match(text[index]):
            index += 1
            continue
        match = ""
        for word in _THAI_WORDS:
            if text.startswith(word, index):
                match = word
                break
        if match:
            if match not in _THAI_STOP and len(match) >= 3:
                tokens.append(match)
            index += len(match)
        else:
            index += 1
    return tokens


def _keywords(text: str, title: str) -> list[str]:
    counts: dict[str, int] = {}
    order: list[str] = []

    def add(token: str) -> None:
        key = token.casefold()
        if key == title.casefold() or len(token) > 24:
            return
        if key not in counts:
            counts[key] = 0
            order.append(token)
        counts[key] += 1

    for token in _LATIN_WORD.findall(text):
        if token.casefold() not in _ENGLISH_STOP:
            add(token)
    for token in _segment_thai(text):
        add(token)
    ranked = sorted(range(len(order)), key=lambda index: (-counts[order[index].casefold()], index))
    return [order[index] for index in ranked][:4]


def _title_from(filename: str, texts: list[str]) -> str:
    first = ""
    for text in texts:
        for line in (text or "").splitlines():
            line = line.strip()
            if line:
                first = line
                break
        if first:
            break
    if not first:
        stem = Path(filename).stem.replace("_", " ").replace("-", " ").strip()
        return stem or "Untitled"
    if len(first) > 72:
        for separator in (",", ":", ";", "—", "–"):
            head, _, _rest = first.partition(separator)
            head = head.strip()
            if 12 <= len(head) <= 72:
                return head
        limit = 42 if _THAI.search(first) else 68
        cut = first[:limit].rstrip()
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        return cut
    return first


@dataclass(frozen=True)
class CoverBrief:
    title: str
    keywords: list[str]
    topic: str
    seed: str


def cover_brief(filename: str, texts: list[str]) -> CoverBrief:
    body = "\n".join(texts)
    title = _title_from(filename, texts)
    haystack = f"{filename}\n{body}".casefold()
    topic = _topic_for(haystack)
    keywords = _keywords(body or title, title)
    seed = f"{filename}\n{body}"
    return CoverBrief(title=title, keywords=keywords, topic=topic, seed=seed)


def _palette_for(brief: CoverBrief) -> Palette:
    if brief.topic != "abstract":
        return _PALETTES[brief.topic]
    return _ABSTRACT[_digest(brief.seed)[0] % len(_ABSTRACT)]


def _runs(text: str) -> list[tuple[str, bool]]:
    runs: list[tuple[str, bool]] = []
    current = ""
    thai = False
    for char in text:
        this = bool(_THAI.match(char))
        if current and this != thai:
            runs.append((current, thai))
            current = ""
        thai = this
        current += char
    if current:
        runs.append((current, thai))
    return runs


def _text_width(draw: ImageDraw.ImageDraw, text: str, size: int, bold: bool) -> float:
    width = 0.0
    for run, thai in _runs(text):
        font = _font("NotoSansThai-Bold.ttf" if thai and bold else "NotoSansThai-Regular.ttf" if thai else "Inter-SemiBold.ttf" if bold else "Inter-Medium.ttf", size)
        width += draw.textlength(run, font=font)
    return width


def _draw_text(draw: ImageDraw.ImageDraw, xy: tuple[float, float], text: str, size: int, fill, bold: bool) -> None:
    x, y = xy
    for run, thai in _runs(text):
        name = "NotoSansThai-Bold.ttf" if thai and bold else "NotoSansThai-Regular.ttf" if thai else "Inter-SemiBold.ttf" if bold else "Inter-Medium.ttf"
        font = _font(name, size)
        draw.text((x, y), run, font=font, fill=fill)
        x += draw.textlength(run, font=font)


def _monogram(title: str) -> str:
    for token in _LATIN_WORD.findall(title):
        if token.casefold() not in _ENGLISH_STOP:
            return token[0].upper()
    for char in title:
        if _THAI.match(char) or char.isalpha():
            return char
    return ""


def _pieces(text: str) -> list[str]:
    pieces: list[str] = []
    for run, thai in _runs(text):
        if not thai:
            pieces.extend(re.findall(r"\s+|\S+", run))
            continue
        index = 0
        wrap_words = _WRAP_WORDS
        while index < len(run):
            match = next((word for word in wrap_words if run.startswith(word, index)), "")
            if match:
                pieces.append(match)
                index += len(match)
            else:
                pieces.append(run[index])
                index += 1
    return pieces


def _wrap(draw: ImageDraw.ImageDraw, text: str, size: int, max_width: int, max_lines: int) -> list[str]:
    pieces: list[str] = []
    for piece in _pieces(text):
        if piece.strip() and _text_width(draw, piece, size, True) > max_width:
            pieces.extend(piece)
        else:
            pieces.append(piece)
    lines: list[str] = []
    current = ""
    for piece in pieces:
        trial = current + piece
        if current and _text_width(draw, trial, size, True) > max_width:
            lines.append(current.rstrip())
            current = piece.lstrip()
        else:
            current = trial
        if len(lines) == max_lines:
            break
    if current and len(lines) < max_lines:
        lines.append(current.rstrip())
    if not lines:
        return []
    flat = re.sub(r"\s+", "", text)
    used_flat = re.sub(r"\s+", "", "".join(lines))
    if used_flat != re.sub(r"\s+", "", flat) and lines:
        last = lines[-1].rstrip(" .…")
        ellipsis = "…"
        while last and _text_width(draw, last + ellipsis, size, True) > max_width:
            last = last[:-1].rstrip()
        lines[-1] = (last + ellipsis) if last else ellipsis
    return lines[:max_lines]


def _gradient(size: tuple[int, int], top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    height = size[1]
    column = Image.new("RGB", (1, height))
    colors = []
    for y in range(height):
        mix = y / max(1, height - 1)
        colors.append(tuple(int(top[channel] + (bottom[channel] - top[channel]) * mix) for channel in range(3)))
    column.putdata(colors)
    return column.resize(size, Image.Resampling.BILINEAR)


def _motif(draw: ImageDraw.ImageDraw, topic: str, box: tuple[int, int, int], color) -> None:
    x, y, size = box
    stroke = max(4, size // 14)
    if topic == "finance":
        draw.ellipse((x, y, x + size, y + size), outline=color, width=stroke)
        draw.line((x + size * 0.5, y + size * 0.22, x + size * 0.5, y + size * 0.78), fill=color, width=stroke)
    elif topic == "law":
        draw.line((x + size * 0.5, y, x + size * 0.5, y + size), fill=color, width=stroke)
        draw.line((x, y + size * 0.28, x + size, y + size * 0.28), fill=color, width=stroke)
        draw.ellipse((x, y + size * 0.42, x + size * 0.38, y + size * 0.78), outline=color, width=stroke)
        draw.ellipse((x + size * 0.62, y + size * 0.42, x + size, y + size * 0.78), outline=color, width=stroke)
    elif topic == "education":
        draw.polygon([(x, y + size * 0.62), (x + size * 0.5, y + size * 0.28), (x + size, y + size * 0.62)], outline=color)
        draw.arc((x, y + size * 0.48, x + size * 0.5, y + size), 200, 20, fill=color, width=stroke)
        draw.arc((x + size * 0.5, y + size * 0.48, x + size, y + size), 160, 340, fill=color, width=stroke)
    elif topic == "science":
        draw.ellipse((x + size * 0.18, y + size * 0.18, x + size * 0.82, y + size * 0.82), outline=color, width=stroke)
        draw.ellipse((x, y + size * 0.34, x + size, y + size * 0.66), outline=color, width=stroke)
    elif topic == "medicine":
        draw.rounded_rectangle((x, y, x + size, y + size), radius=size * 0.28, outline=color, width=stroke)
        draw.line((x + size * 0.5, y + size * 0.22, x + size * 0.5, y + size * 0.78), fill=color, width=stroke)
        draw.line((x + size * 0.22, y + size * 0.5, x + size * 0.78, y + size * 0.5), fill=color, width=stroke)
    elif topic == "tech":
        draw.rounded_rectangle((x, y + size * 0.12, x + size, y + size * 0.88), radius=size * 0.16, outline=color, width=stroke)
        draw.line((x + size * 0.22, y + size * 0.62, x + size * 0.42, y + size * 0.42), fill=color, width=stroke)
        draw.line((x + size * 0.42, y + size * 0.42, x + size * 0.62, y + size * 0.62), fill=color, width=stroke)
    elif topic == "food":
        draw.ellipse((x, y + size * 0.28, x + size, y + size), outline=color, width=stroke)
        draw.arc((x + size * 0.22, y, x + size * 0.78, y + size * 0.55), 200, 340, fill=color, width=stroke)
    elif topic == "travel":
        draw.ellipse((x + size * 0.18, y, x + size * 0.82, y + size * 0.64), outline=color, width=stroke)
        draw.polygon(
            [(x + size * 0.18, y + size * 0.42), (x + size * 0.82, y + size * 0.42), (x + size * 0.5, y + size)],
            outline=color,
            width=stroke,
        )
        draw.ellipse((x + size * 0.38, y + size * 0.2, x + size * 0.62, y + size * 0.44), outline=color, width=stroke)
    elif topic == "nature":
        draw.ellipse((x + size * 0.28, y, x + size * 0.95, y + size * 0.62), outline=color, width=stroke)
        draw.ellipse((x, y + size * 0.32, x + size * 0.7, y + size), outline=color, width=stroke)
    elif topic == "government":
        draw.polygon([(x, y + size * 0.28), (x + size * 0.5, y), (x + size, y + size * 0.28)], outline=color)
        draw.line((x + size * 0.18, y + size * 0.28, x + size * 0.18, y + size), fill=color, width=stroke)
        draw.line((x + size * 0.5, y + size * 0.28, x + size * 0.5, y + size), fill=color, width=stroke)
        draw.line((x + size * 0.82, y + size * 0.28, x + size * 0.82, y + size), fill=color, width=stroke)
    else:
        draw.ellipse((x, y, x + size, y + size), outline=color, width=stroke)
        draw.ellipse((x + size * 0.28, y + size * 0.28, x + size * 0.72, y + size * 0.72), outline=color, width=stroke)


def render_cover_image(brief: CoverBrief) -> Image.Image:
    """A 420×560 cover, the same 3:4 frame as a library card."""
    scale = 2
    width, height = 420 * scale, 560 * scale
    palette = _palette_for(brief)
    image = _gradient((width, height), palette.top, palette.bottom).convert("RGBA")
    overlay = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    digest = _digest(brief.seed)
    blob_x = int(80 + digest[1] / 255 * 360) * scale // 2
    blob_y = int(40 + digest[2] / 255 * 180) * scale // 2
    blob = 280 * scale // 2
    draw.ellipse((blob_x, blob_y, blob_x + blob * 2, blob_y + blob * 2), fill=(*palette.blob, 150))
    draw.ellipse((width - 260, height - 420, width + 80, height - 40), fill=(*palette.blob, 90))
    letter = _monogram(brief.title)
    if letter:
        giant = _font("NotoSansThai-Bold.ttf" if _THAI.match(letter) else "Inter-SemiBold.ttf", 280)
        draw.text((width - 360, -30), letter, font=giant, fill=(*palette.accent, 42))
    image = Image.alpha_composite(image, overlay)
    ink = ImageDraw.Draw(image)
    _motif(ink, brief.topic, (72, 78, 112), palette.accent)
    kicker = palette.label_th if _THAI.search(brief.title) else palette.label
    _draw_text(ink, (72, 214), kicker.upper() if kicker.isascii() else kicker, 28, palette.accent, False)
    lines = _wrap(ink, brief.title, 52, width - 144, 4)
    y = 268
    for line in lines:
        _draw_text(ink, (72, y), line, 52, palette.ink, True)
        y += 68
    chips = brief.keywords[:4]
    if chips:
        chip_y = height - 230
        x = 72
        row_height = 64
        for word in chips:
            pad = 28
            chip_w = int(_text_width(ink, word, 26, False) + pad * 2)
            if x + chip_w > width - 72:
                break
            ink.rounded_rectangle((x, chip_y, x + chip_w, chip_y + row_height), radius=row_height // 2, fill=(255, 255, 255, 230))
            _draw_text(ink, (x + pad, chip_y + 14), word, 26, palette.chip_ink, False)
            x += chip_w + 16
    return image.convert("RGB").resize((420, 560), Image.Resampling.LANCZOS)


def render_cover_jpeg(filename: str, texts: list[str]) -> bytes:
    brief = cover_brief(filename, texts)
    image = render_cover_image(brief)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=72, optimize=True, subsampling=2)
    return buffer.getvalue()


def store_cover(pdf_path: Path, dest: Path, filename: str, texts: list[str]) -> bool:
    """Replace a plain-text thumbnail with a generated cover.

    A designed first page is left alone when a thumbnail is already there.
    Returns True when the file on disk changes.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    if is_text_only_first_page(pdf_path):
        data = render_cover_jpeg(filename, texts)
        if dest.is_file() and dest.read_bytes() == data:
            return False
        dest.write_bytes(data)
        return True
    if dest.is_file():
        return False
    from app.ingest import write_thumbnail

    write_thumbnail(pdf_path, dest)
    return dest.is_file()


def refresh_stored_cover(db, settings, file_id: str) -> bool:
    """Regenerate one ready file's cover from the text already in the index."""
    row = db.get_file(file_id)
    if row is None or row["status"] != "ready":
        return False
    pdf_path = settings.pdf_dir / f"{file_id}.pdf"
    if not pdf_path.is_file():
        return False
    changed = store_cover(
        pdf_path,
        settings.thumbs_dir / f"{file_id}.jpg",
        row["filename"],
        db.page_texts(file_id),
    )
    if changed:
        db.update_file(file_id, progress=int(row["progress"] or 0))
    return changed
