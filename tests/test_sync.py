import sqlite3
from pathlib import Path

from app.config import Settings
from app.db import Database
from app.sync import (
    MIRROR_DELETE_PATTERNS,
    DatasetSync,
    prune_unreferenced,
    remote_paths_to_delete,
)


def _library(path: Path, file_ids: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE files (
            id TEXT PRIMARY KEY,
            filename TEXT,
            size_bytes INTEGER,
            status TEXT,
            created_at TEXT,
            updated_at TEXT
        )
        """
    )
    for file_id in file_ids:
        conn.execute(
            "INSERT INTO files (id, filename, size_bytes, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (file_id, f"{file_id}.pdf", 10, "ready", "t", "t"),
        )
    conn.commit()
    conn.close()


def test_prune_drops_pdfs_and_thumbs_the_index_does_not_mention(tmp_path: Path):
    data = tmp_path / "data"
    kept = "a" * 32
    gone = "b" * 32
    _library(data / "library.db", [kept])
    (data / "pdfs").mkdir()
    (data / "thumbs").mkdir()
    (data / "pdfs" / f"{kept}.pdf").write_bytes(b"%PDF-kept")
    (data / "pdfs" / f"{gone}.pdf").write_bytes(b"%PDF-gone")
    (data / "thumbs" / f"{kept}.jpg").write_bytes(b"kept-thumb")
    (data / "thumbs" / f"{gone}.jpg").write_bytes(b"gone-thumb")
    (data / "pdfs" / "partial.pdf.part").write_bytes(b"partial")

    removed = {path.name for path in prune_unreferenced(data)}

    assert f"{gone}.pdf" in removed
    assert f"{gone}.jpg" in removed
    assert "partial.pdf.part" in removed
    assert (data / "pdfs" / f"{kept}.pdf").read_bytes() == b"%PDF-kept"
    assert (data / "thumbs" / f"{kept}.jpg").read_bytes() == b"kept-thumb"
    assert (data / "library.db").is_file()


def test_remote_mirror_lists_only_missing_shelf_files(tmp_path: Path):
    data = tmp_path / "data"
    kept = "c" * 32
    (data / "pdfs").mkdir(parents=True)
    (data / "thumbs").mkdir()
    (data / "pdfs" / f"{kept}.pdf").write_bytes(b"%PDF")
    (data / "thumbs" / f"{kept}.jpg").write_bytes(b"jpg")
    remote = [
        f"pdfs/{kept}.pdf",
        "pdfs/orphan.pdf",
        f"thumbs/{kept}.jpg",
        "thumbs/orphan.jpg",
        "library.db",
        ".gitattributes",
        "README.md",
        "notes/readme.txt",
    ]
    assert remote_paths_to_delete(remote, data) == ["pdfs/orphan.pdf", "thumbs/orphan.jpg"]
    assert any(pattern.startswith("pdfs/") for pattern in MIRROR_DELETE_PATTERNS)
    assert any(pattern.startswith("thumbs/") for pattern in MIRROR_DELETE_PATTERNS)


def test_vacuum_shrinks_the_database_after_a_delete(tmp_path: Path):
    db = Database(tmp_path / "library.db")
    db.open()
    db.init()
    file_id = "e" * 32
    db.insert_file(
        id=file_id,
        filename="big.pdf",
        size_bytes=1,
        status="ready",
        progress=100,
        source="upload",
    )
    db.replace_pages(file_id, [(1, "text", "lighthouse " * 80_000)])
    db.checkpoint()
    bloated = db.path.stat().st_size
    db.delete_file(file_id)
    db.checkpoint()
    still_large = db.path.stat().st_size
    db.vacuum()
    db.close()
    shrunk = (tmp_path / "library.db").stat().st_size
    assert still_large >= bloated * 0.5
    assert shrunk < still_large / 2


def test_push_vacuums_and_requests_remote_deletes(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    db = Database(data / "library.db")
    db.open()
    db.init()
    settings = Settings(data_dir=data, hf_token="test-token", dataset_repo="owner/folio-library")
    syncer = DatasetSync(settings, db)
    calls = {}

    class FakeApi:
        def __init__(self, token=None):
            calls["token"] = token

        def upload_folder(self, **kwargs):
            calls["upload"] = kwargs
            return {"ok": True}

    monkeypatch.setattr("huggingface_hub.HfApi", FakeApi)
    syncer._push()
    upload = calls["upload"]
    assert upload["repo_id"] == "owner/folio-library"
    assert upload["repo_type"] == "dataset"
    assert "pdfs/**" in upload["delete_patterns"]
    assert "thumbs/**" in upload["delete_patterns"]
    assert "*.db-wal" in upload["ignore_patterns"]


def test_restore_prunes_files_the_index_does_not_mention(tmp_path: Path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    kept = "f" * 32
    gone = "9" * 32

    def fake_download(**kwargs):
        _library = data / "library.db"
        _library.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(_library)
        conn.execute("CREATE TABLE files (id TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO files (id) VALUES (?)", (kept,))
        conn.commit()
        conn.close()
        (data / "pdfs").mkdir()
        (data / "thumbs").mkdir()
        (data / "pdfs" / f"{kept}.pdf").write_bytes(b"%PDF-kept")
        (data / "pdfs" / f"{gone}.pdf").write_bytes(b"%PDF-gone")
        (data / "thumbs" / f"{gone}.jpg").write_bytes(b"gone")

    class FakeApi:
        def __init__(self, token=None):
            pass

        def create_repo(self, **kwargs):
            return None

    monkeypatch.setattr("huggingface_hub.snapshot_download", fake_download)
    monkeypatch.setattr("huggingface_hub.HfApi", FakeApi)
    settings = Settings(data_dir=data, hf_token="test-token", dataset_repo="owner/folio-library")
    DatasetSync(settings, Database(data / "library.db")).restore()
    assert (data / "pdfs" / f"{kept}.pdf").is_file()
    assert not (data / "pdfs" / f"{gone}.pdf").exists()
    assert not (data / "thumbs" / f"{gone}.jpg").exists()
