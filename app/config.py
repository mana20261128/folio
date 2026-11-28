"""Runtime settings. Everything optional has a safe local default."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def clean_gas_url(raw: str) -> str:
    """Drop whitespace and a matching pair of quotes around a relay URL."""
    text = (raw or "").strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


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
    admin_emails: str = ""
    gas_mail_url: str = ""
    brevo_api_key: str = ""
    resend_api_key: str = ""
    email_from: str = "folio@localhost"
    email_from_name: str = "Folio"
    public_base_url: str = "https://folio-vtav.onrender.com"
    dev_mode: bool = False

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
            admin_emails=os.environ.get("ADMIN_EMAILS", "").strip(),
            gas_mail_url=clean_gas_url(os.environ.get("GAS_MAIL_URL", "")),
            brevo_api_key=os.environ.get("BREVO_API_KEY", "").strip(),
            resend_api_key=os.environ.get("RESEND_API_KEY", "").strip(),
            email_from=os.environ.get("EMAIL_FROM", "folio@localhost").strip() or "folio@localhost",
            email_from_name=os.environ.get("EMAIL_FROM_NAME", "Folio").strip() or "Folio",
            public_base_url=os.environ.get("PUBLIC_BASE_URL", "https://folio-vtav.onrender.com").strip().rstrip("/"),
            dev_mode=os.environ.get("DEV_MODE", "").strip() == "1",
        )

    def admin_email_set(self) -> set[str]:
        return {part.strip().lower() for part in self.admin_emails.split(",") if part.strip()}

    @property
    def cookie_secure(self) -> bool:
        return self.public_base_url.startswith("https://")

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
