"""Runtime settings. Everything optional has a safe local default."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return int(raw)


@dataclass
class Settings:
    data_dir: Path
    max_upload_bytes: int = 50 * 1024 * 1024
    max_total_bytes: int = 500 * 1024 * 1024
    max_pages: int = 100
    max_files: int = 200
    max_folder_files: int = 30
    min_text_chars: int = 20
    ocr_scale: float = 3.0
    hf_token: str = ""
    dataset_repo: str = ""

    @classmethod
    def from_env(cls) -> Settings:
        data = Path(os.environ.get("DATA_DIR", "data")).expanduser().resolve()
        scale = os.environ.get("OCR_SCALE", "").strip()
        return cls(
            data_dir=data,
            max_upload_bytes=_int("MAX_UPLOAD_BYTES", 50 * 1024 * 1024),
            max_total_bytes=_int("MAX_TOTAL_BYTES", 500 * 1024 * 1024),
            max_pages=_int("MAX_PAGES", 100),
            max_files=_int("MAX_FILES", 200),
            max_folder_files=_int("MAX_FOLDER_FILES", 30),
            min_text_chars=_int("MIN_TEXT_CHARS", 20),
            ocr_scale=float(scale) if scale else 3.0,
            hf_token=os.environ.get("HF_TOKEN", "").strip(),
            dataset_repo=os.environ.get("DATASET_REPO", "").strip(),
        )

    @property
    def pdf_dir(self) -> Path:
        return self.data_dir / "pdfs"

    @property
    def thumbs_dir(self) -> Path:
        return self.data_dir / "thumbs"

    @property
    def page_cache_dir(self) -> Path:
        return self.data_dir / "pagecache"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "library.db"

    @property
    def persistence_enabled(self) -> bool:
        return bool(self.hf_token and self.dataset_repo)
