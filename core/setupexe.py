"""Set-up.exe handling: bundled archives, version detection, ACCC package download."""

import glob
import os
import re
import subprocess
import sys
import zipfile

import requests

from .common import (ADOBE_DL_HEADERS, TIMEOUT, Cancelled, CancelToken, PackagerError, Reporter,
                     app_root, download_file)

ACC_URL = "https://ccmdls.adobe.com/AdobeProducts/StandaloneBuilds/ACCC/ESD/{mainVer}/{buildVer}/{platform}/{fileName}"


def version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v))


def read_pe_version(path: str) -> str:
    """File version of a Windows executable, e.g. 6.5.0.348."""
    import pefile
    try:
        pe = pefile.PE(path, fast_load=True)
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        try:
            info = pe.VS_FIXEDFILEINFO[0]
        finally:
            pe.close()
    except (pefile.PEFormatError, AttributeError, IndexError, OSError) as e:
        raise PackagerError(f"Cannot read version of {path}: {e}") from e
    return "{}.{}.{}.{}".format(info.FileVersionMS >> 16, info.FileVersionMS & 0xFFFF,
                                info.FileVersionLS >> 16, info.FileVersionLS & 0xFFFF)


def archive_version(path: str) -> str | None:
    """Version encoded in a bundled archive name, e.g. Set-up_6-5-0-348.rar -> 6.5.0.348."""
    m = re.search(r"Set-up_v?(\d+)[.-](\d+)[.-](\d+)[.-](\d+)", os.path.basename(path))
    return ".".join(m.groups()) if m else None


def bundled_setups(root: str | None = None) -> list[dict]:
    """Set-up archives shipped with the project, newest first: [{version, path}]."""
    root = root or app_root()
    found = []
    for path in glob.glob(os.path.join(root, "Set-up_*.zip")) + glob.glob(os.path.join(root, "Set-up_*.rar")):
        v = archive_version(path)
        if v:
            found.append({"version": v, "path": path})
    return sorted(found, key=lambda s: version_tuple(s["version"]), reverse=True)


def extract_setup(archive: str, dest_dir: str) -> str:
    """Extract Set-up.exe from a bundled .zip/.rar into dest_dir. Returns its path."""
    os.makedirs(dest_dir, exist_ok=True)
    target = os.path.join(dest_dir, "Set-up.exe")
    if archive.lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            with z.open("Set-up.exe") as src, open(target, "wb") as dst:
                dst.write(src.read())
    else:
        # Windows 10+ ships bsdtar (libarchive), which reads RAR archives.
        tar = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe")
        try:
            res = subprocess.run([tar, "-xf", archive, "-C", dest_dir, "Set-up.exe"],
                                 capture_output=True, text=True,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as e:
            raise PackagerError(f"Cannot extract {archive}: Windows tar.exe is not available ({e}). "
                                "Extract Set-up.exe manually and browse to it.") from e
        if res.returncode != 0:
            raise PackagerError(f"Cannot extract {archive}: {res.stderr.strip()}")
    return target


def accc_url(version: str, platform: str = "win64") -> str:
    if not re.fullmatch(r"\d+\.\d+\.\d+\.\d+", version or ""):
        raise PackagerError(f"Invalid ACCC version {version!r}: expected 4 numbers, e.g. 6.5.0.348")
    v = version.split(".", 3)
    return ACC_URL.format(mainVer=".".join(v[:3]), buildVer=v[3], platform=platform,
                          fileName=f"ACCCx{version.replace('.', '_')}.zip")


def accc_available(session, version: str, platform: str = "win64") -> bool:
    """True when Adobe still hosts the ACCC package zip for this Set-up version."""
    try:
        r = session.head(accc_url(version, platform), headers=ADOBE_DL_HEADERS,
                         timeout=TIMEOUT, allow_redirects=True)
        return r.ok and int(r.headers.get("content-length", 0)) >= 2048
    except (requests.RequestException, ValueError, PackagerError):
        return False


def evaluate_setups(session, setups: list[dict], platform: str = "win64",
                    min_client: str | None = None) -> list[dict]:
    """Annotate each setup with `ok` and a `reason` when it cannot be used."""
    winMajor = sys.getwindowsversion().major
    result = []
    for s in setups:
        s = dict(s)
        s["ok"], s["reason"] = True, ""
        if winMajor >= 10 and s["version"].startswith("4."):
            s["ok"], s["reason"] = False, "v4 does not support Windows 10+"
        elif min_client and version_tuple(s["version"]) < version_tuple(min_client):
            s["ok"], s["reason"] = False, f"products need Set-up >= {min_client}"
        elif not accc_available(session, s["version"], platform):
            s["ok"], s["reason"] = False, "ACCC packages no longer on Adobe CDN"
        result.append(s)
    return result


def pick_setup(evaluated: list[dict]) -> dict | None:
    """Newest usable setup."""
    usable = [s for s in evaluated if s["ok"]]
    return max(usable, key=lambda s: version_tuple(s["version"])) if usable else None


def download_accc(session, version: str, out_dir: str, reporter: Reporter,
                  cancel: CancelToken | None = None, platform: str = "win64",
                  tmp_dir: str | None = None, skip_existing: bool = True) -> None:
    """Download ACCC zip and extract packages/ and resources/AdobePIM.dll into out_dir."""
    url = accc_url(version, platform)
    tmp_dir = tmp_dir or os.path.join(out_dir, "acc_tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    zipPath = os.path.join(tmp_dir, os.path.basename(url))

    reporter.log(f"Downloading ACCC packages for Set-up {version}...")
    try:
        download_file(session, url, zipPath, skip_existing, reporter, cancel,
                      head_headers=ADOBE_DL_HEADERS, get_headers=ADOBE_DL_HEADERS, min_size=2048)
    except Cancelled:
        raise
    except PackagerError as e:
        raise PackagerError(f"No ACCC packages found for version {version}. Try another version. ({e})") from e

    reporter.log("Extracting ACCC packages...")
    with zipfile.ZipFile(zipPath) as zr:
        for f in zr.infolist():
            if f.filename.startswith("packages") or f.filename.startswith("resources/AdobePIM.dll"):
                if cancel:
                    cancel.check()
                zr.extract(f, out_dir)
