"""Shared helpers: HTTP session, headers, progress reporting, cancellation, file download."""

import os
import random
import string
import sys
import threading
import time
from urllib.parse import urlsplit

import requests

ADOBE_DL_HEADERS = {"User-Agent": "Creative Cloud"}

CHUNK_SIZE = 256 * 1024
TIMEOUT = (15, 60)  # connect, read


def app_root() -> str:
    """Folder holding bundled data (repo root, or PyInstaller's extraction dir)."""
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def adobe_req_headers(app_id: str = "accc-hdcore-desktop") -> dict:
    return {
        "X-Adobe-App-Id": app_id,
        "User-Agent": "Adobe Application Manager 2.0",
        "X-Api-Key": "CC_HD_ESD_1_0",
        "Cookie": "fg="
        + "".join(random.choice(string.ascii_uppercase + string.digits) for _ in range(26))
        + "======",
    }


class PackagerError(Exception):
    """A user-facing error (bad input, network failure, missing file...)."""


class Cancelled(PackagerError):
    def __init__(self):
        super().__init__("Cancelled by user")


class CancelToken:
    def __init__(self):
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise Cancelled()


class Reporter:
    """Progress/log sink. The default prints plain text; CLI and GUI override it."""

    def log(self, msg: str) -> None:
        print(msg)

    def warn(self, msg: str) -> None:
        """Something the user should notice (not an error)."""
        self.log(f"Warning: {msg}")

    def stage(self, text: str) -> None:
        """A new phase of the build started."""
        self.log(f"\n== {text}")

    def overall(self, done: int, total: int) -> None:
        """Overall bytes done / total for the whole build."""

    def file_start(self, name: str, total: int) -> None:
        pass

    def file_progress(self, done: int) -> None:
        """`done` = bytes received since the last call."""

    def file_end(self) -> None:
        pass


class TqdmReporter(Reporter):
    """Console reporter with tqdm progress bars (used by the CLI scripts)."""

    def __init__(self):
        self._bar = None

    def file_start(self, name, total):
        from tqdm.auto import tqdm
        self._bar = tqdm(total=total or None, unit="B", unit_scale=True, unit_divisor=1024)

    def file_progress(self, done):
        if self._bar:
            self._bar.update(done)

    def file_end(self):
        if self._bar:
            self._bar.close()
            self._bar = None


def req_headers(auth: str | None = None) -> dict:
    """Adobe request headers plus optional bearer token."""
    h = adobe_req_headers()
    if auth:
        h["Authorization"] = auth
    return h


def fetch_bytes(session: requests.Session, url: str, headers: dict | None = None,
                reporter: Reporter | None = None, cancel: CancelToken | None = None) -> bytes:
    """GET a small resource fully into memory."""
    reporter = reporter or Reporter()
    try:
        with session.get(url, stream=True, headers=headers, timeout=TIMEOUT) as r:
            r.raise_for_status()
            reporter.file_start(os.path.basename(url.split("?")[0]), int(r.headers.get("content-length", 0)))
            parts = []
            for chunk in r.iter_content(CHUNK_SIZE):
                if cancel:
                    cancel.check()
                parts.append(chunk)
                reporter.file_progress(len(chunk))
    except requests.RequestException as e:
        raise PackagerError(f"Cannot download {url}: {e}") from e
    finally:
        reporter.file_end()
    return b"".join(parts)


def url_filename(url: str) -> str:
    """File name part of a URL, without query string or fragment."""
    return os.path.basename(urlsplit(url).path)


class _Incomplete(Exception):
    pass


def download_file(session: requests.Session, url: str, dest_path: str, skip_existing: bool,
                  reporter: Reporter, cancel: CancelToken | None = None,
                  head_headers: dict | None = ADOBE_DL_HEADERS,
                  get_headers: dict | None = None, min_size: int = 0, retries: int = 3) -> int:
    """Download `url` to `dest_path` via a `.part` file. Returns the file size.

    With `skip_existing`, a complete file is skipped and a leftover `.part` is resumed
    (HTTP Range). Network errors are retried. Raises PackagerError on failure and
    Cancelled on cancel.
    """
    name = os.path.basename(dest_path)
    for attempt in range(1, retries + 1):
        try:
            return _download_once(session, url, dest_path, skip_existing or attempt > 1, reporter, cancel,
                                  head_headers, get_headers, min_size, report_resumed=attempt == 1)
        except (requests.RequestException, _Incomplete) as e:
            if attempt == retries:
                raise PackagerError(f"Cannot download {url}: {e}") from e
            reporter.log(f"{name}: {e} - retrying ({attempt}/{retries - 1})")
            for _ in range(attempt * 4):  # back off, but stay responsive to cancel
                if cancel:
                    cancel.check()
                time.sleep(0.5)
    raise AssertionError("unreachable")


def _download_once(session, url, dest_path, resume, reporter, cancel, head_headers, get_headers,
                   min_size, report_resumed) -> int:
    name = os.path.basename(dest_path)
    head = session.head(url, headers=head_headers, timeout=TIMEOUT, allow_redirects=True)
    head.raise_for_status()
    total = int(head.headers.get("content-length", 0))
    if total < min_size:
        raise PackagerError(f"Nothing found at {url}")

    if resume and os.path.isfile(dest_path) and os.path.getsize(dest_path) == total:
        reporter.log(f"{name}: already downloaded, skipping")
        reporter.file_start(name, total)
        reporter.file_progress(total)
        reporter.file_end()
        return total

    part = dest_path + ".part"
    start = os.path.getsize(part) if resume and total and os.path.isfile(part) else 0
    if start >= total:
        start = 0
    headers = dict(get_headers or {})
    if start:
        headers["Range"] = f"bytes={start}-"

    reporter.file_start(name, total)
    try:
        with session.get(url, stream=True, headers=headers, timeout=TIMEOUT) as r:
            r.raise_for_status()
            if start and r.status_code != 206:  # server ignored Range: start over
                start = 0
            if start:
                reporter.log(f"{name}: resuming at {start // 2**20} MB")
                if report_resumed:
                    reporter.file_progress(start)
            with open(part, "ab" if start else "wb") as f:
                for chunk in r.iter_content(CHUNK_SIZE):
                    if cancel:
                        cancel.check()
                    f.write(chunk)
                    reporter.file_progress(len(chunk))
    finally:
        reporter.file_end()

    if total and os.path.getsize(part) != total:
        raise _Incomplete(f"incomplete download ({os.path.getsize(part)}/{total} bytes)")
    os.replace(part, dest_path)
    return total
