"""Friendly labels for where a file is in the pipeline."""

from __future__ import annotations


def indexing_note(count: int) -> str | None:
    if count <= 0:
        return None
    if count == 1:
        return "1 file is still being indexed and isn't searchable yet."
    return f"{count} files are still being indexed and aren't searchable yet."


def summarize(rows) -> dict:
    ready = indexing = failed = 0
    for row in rows:
        status = row["status"]
        if status == "ready":
            ready += 1
        elif status == "error":
            failed += 1
        else:
            indexing += 1
    return {
        "ready": ready,
        "indexing": indexing,
        "failed": failed,
        "note": indexing_note(indexing),
    }
