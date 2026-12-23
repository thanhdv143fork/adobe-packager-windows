"""
This is the downloader for required packages for Adobe Setup.

v 1.3.0
Use shared core/ module

v 1.2.0
Change download type

v 1.1.0
Add support for Adobe CC 6.2.0.x

Download packages only!
"""

import os
import sys
import argparse

try:
    import requests
except ImportError:
    sys.exit(
        """You need requests module!
        install it from https://pypi.org/project/requests/
        or run: pip3 install requests."""
    )

try:
    import tqdm  # noqa: F401
except ImportError:
    sys.exit(
        """You need tqdm module!
        install it from https://pypi.org/project/tqdm/
        or run: pip3 install tqdm."""
    )

try:
    import pefile  # noqa: F401
except ImportError:
    sys.exit(
        """You need pefile module!
        install it from https://pypi.org/project/pefile/
        or run: pip3 install pefile."""
    )

from core.common import PackagerError, TqdmReporter
from core.setupexe import download_accc, read_pe_version

SCRIPT_NAME = "Adobe Creative Cloud package downloader"
VERSION_STR = "1.3.0"

CURR_PATH = os.getcwd()

ADOBE_SETUP_BIN = os.path.join(CURR_PATH, "Set-up.exe")


def show_info(name: str, version: str, pad: int, bdr: str) -> None:
    """Show script information"""
    tl = len(name) + (pad * 2)
    print(bdr * tl)
    print(bdr + name.center(tl - 2) + bdr)
    print(version.center(tl, bdr))


def get_version():
    version = args.setupVersion

    if version is None:
        if not os.path.exists(ADOBE_SETUP_BIN):
            sys.exit("File not found")
        version = read_pe_version(ADOBE_SETUP_BIN)

    return version


def accc_download():
    '''Download Adobe Creative Cloud package'''
    version = get_version()
    print(f"\nDownloading ACCC version: {version}")
    download_accc(requests.Session(), version, CURR_PATH, TqdmReporter(),
                  platform=args.platform or "win64")
    print("\nSuccessfully downloaded and extracted accc package data")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-v", "--setupVersion", help="Version for Set-up.exe", action="store"
    )
    parser.add_argument(
        "-p", "--platform", help="ACCC platform", action="store"
    )
    args = parser.parse_args()

    show_info(SCRIPT_NAME, VERSION_STR, 6, '=')

    try:
        accc_download()
    except PackagerError as e:
        sys.exit(f"\n{e}")
