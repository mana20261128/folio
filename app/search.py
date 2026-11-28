"""Ranked page search over the trigram index."""

from __future__ import annotations

import re
import sqlite3
import time

from app.db import Database
from app.status import indexing_note
from app.textutil import find_spans, normalize_text, score_text, snippet_html, tokenize_query

_PDF_SUFFIX = re.compile(r"\.pdf$", re.IGNORECASE)


def _fts_query(terms: list[str]) -> str:
    parts = []
    for term in terms:
        parts.append('"' + term.replace('"', '""') + '"')
    return " AND ".join(parts)


def _like_clause(terms: list[str]) -> tuple[str, list[str]]:
    clauses: list[str] = []
    params: list[str] = []
    for term in terms:
        escaped = (
            term.lower()
            .replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        clauses.append("LOWER(text) LIKE ? ESCAPE '\\'")
        params.append(f"%{escaped}%")
    return " AND ".join(clauses), params


def _rows_for(conn: sqlite3.Connection, terms: list[str]) -> list[sqlite3.Row]:
    if all(len(term) >= 3 for term in terms):
        try:
            return list(
                conn.execute(
                    """
                    SELECT file_id, page_num, method, text, bm25(pages_fts) AS bm
                    FROM pages_fts
                    WHERE pages_fts MATCH ?
                    ORDER BY bm
                    LIMIT 120
                    """,
                    (_fts_query(terms),),
                )
            )
        except sqlite3.OperationalError:
            pass
    clause, params = _like_clause(terms)
    return list(
        conn.execute(
            f"""
            SELECT file_id, page_num, method, text, 0 AS bm
            FROM pages
            WHERE {clause}
            """,
            params,
        )
    )


def search_library(db: Database, query: str, limit: int = 20) -> dict:
    started = time.perf_counter()
    original = normalize_text(query)
    if len(original) > 200:
        raise ValueError("That query is too long")
    terms = tokenize_query(original)
    if not terms or len("".join(terms)) < 2:
        raise ValueError("Type at least 2 characters")
    limit = max(1, min(int(limit), 50))

    with db.connect() as conn:
        ready = {
            row["id"]: row
            for row in conn.execute(
                "SELECT id, filename, page_count FROM files WHERE status = 'ready'"
            )
        }
        indexing = int(
            conn.execute(
                "SELECT COUNT(*) AS n FROM files WHERE status NOT IN ('ready', 'error')"
            ).fetchone()["n"]
        )
        rows = _rows_for(conn, terms) if ready else []

    results: list[dict] = []
    matched: set[str] = set()
    for row in rows:
        meta = ready.get(row["file_id"])
        if meta is None:
            continue
        text = row["text"] or ""
        scored = score_text(text, terms)
        if scored is None:
            continue
        score, spans = scored
        try:
            bm = float(row["bm"] or 0)
        except (TypeError, ValueError):
            bm = 0.0
        # bm25 is negative when the match is stronger. Keep it a tie-break only.
        score += max(0.0, -bm) * 0.001
        results.append(
            {
                "file_id": meta["id"],
                "filename": meta["filename"],
                "page": int(row["page_num"]),
                "page_count": int(meta["page_count"] or 0),
                "method": row["method"],
                "snippet": snippet_html(text, spans),
                "score": round(score, 3),
            }
        )
        matched.add(meta["id"])

    for meta in ready.values():
        if meta["id"] in matched:
            continue
        filename = meta["filename"] or ""
        stem = _PDF_SUFFIX.sub("", filename)
        spans: list[tuple[int, int]] = []
        if not all(find_spans(stem, term) for term in terms):
            continue
        for term in terms:
            spans.extend(find_spans(filename, term))
        results.append(
            {
                "file_id": meta["id"],
                "filename": filename,
                "page": 1,
                "page_count": int(meta["page_count"] or 0),
                "method": "filename",
                "snippet": "File name match · " + snippet_html(filename, spans),
                "score": 11.0,
            }
        )

    results.sort(key=lambda item: (-item["score"], item["filename"].lower(), item["page"]))
    took_ms = int((time.perf_counter() - started) * 1000)
    return {
        "query": original,
        "total": len(results),
        "limit": limit,
        "took_ms": took_ms,
        "indexing": indexing,
        "note": indexing_note(indexing),
        "results": results[:limit],
    }
