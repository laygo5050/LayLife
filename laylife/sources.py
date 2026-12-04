"""Pinned manifests for official food-composition archives.

``SOURCES`` is the SR Legacy CSV, Foundation Foods JSON, and TFDA open-data
snapshot used by LayLife. Importing this module does not open a socket, read
the cache, or contact the network.

``download`` reuses a cached archive only when its bytes match the pin. A
mismatched file already at the destination is left unchanged. A missing
archive is streamed over HTTPS to a unique sibling temporary file, checked,
and published with an atomic rename.

``verify`` returns the lowercase SHA-256 of ``path`` after that digest matches
``expected_sha256`` and ``ZipFile.testzip`` reports no bad member.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import random
import tempfile
import time
import zipfile
from pathlib import Path
from typing import BinaryIO, TypedDict
from urllib.parse import urlsplit

__all__ = [
    "SOURCES",
    "ArchiveIntegrityError",
    "DigestMismatchError",
    "DownloadError",
    "PinnedArtifactConflictError",
    "SourceError",
    "SourceIntegrityError",
    "SourceSpec",
    "UnknownSourceError",
    "download",
    "verify",
]

logger = logging.getLogger(__name__)

_CHUNK_SIZE = 1024 * 1024
_MAX_ATTEMPTS = 5
_RETRYABLE_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_HEX_DIGITS = frozenset("0123456789abcdef")
_FDC_DATASET_ROOT = "https://fdc.nal.usda.gov/fdc-datasets/"
_TFDA_EXPORT_URL = "https://data.fda.gov.tw/data/opendata/export/20/csv"
_USER_AGENT = "LayLife/1.0 (pinned food-composition archive fetch)"
_FIELDS = (
    "institution",
    "title",
    "region",
    "license",
    "homepage",
    "version",
    "url",
    "filename",
    "sha256",
)

class SourceSpec(TypedDict):
    institution: str
    title: str
    region: str
    license: str
    homepage: str
    version: str
    url: str
    filename: str
    sha256: str

class SourceError(Exception):
    """Base error for manifest lookup and archive acquisition."""

class UnknownSourceError(SourceError):
    """The requested source code is not in ``SOURCES``."""

    def __init__(self, code: str, known: tuple[str, ...]) -> None:
        self.code = code
        self.known = known
        joined = ", ".join(known)
        super().__init__(f"unknown source {code!r}; known sources: {joined}")

class SourceIntegrityError(SourceError):
    """SHA-256 or ZIP integrity check failed."""

class DigestMismatchError(SourceIntegrityError):
    """The file digest is not the pinned SHA-256."""

    def __init__(self, path: Path, expected: str, actual: str) -> None:
        self.path = path
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"SHA-256 mismatch for {path}: expected {expected}, got {actual}"
        )

class ArchiveIntegrityError(SourceIntegrityError):
    """The file is not a ZIP, or a member failed its CRC."""

    def __init__(self, path: Path, member: str | None, detail: str) -> None:
        self.path = path
        self.member = member
        self.detail = detail
        where = f" member {member!r}" if member else ""
        super().__init__(f"ZIP integrity check failed for {path}{where}: {detail}")

class PinnedArtifactConflictError(SourceError):
    """An existing destination does not match its pin and was not replaced."""

    def __init__(self, path: Path, reason: SourceIntegrityError | str) -> None:
        self.path = path
        self.reason = reason
        super().__init__(f"refusing to overwrite pinned archive {path}: {reason}")

class DownloadError(SourceError):
    """The pinned HTTPS URL could not be fetched."""

# Acceptance baseline 2026-12-04.
# USDA versions are the dates embedded in the official archive names.
# The TFDA version is the local snapshot date, not the 2026-10-05 metadata
# update time published by the agency and not a separate release day.
SOURCES: dict[str, SourceSpec] = {
    "sr": {
        "institution": "U.S. Department of Agriculture",
        "title": "FoodData Central SR Legacy",
        "region": "US",
        "license": "CC0",
        "homepage": "https://fdc.nal.usda.gov/",
        "version": "2018-04",
        "url": (
            "https://fdc.nal.usda.gov/fdc-datasets/"
            "FoodData_Central_sr_legacy_food_csv_2018-04.zip"
        ),
        "filename": "FoodData_Central_sr_legacy_food_csv_2018-04.zip",
        "sha256": "b80817294b8850530aaedf2e515c02593b1824f763a0ff356e5c2081643e6fd0",
    },
    "foundation": {
        "institution": "U.S. Department of Agriculture",
        "title": "FoodData Central Foundation Foods",
        "region": "US",
        "license": "CC0",
        "homepage": "https://fdc.nal.usda.gov/",
        "version": "2026-10-29",
        "url": (
            "https://fdc.nal.usda.gov/fdc-datasets/"
            "FoodData_Central_foundation_food_json_2026-10-29.zip"
        ),
        "filename": "FoodData_Central_foundation_food_json_2026-10-29.zip",
        "sha256": "dd414cc9f1a132626bad354ef6655972c78b44aff14f16114dc899708663c579",
    },
    "tfda": {
        "institution": "衛生福利部食品藥物管理署",
        "title": "食品營養成分資料庫",
        "region": "TW",
        "license": "政府資料開放授權條款-第1版",
        "homepage": "https://data.gov.tw/dataset/8543",
        "version": "2026-12-04",
        "url": "https://data.fda.gov.tw/data/opendata/export/20/csv",
        "filename": "TFDA_8543_2026-12-04.zip",
        "sha256": "9aeb0cdbefad3f82be9b4089f044c8d0bc087a6b7453ba96832d126ff6ea3aa1",
    },
}

def _normalize_sha256(value: str) -> str:
    if not isinstance(value, str):
        raise TypeError("expected_sha256 must be a string")
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(char not in _HEX_DIGITS for char in normalized):
        raise ValueError("expected_sha256 must be 64 hexadecimal characters")
    return normalized

def _require_https_url(url: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError(f"pinned URL must be credential-free HTTPS: {url}")

def _require_plain_filename(name: str) -> None:
    if (
        not name
        or name != Path(name).name
        or name in {".", ".."}
        or any(separator in name for separator in ("/", "\\", ":"))
    ):
        raise ValueError(f"pinned filename must be a single path segment: {name}")

def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()

def verify(path: str | Path, expected_sha256: str) -> str:
    """Return the SHA-256 of ``path`` when it matches the pin and the ZIP is intact."""
    file_path = Path(path)
    expected = _normalize_sha256(expected_sha256)
    actual = _sha256_file(file_path)
    if not hmac.compare_digest(actual, expected):
        raise DigestMismatchError(file_path, expected, actual)
    try:
        with zipfile.ZipFile(file_path, "r", allowZip64=True) as archive:
            bad_member = archive.testzip()
    except zipfile.BadZipFile as exc:
        raise ArchiveIntegrityError(file_path, None, "not a ZIP archive") from exc
    if bad_member is not None:
        raise ArchiveIntegrityError(
            file_path,
            bad_member,
            "ZIP member failed CRC check",
        )
    return actual

def _reject_mismatched_cache(path: Path, expected: str) -> None:
    if not path.is_file():
        raise PinnedArtifactConflictError(path, "path exists and is not a regular file")
    try:
        verify(path, expected)
    except SourceIntegrityError as exc:
        raise PinnedArtifactConflictError(path, exc) from exc

def _assert_response_https(url: object) -> None:
    scheme = getattr(url, "scheme", "")
    userinfo = getattr(url, "userinfo", "")
    if scheme != "https" or userinfo:
        raise DownloadError(f"refusing non-HTTPS URL {url}")

def _write_response(client: object, url: str, handle: BinaryIO) -> None:
    stream = getattr(client, "stream")
    with stream("GET", url, follow_redirects=True) as response:
        for hop in (*response.history, response):
            _assert_response_https(hop.url)
        if response.status_code != 200:
            response.raise_for_status()
            raise DownloadError(
                f"expected HTTP 200 from {url}, got {response.status_code}"
            )
        for chunk in response.iter_bytes(chunk_size=_CHUNK_SIZE):
            if chunk:
                handle.write(chunk)

def _fetch_verified(url: str, temporary: Path, expected: str) -> str:
    import httpx

    timeout = httpx.Timeout(connect=30.0, read=180.0, write=60.0, pool=30.0)
    headers = {
        "Accept": "application/zip, application/octet-stream, */*",
        "Accept-Encoding": "identity",
        "User-Agent": _USER_AGENT,
    }

    def refuse_insecure(request: httpx.Request) -> None:
        _assert_response_https(request.url)

    last_error: BaseException | None = None
    with httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        max_redirects=5,
        verify=True,
        http1=True,
        http2=False,
        trust_env=True,
        headers=headers,
        event_hooks={"request": [refuse_insecure]},
    ) as client:
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                with temporary.open("wb") as handle:
                    _write_response(client, url, handle)
                    handle.flush()
                    os.fsync(handle.fileno())
                return verify(temporary, expected)
            except DownloadError:
                raise
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                if status not in _RETRYABLE_STATUS:
                    raise DownloadError(
                        f"HTTP {status} while downloading {url}"
                    ) from exc
                last_error = exc
            except (httpx.InvalidURL, httpx.TooManyRedirects, httpx.UnsupportedProtocol) as exc:
                raise DownloadError(f"could not request {url}: {exc}") from exc
            except httpx.RequestError as exc:
                last_error = exc
            except SourceIntegrityError as exc:
                last_error = exc
            if attempt >= _MAX_ATTEMPTS:
                break
            delay = float(min(2 ** (attempt - 1), 8)) + random.random()
            logger.warning(
                "attempt %s/%s to download %s failed: %s; retrying in %.2fs",
                attempt,
                _MAX_ATTEMPTS,
                url,
                last_error,
                delay,
            )
            time.sleep(delay)
    if isinstance(last_error, SourceIntegrityError):
        raise last_error
    raise DownloadError(
        f"failed to download {url} after {_MAX_ATTEMPTS} attempts"
    ) from last_error

def _publish(temporary: Path, destination: Path, expected: str) -> Path:
    if os.path.lexists(destination):
        _reject_mismatched_cache(destination, expected)
        return destination
    os.replace(temporary, destination)
    return destination

def download(code: str, raw_dir: str | Path) -> Path:
    """Return the pinned archive for ``code`` inside ``raw_dir``.

    An existing file is returned when ``verify`` accepts it. When it does not
    match the pin, ``PinnedArtifactConflictError`` is raised and the file is
    not replaced. A download writes only through a unique temporary sibling
    and is renamed into the pinned filename after SHA-256 and ZIP checks.
    """
    try:
        spec = SOURCES[code]
    except KeyError:
        raise UnknownSourceError(code, tuple(sorted(SOURCES))) from None
    url = spec["url"]
    expected = spec["sha256"]
    filename = spec["filename"]
    _require_https_url(url)
    _require_plain_filename(filename)
    _normalize_sha256(expected)

    directory = Path(raw_dir)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / filename
    if os.path.lexists(destination):
        _reject_mismatched_cache(destination, expected)
        logger.info("reusing pinned cache %s", destination)
        return destination

    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{code}.",
        suffix=".partial",
        dir=directory,
    )
    os.close(descriptor)
    temporary = Path(temp_name)
    try:
        _fetch_verified(url, temporary, expected)
        published = _publish(temporary, destination, expected)
        logger.info("published pinned archive %s", published)
        return published
    finally:
        if os.path.lexists(temporary):
            try:
                os.unlink(temporary)
            except OSError:
                logger.warning(
                    "could not remove temporary file %s",
                    temporary,
                    exc_info=True,
                )

def _validate_manifest(sources: dict[str, SourceSpec]) -> None:
    expected = {
        "sr": {
            "version": "2018-04",
            "filename": "FoodData_Central_sr_legacy_food_csv_2018-04.zip",
            "sha256": "b80817294b8850530aaedf2e515c02593b1824f763a0ff356e5c2081643e6fd0",
            "url": _FDC_DATASET_ROOT + "FoodData_Central_sr_legacy_food_csv_2018-04.zip",
        },
        "foundation": {
            "version": "2026-10-29",
            "filename": "FoodData_Central_foundation_food_json_2026-10-29.zip",
            "sha256": "dd414cc9f1a132626bad354ef6655972c78b44aff14f16114dc899708663c579",
            "url": (
                _FDC_DATASET_ROOT
                + "FoodData_Central_foundation_food_json_2026-10-29.zip"
            ),
        },
        "tfda": {
            "version": "2026-12-04",
            "filename": "TFDA_8543_2026-12-04.zip",
            "sha256": "9aeb0cdbefad3f82be9b4089f044c8d0bc087a6b7453ba96832d126ff6ea3aa1",
            "url": _TFDA_EXPORT_URL,
        },
    }
    if set(sources) != set(expected):
        raise ValueError("SOURCES must contain exactly sr, foundation, and tfda")
    for code, pin in expected.items():
        spec = sources[code]
        missing = [field for field in _FIELDS if field not in spec]
        if missing:
            raise ValueError(f"{code} is missing {', '.join(missing)}")
        for field in _FIELDS:
            value = spec[field]
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"{code}.{field} must be a non-blank string")
        for field, value in pin.items():
            if spec[field] != value:
                raise ValueError(f"{code}.{field} does not match the acceptance pin")
        if spec["sha256"] != _normalize_sha256(spec["sha256"]):
            raise ValueError(f"{code}.sha256 must be lowercase hexadecimal")
        _require_https_url(spec["url"])
        _require_https_url(spec["homepage"])
        _require_plain_filename(spec["filename"])
        if code in {"sr", "foundation"} and spec["url"] != _FDC_DATASET_ROOT + spec["filename"]:
            raise ValueError(f"{code} URL must be the official FDC dataset URL")
        if code == "tfda" and spec["url"] != _TFDA_EXPORT_URL:
            raise ValueError("tfda URL must be the official open-data export")

_validate_manifest(SOURCES)
