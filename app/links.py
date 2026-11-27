"""Turn public Google Drive and OneDrive share links into direct downloads.

Only those hosts are fetched. Redirects are checked against the same allowlist
so a share page cannot bounce the server at an internal address.
"""

from __future__ import annotations

import base64
import ipaddress
import re
import urllib.parse
from dataclasses import dataclass
from html import unescape
from pathlib import Path

import requests

class LinkError(ValueError):
    """A share link we refuse, or a download that did not yield a PDF."""


GOOGLE_HOSTS = {"drive.google.com", "docs.google.com"}
ONEDRIVE_HOSTS = {"1drv.ms", "onedrive.live.com", "api.onedrive.com"}

_DOWNLOAD_SUFFIXES = (
    "googleusercontent.com",
    "usercontent.google.com",
    "1drv.com",
    "sharepoint.com",
    "svc.ms",
    "onedrive.live.com",
)
_EXACT_DOWNLOAD_HOSTS = GOOGLE_HOSTS | ONEDRIVE_HOSTS | {"storage.live.com"}

_FILE_ID = re.compile(r"^[A-Za-z0-9_-]{10,}$")
_ANCHOR = re.compile(
    r'href="https://drive\.google\.com/file/d/([A-Za-z0-9_-]{10,})/[^"]*"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_TITLE = re.compile(r'class="flip-entry-title"[^>]*>(.*?)</div>', re.IGNORECASE | re.DOTALL)
_CONFIRM_VALUE = re.compile(r'name="confirm"\s+value="([^"]+)"', re.IGNORECASE)
_CONFIRM_QUERY = re.compile(r"[?&]confirm=([0-9A-Za-z_\-]+)")
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class ShareLink:
    provider: str  # gdrive | onedrive
    kind: str  # file | folder
    original_url: str
    direct_url: str
    resource_id: str
    resourcekey: str | None = None

    @property
    def source_name(self) -> str:
        if self.provider == "gdrive":
            return "gdrive-folder" if self.kind == "folder" else "gdrive"
        return "onedrive-folder" if self.kind == "folder" else "onedrive"

    @property
    def placeholder_name(self) -> str:
        service = "Google Drive" if self.provider == "gdrive" else "OneDrive"
        noun = "folder" if self.kind == "folder" else "file"
        return f"{service} {noun}"


def encode_share_url(url: str) -> str:
    """Microsoft's sharing token: u! + unpadded base64url of the share URL."""
    raw = base64.b64encode(url.encode("utf-8")).decode("ascii")
    return "u!" + raw.rstrip("=").replace("/", "_").replace("+", "-")


def onedrive_content_url(share_url: str) -> str:
    token = encode_share_url(share_url)
    return f"https://api.onedrive.com/v1.0/shares/{token}/root/content"


def onedrive_children_url(share_url: str) -> str:
    token = encode_share_url(share_url)
    return f"https://api.onedrive.com/v1.0/shares/{token}/root/children"


def onedrive_root_url(share_url: str) -> str:
    token = encode_share_url(share_url)
    return f"https://api.onedrive.com/v1.0/shares/{token}/root"


def gdrive_download_url(file_id: str, resourcekey: str | None = None) -> str:
    url = f"https://drive.google.com/uc?export=download&id={file_id}"
    if resourcekey:
        url += "&resourcekey=" + urllib.parse.quote(resourcekey, safe="")
    return url


def gdrive_folder_url(folder_id: str, resourcekey: str | None = None) -> str:
    url = f"https://drive.google.com/embeddedfolderview?id={folder_id}"
    if resourcekey:
        url += "&resourcekey=" + urllib.parse.quote(resourcekey, safe="")
    return url


def hostname_of(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise LinkError("Only http and https links can be added")
    if parsed.username or parsed.password:
        raise LinkError("Links with a username or password in them are not allowed")
    host = (parsed.hostname or "").lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host:
        raise LinkError("That link does not point at a site")
    if host in {"localhost", "0.0.0.0"} or host.endswith(".local") or host.endswith(".internal"):
        raise LinkError("That address is not a public share link")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise LinkError("That address is not a public share link")
    return host


def assert_download_host(url: str) -> str:
    host = hostname_of(url)
    if host in _EXACT_DOWNLOAD_HOSTS:
        return host
    if any(host == suffix or host.endswith("." + suffix) for suffix in _DOWNLOAD_SUFFIXES):
        return host
    raise LinkError(f"Refusing to download from {host}")


def parse_share_link(url: str) -> ShareLink:
    original = (url or "").strip()
    if not original:
        raise LinkError("Paste a Google Drive or OneDrive link")
    if len(original) > 2000:
        raise LinkError("That link is too long")
    host = hostname_of(original)
    if host in GOOGLE_HOSTS:
        return _parse_google(original)
    if host in ONEDRIVE_HOSTS or host.endswith(".sharepoint.com") or host.endswith(".1drv.com"):
        return _parse_onedrive(original)
    raise LinkError(
        "Paste a public Google Drive or OneDrive link. Other web addresses are not downloaded."
    )


def _resourcekey(parsed: urllib.parse.ParseResult) -> str | None:
    values = urllib.parse.parse_qs(parsed.query).get("resourcekey") or []
    if not values:
        return None
    key = values[0].strip()
    if not key or len(key) > 200:
        return None
    return key


def _check_id(file_id: str) -> str:
    if not _FILE_ID.fullmatch(file_id):
        raise LinkError("Could not find a file id in that Google Drive link")
    return file_id


def _parse_google(url: str) -> ShareLink:
    parsed = urllib.parse.urlparse(url)
    path = parsed.path or ""
    if re.search(r"/(document|spreadsheets|presentation)/", path):
        raise LinkError(
            "That is a Google Docs, Sheets, or Slides link. Share the PDF file itself, or a folder of PDFs."
        )
    query = urllib.parse.parse_qs(parsed.query)
    key = _resourcekey(parsed)
    folder = re.search(r"/folders/([A-Za-z0-9_-]{10,})", path)
    if folder or path.rstrip("/").endswith("/folderview") or "/folderview" in path:
        folder_id = folder.group(1) if folder else (query.get("id") or [""])[0]
        folder_id = _check_id(folder_id)
        return ShareLink(
            provider="gdrive",
            kind="folder",
            original_url=url,
            direct_url=gdrive_folder_url(folder_id, key),
            resource_id=folder_id,
            resourcekey=key,
        )
    file_match = re.search(r"/file/d/([A-Za-z0-9_-]{10,})", path)
    file_id = file_match.group(1) if file_match else (query.get("id") or [""])[0]
    if not file_id:
        raise LinkError("Could not find a Google Drive file id in that link")
    file_id = _check_id(file_id)
    return ShareLink(
        provider="gdrive",
        kind="file",
        original_url=url,
        direct_url=gdrive_download_url(file_id, key),
        resource_id=file_id,
        resourcekey=key,
    )


def _onedrive_kind(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    path = (parsed.path or "").lower()
    host = hostname_of(url)
    if host == "1drv.ms":
        parts = [part for part in path.split("/") if part]
        if parts and parts[0] == "f":
            return "folder"
        return "file"
    if "/:f:/" in path or "/folders/" in path:
        return "folder"
    return "file"


def _parse_onedrive(url: str) -> ShareLink:
    kind = _onedrive_kind(url)
    token = encode_share_url(url)
    direct = onedrive_children_url(url) if kind == "folder" else onedrive_content_url(url)
    return ShareLink(
        provider="onedrive",
        kind=kind,
        original_url=url,
        direct_url=direct,
        resource_id=token,
    )


def extract_confirm_token(page: str) -> str | None:
    match = _CONFIRM_VALUE.search(page) or _CONFIRM_QUERY.search(page)
    if match:
        return match.group(1)
    return None


def parse_drive_folder_html(page: str) -> list[tuple[str, str]]:
    """Return (file id, display name) pairs from Drive's public folder view."""
    found: list[tuple[str, str]] = []
    for match in _ANCHOR.finditer(page or ""):
        file_id = match.group(1)
        inner = match.group(2)
        title = _TITLE.search(inner)
        name = unescape(_TAG.sub("", title.group(1) if title else inner))
        name = re.sub(r"\s+", " ", name).strip()
        found.append((file_id, name))
    if not found:
        for file_id in re.findall(r"/file/d/([A-Za-z0-9_-]{10,})", page or ""):
            found.append((file_id, ""))
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for file_id, name in found:
        if file_id in seen:
            continue
        seen.add(file_id)
        unique.append((file_id, name))
    return unique


def filename_from_disposition(header: str | None) -> str | None:
    if not header:
        return None
    starred = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", header, re.IGNORECASE)
    if starred:
        return urllib.parse.unquote(starred.group(1).strip().strip('"'))
    quoted = re.search(r'filename\s*=\s*"([^"]+)"', header, re.IGNORECASE)
    if quoted:
        return quoted.group(1)
    plain = re.search(r"filename\s*=\s*([^;]+)", header, re.IGNORECASE)
    if plain:
        return plain.group(1).strip().strip('"')
    return None


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = "FolioPDFSearch/1.0"
    session.max_redirects = 5

    def _guard(response: requests.Response, *args: object, **kwargs: object) -> requests.Response:
        if response.is_redirect or response.is_permanent_redirect:
            location = response.headers.get("Location")
            if location:
                assert_download_host(urllib.parse.urljoin(response.url, location))
        return response

    session.hooks["response"].append(_guard)
    return session


def _stream_to(response: requests.Response, dest: Path, max_bytes: int) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".part")
    size = 0
    try:
        with partial.open("wb") as handle:
            for chunk in response.iter_content(chunk_size=256 * 1024):
                if not chunk:
                    continue
                size += len(chunk)
                if size > max_bytes:
                    raise LinkError("That file is larger than the 50 MB limit")
                handle.write(chunk)
        if size < 5:
            raise LinkError("The download was empty")
        with partial.open("rb") as handle:
            if handle.read(5) != b"%PDF-":
                raise LinkError("That download is not a PDF")
        partial.replace(dest)
    except Exception:
        partial.unlink(missing_ok=True)
        raise
    finally:
        response.close()
    return size


def _content_type(response: requests.Response) -> str:
    return (response.headers.get("Content-Type") or "").split(";")[0].strip().lower()


def download_gdrive_file(
    file_id: str,
    dest: Path,
    max_bytes: int,
    session: requests.Session | None = None,
    resourcekey: str | None = None,
) -> tuple[int, str]:
    session = session or make_session()
    assert_download_host("https://drive.google.com/uc")
    params: dict[str, str] = {"export": "download", "id": file_id}
    if resourcekey:
        params["resourcekey"] = resourcekey
    response = session.get(
        "https://drive.google.com/uc",
        params=params,
        stream=True,
        timeout=60,
    )
    response.raise_for_status()
    filename = filename_from_disposition(response.headers.get("Content-Disposition")) or "document.pdf"
    if "html" in _content_type(response):
        page = response.text
        response.close()
        token = extract_confirm_token(page) or "t"
        params["confirm"] = token
        response = session.get(
            "https://drive.google.com/uc",
            params=params,
            stream=True,
            timeout=120,
        )
        response.raise_for_status()
        filename = filename_from_disposition(response.headers.get("Content-Disposition")) or filename
        if "html" in _content_type(response):
            response.close()
            fallback = session.get(
                "https://drive.usercontent.google.com/download",
                params={"id": file_id, "export": "download", "confirm": "t", **({"resourcekey": resourcekey} if resourcekey else {})},
                stream=True,
                timeout=120,
            )
            fallback.raise_for_status()
            if "html" in _content_type(fallback):
                fallback.close()
                raise LinkError(
                    "Google Drive did not return a PDF. Check that the file is shared as anyone with the link."
                )
            filename = filename_from_disposition(fallback.headers.get("Content-Disposition")) or filename
            size = _stream_to(fallback, dest, max_bytes)
            return size, filename
    size = _stream_to(response, dest, max_bytes)
    return size, filename


def list_gdrive_folder(
    folder_id: str,
    session: requests.Session | None = None,
    resourcekey: str | None = None,
) -> list[tuple[str, str]]:
    session = session or make_session()
    url = gdrive_folder_url(folder_id, resourcekey)
    assert_download_host(url)
    try:
        response = session.get(url, timeout=30)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise LinkError(
            "Could not open that Google Drive folder. Check that it is shared as anyone with the link."
        ) from exc
    return parse_drive_folder_html(response.text[:2_000_000])


def _onedrive_error(exc: requests.RequestException) -> LinkError:
    return LinkError(
        "OneDrive refused that link. It must be shared as anyone with the link, and it must be a PDF or a folder of PDFs."
    )


def onedrive_metadata(share_url: str, session: requests.Session | None = None) -> dict:
    session = session or make_session()
    url = onedrive_root_url(share_url)
    assert_download_host(url)
    try:
        response = session.get(url, headers={"Accept": "application/json"}, timeout=30)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise _onedrive_error(exc) from exc
    data = response.json()
    if not isinstance(data, dict):
        raise LinkError("OneDrive returned an unexpected response")
    return data


def list_onedrive_children(share_url: str, session: requests.Session | None = None) -> list[dict]:
    session = session or make_session()
    url: str | None = onedrive_children_url(share_url)
    items: list[dict] = []
    pages = 0
    while url and pages < 10:
        assert_download_host(url)
        try:
            response = session.get(url, headers={"Accept": "application/json"}, timeout=30)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise _onedrive_error(exc) from exc
        payload = response.json()
        values = payload.get("value") if isinstance(payload, dict) else None
        if isinstance(values, list):
            items.extend(item for item in values if isinstance(item, dict))
        next_link = payload.get("@odata.nextLink") if isinstance(payload, dict) else None
        url = next_link if isinstance(next_link, str) else None
        pages += 1
    return items


def download_onedrive_content(
    share_url: str,
    dest: Path,
    max_bytes: int,
    session: requests.Session | None = None,
) -> tuple[int, str]:
    session = session or make_session()
    meta = onedrive_metadata(share_url, session)
    if "folder" in meta:
        raise LinkError("That OneDrive link is a folder, not a single PDF")
    name = str(meta.get("name") or "document.pdf")
    url = onedrive_content_url(share_url)
    assert_download_host(url)
    try:
        response = session.get(url, stream=True, timeout=120)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise _onedrive_error(exc) from exc
    if "html" in _content_type(response) or "json" in _content_type(response):
        response.close()
        raise LinkError("OneDrive did not return a PDF for that link")
    filename = filename_from_disposition(response.headers.get("Content-Disposition")) or name
    size = _stream_to(response, dest, max_bytes)
    return size, filename


def download_url_to(
    url: str,
    dest: Path,
    max_bytes: int,
    session: requests.Session | None = None,
) -> tuple[int, str]:
    """Download a URL that OneDrive already gave us as a pre-authenticated file link."""
    session = session or make_session()
    assert_download_host(url)
    try:
        response = session.get(url, stream=True, timeout=120)
        response.raise_for_status()
    except requests.RequestException as exc:
        raise _onedrive_error(exc) from exc
    if "html" in _content_type(response):
        response.close()
        raise LinkError("The shared file did not download as a PDF")
    filename = filename_from_disposition(response.headers.get("Content-Disposition")) or "document.pdf"
    size = _stream_to(response, dest, max_bytes)
    return size, filename


def looks_like_pdf_name(name: str) -> bool:
    cleaned = (name or "").strip().lower()
    if not cleaned or "." not in cleaned:
        return False
    return cleaned.endswith(".pdf")
