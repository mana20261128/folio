from pathlib import Path

import pytest

from app.links import (
    LinkError,
    assert_download_host,
    download_gdrive_file,
    download_onedrive_content,
    encode_share_url,
    extract_confirm_token,
    gdrive_download_url,
    gdrive_folder_url,
    looks_like_pdf_name,
    onedrive_children_url,
    onedrive_content_url,
    parse_drive_folder_html,
    parse_share_link,
)

FILE_ID = "1aBcDeFgHiJkLmNoPqRs"
FOLDER_ID = "1FolderIdExampleXXXX"
DRIVE_FILE = f"https://drive.google.com/file/d/{FILE_ID}/view?usp=sharing"
ONEDRIVE_FILE = "https://1drv.ms/b/s!AiqExampleShare"
ONEDRIVE_TOKEN = "u!aHR0cHM6Ly8xZHJ2Lm1zL2IvcyFBaXFFeGFtcGxlU2hhcmU"


def test_google_drive_file_links_become_direct_downloads():
    samples = [
        DRIVE_FILE,
        f"https://drive.google.com/file/d/{FILE_ID}/preview",
        f"https://drive.google.com/open?id={FILE_ID}",
        f"https://drive.google.com/uc?id={FILE_ID}&export=download",
        f"https://www.drive.google.com/file/d/{FILE_ID}/view",
    ]
    for url in samples:
        parsed = parse_share_link(url)
        assert parsed.provider == "gdrive"
        assert parsed.kind == "file"
        assert parsed.resource_id == FILE_ID
        assert parsed.direct_url == gdrive_download_url(FILE_ID)


def test_google_drive_folder_links_become_the_public_folder_view():
    samples = [
        f"https://drive.google.com/drive/folders/{FOLDER_ID}?usp=sharing",
        f"https://drive.google.com/drive/u/0/folders/{FOLDER_ID}",
        f"https://drive.google.com/folderview?id={FOLDER_ID}",
    ]
    for url in samples:
        parsed = parse_share_link(url)
        assert parsed.kind == "folder"
        assert parsed.resource_id == FOLDER_ID
        assert parsed.direct_url == gdrive_folder_url(FOLDER_ID)


def test_google_drive_resource_key_is_kept():
    url = f"{DRIVE_FILE}&resourcekey=0-AbCdEfGhIjKlMnOp"
    parsed = parse_share_link(url)
    assert "resourcekey=0-AbCdEfGhIjKlMnOp" in parsed.direct_url
    assert parsed.direct_url.startswith("https://drive.google.com/uc?export=download&id=")


def test_google_docs_links_are_rejected():
    url = f"https://docs.google.com/document/d/{FILE_ID}/edit?usp=sharing"
    with pytest.raises(LinkError, match="Google Docs"):
        parse_share_link(url)


def test_onedrive_share_links_convert_to_the_shares_api():
    parsed = parse_share_link(ONEDRIVE_FILE)
    assert parsed.provider == "onedrive"
    assert parsed.kind == "file"
    assert parsed.resource_id == ONEDRIVE_TOKEN
    assert parsed.direct_url == (
        "https://api.onedrive.com/v1.0/shares/" + ONEDRIVE_TOKEN + "/root/content"
    )
    assert parsed.direct_url == onedrive_content_url(ONEDRIVE_FILE)
    assert encode_share_url(ONEDRIVE_FILE) == ONEDRIVE_TOKEN

    folder = parse_share_link("https://1drv.ms/f/s!AiqExampleShare")
    assert folder.kind == "folder"
    assert folder.direct_url == onedrive_children_url("https://1drv.ms/f/s!AiqExampleShare")

    live = "https://onedrive.live.com/:b:/g/personal/user/ABCDEFGHIJKLMNOP?e=abc123"
    assert parse_share_link(live).kind == "file"
    assert parse_share_link(live).direct_url == onedrive_content_url(live)

    live_folder = "https://onedrive.live.com/:f:/g/personal/user/ABCDEFGHIJKLMNOP?e=abc123"
    assert parse_share_link(live_folder).kind == "folder"
    assert parse_share_link(live_folder).direct_url == onedrive_children_url(live_folder)

    sharepoint = "https://contoso.sharepoint.com/:b:/s/team/Eabcdefghijklmnop?e=xyz"
    parsed_sp = parse_share_link(sharepoint)
    assert parsed_sp.provider == "onedrive"
    assert parsed_sp.kind == "file"
    assert parsed_sp.direct_url == onedrive_content_url(sharepoint)


