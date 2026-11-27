"""Query parsing, ranking, and highlighted snippets.

Latin keywords match whole words. Thai has no spaces between words, so any
term that is not purely Latin matches as a substring. That substring match is
what the trigram index retrieves; these helpers confirm and present it.
"""

from __future__ import annotations

import html
import re
import unicodedata

_LATIN_TERM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9'’.\-]*$")
_MEANINGFUL = re.compile(r"[A-Za-z0-9\u0E00-\u0E7F]")
_EDGE_PUNCT = ".,;:!?\"“”‘’()[]{}<>"


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    text = text.replace("\x00", "").replace("\u00ad", "")
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def meaningful_count(text: str) -> int:
    return len(_MEANINGFUL.findall(text or ""))


def is_latin_term(term: str) -> bool:
    return bool(_LATIN_TERM.fullmatch(term))


def tokenize_query(query: str) -> list[str]:
    collapsed = normalize_text(query)
    if not collapsed:
        return []
    terms: list[str] = []
    for raw in collapsed.split(" "):
        term = raw.strip(_EDGE_PUNCT)
        if term:
            terms.append(term)
        if len(terms) == 12:
            break
    return terms


def find_spans(text: str, term: str) -> list[tuple[int, int]]:
    if not text or not term:
        return []
    if is_latin_term(term):
        pattern = rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])"
    else:
        pattern = re.escape(term)
    return [(m.start(), m.end()) for m in re.finditer(pattern, text, flags=re.IGNORECASE)]


def score_text(text: str, terms: list[str]) -> tuple[float, list[tuple[int, int]]] | None:
    spans: list[tuple[int, int]] = []
    score = 0.0
    first: int | None = None
    for term in terms:
        found = find_spans(text, term)
        if not found:
            return None
        spans.extend(found)
        score += 12 + min(len(found), 6) * 2
        if first is None or found[0][0] < first:
            first = found[0][0]
    if len(terms) > 1 and " ".join(terms).lower() in text.lower():
        score += 8
    if first is not None:
        score += max(0.0, 1.5 - first / 800)
    return score, spans


def snippet_html(text: str, spans: list[tuple[int, int]], radius: int = 88) -> str:
    """HTML snippet with match ranges wrapped in <mark>. Text is escaped."""
    if not text:
        return ""
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        start = max(0, min(start, len(text)))
        end = max(start, min(end, len(text)))
        if start == end:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    if not merged:
        excerpt = text[: radius * 2]
        suffix = "…" if len(text) > len(excerpt) else ""
        return html.escape(excerpt) + suffix

    window_start = max(0, merged[0][0] - radius)
    window_end = min(len(text), merged[0][1] + radius)
    for start, end in merged:
        if start <= window_end + 12:
            window_end = min(len(text), max(window_end, end + 24))
    if window_start > 0:
        space = text.rfind(" ", window_start, min(len(text), window_start + 24))
        if space != -1:
            window_start = space + 1
    if window_end < len(text):
        space = text.find(" ", max(window_start, window_end - 24), window_end)
        if space != -1 and space > window_start:
            window_end = space

    chunk = text[window_start:window_end]
    pieces: list[str] = []
    cursor = 0
    for start, end in merged:
        local_start = start - window_start
        local_end = end - window_start
        if local_end <= 0 or local_start >= len(chunk):
            continue
        local_start = max(0, local_start)
        local_end = min(len(chunk), local_end)
        if local_start < cursor:
            continue
        pieces.append(html.escape(chunk[cursor:local_start]))
        pieces.append("<mark>" + html.escape(chunk[local_start:local_end]) + "</mark>")
        cursor = local_end
    pieces.append(html.escape(chunk[cursor:]))
    prefix = "…" if window_start > 0 else ""
    suffix = "…" if window_end < len(text) else ""
    return prefix + "".join(pieces) + suffix


def safe_filename(name: str) -> str:
    name = (name or "").replace("\\", "/").split("/")[-1]
    name = name.replace("\x00", "")
    name = re.sub(r"[\r\n\t]+", " ", name).strip()
    name = name.replace("..", "_")
    if not name:
        name = "document.pdf"
    if not name.lower().endswith(".pdf"):
        name += ".pdf"
    if len(name) > 180:
        name = name[:176].rstrip() + ".pdf"
    return name