def test_other_urls_are_refused():
    refused = [
        "https://evil.example/file.pdf",
        f"https://drive.google.com.evil.example/file/d/{FILE_ID}/view",
        "http://127.0.0.1/secret.pdf",
        "http://169.254.169.254/latest/meta-data",
        "file:///etc/passwd",
        "https://user:pass@drive.google.com/file/d/" + FILE_ID + "/view",
        "",
        "   ",
    ]
    for url in refused:
        with pytest.raises(LinkError):
            parse_share_link(url)
    with pytest.raises(LinkError):
        assert_download_host("https://evil.example/redirected")
    assert assert_download_host("https://drive.usercontent.google.com/download?id=1") == (
        "drive.usercontent.google.com"
    )


def test_folder_html_lists_files_and_confirm_token_is_read():
    html = """
    <div class="flip-entry">
      <a href="https://drive.google.com/file/d/AAAAAAAAAAAAAAAAAAAAAA/view?usp=drive_web">
        <div class="flip-entry-title">Notes.pdf</div>
      </a>
    </div>
    <div class="flip-entry">
      <a href="https://drive.google.com/file/d/BBBBBBBBBBBBBBBBBBBBBB/view?usp=drive_web">
        <div class="flip-entry-title">Photo.png</div>
      </a>
    </div>
    <a href="https://drive.google.com/file/d/AAAAAAAAAAAAAAAAAAAAAA/view">Notes.pdf</a>
    """
    found = parse_drive_folder_html(html)
    assert found == [
        ("AAAAAAAAAAAAAAAAAAAAAA", "Notes.pdf"),
        ("BBBBBBBBBBBBBBBBBBBBBB", "Photo.png"),
    ]
    pdfs = [(file_id, name) for file_id, name in found if looks_like_pdf_name(name)]
    assert pdfs == [("AAAAAAAAAAAAAAAAAAAAAA", "Notes.pdf")]
    page = '<input type="hidden" name="confirm" value="t0k3n_value">'
    assert extract_confirm_token(page) == "t0k3n_value"
    assert extract_confirm_token("https://drive.google.com/uc?export=download&confirm=abcd&id=1") == "abcd"


class _Response:
    def __init__(self, *, content=b"", text="", headers=None, status=200, payload=None):
        self.content = content
        self.text = text
        self.headers = headers or {}
        self.status_code = status
        self._payload = payload
        self.url = "https://drive.google.com/uc"

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"status {self.status_code}")

    def iter_content(self, chunk_size=1024):
        yield self.content

    def json(self):
        return self._payload

    def close(self):
        return None


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs.get("params")))
        return self.responses.pop(0)


def test_google_download_uses_the_converted_url_and_confirm_token(tmp_path: Path):
    dest = tmp_path / "notes.pdf"
    pdf = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
    session = _Session(
        [
            _Response(
                text='<a href="/uc?export=download&confirm=t0k3n_value&id=x">Download</a>',
                headers={"Content-Type": "text/html"},
            ),
            _Response(
                content=pdf,
                headers={
                    "Content-Type": "application/pdf",
                    "Content-Disposition": 'attachment; filename="Harbor notes.pdf"',
                },
            ),
        ]
    )
    size, name = download_gdrive_file(FILE_ID, dest, 50 * 1024 * 1024, session=session)
    assert session.calls[0][0] == "https://drive.google.com/uc"
    assert session.calls[0][1]["id"] == FILE_ID
    assert session.calls[0][1]["export"] == "download"
    assert session.calls[1][1]["confirm"] == "t0k3n_value"
    assert name == "Harbor notes.pdf"
    assert size == len(pdf)
    assert dest.read_bytes().startswith(b"%PDF-")


def test_onedrive_download_uses_the_shares_content_url(tmp_path: Path):
    dest = tmp_path / "notes.pdf"
    pdf = b"%PDF-1.4\n%onedrive\n"
    session = _Session(
        [
            _Response(
                payload={"name": "Tide table.pdf", "file": {"mimeType": "application/pdf"}},
                headers={"Content-Type": "application/json"},
            ),
            _Response(content=pdf, headers={"Content-Type": "application/pdf"}),
        ]
    )
    size, name = download_onedrive_content(ONEDRIVE_FILE, dest, 50 * 1024 * 1024, session=session)
    assert session.calls[0][0] == f"https://api.onedrive.com/v1.0/shares/{ONEDRIVE_TOKEN}/root"
    assert session.calls[1][0] == f"https://api.onedrive.com/v1.0/shares/{ONEDRIVE_TOKEN}/root/content"
    assert "1drv.ms" not in session.calls[1][0]
    assert name == "Tide table.pdf"
    assert size == len(pdf)
    assert dest.read_bytes().startswith(b"%PDF-")
