import os
import sys
import argparse

# use the shared core/ package from the repository root
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.common import PackagerError  # noqa: E402
from core.suite import gen_suiteinfo  # noqa: E402

prodsDir = "./products"

SCRIPT_NAME = "Suite Info xml generator"
VERSION_STR = "1.1.00"


def show_info(name: str, version: str, pad: int, bdr: str) -> None:
    """Show script information"""
    tl = len(name) + (pad * 2)
    print(bdr * tl)
    print(bdr + name.center(tl - 2) + bdr)
    print(version.center(tl, bdr))


if __name__ == "__main__":
    """Get command-line parameters"""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-d", "--prodsDir", help="Products directory", action="store"
    )
    parser.add_argument(
        "-n", "--suiteName", help="Name for suite", action="store"
    )
    parser.add_argument(
        "-v", "--suiteVer", help="Suite version number", action="store"
    )
    args = parser.parse_args()

    show_info(SCRIPT_NAME, VERSION_STR, 10, "=")

    suiteName = args.suiteName

    while suiteName is None:
        suiteName = (input("\nPlease enter a name for suite: ").strip() or "Adobe Creative Cloud")

    suiteVer = args.suiteVer
    while suiteVer is None:
        suiteVer = (input("\nPlease enter suite version: ").strip() or "1.0")

    prodsDir = args.prodsDir or prodsDir
    print(f"\nSuiteInfo.xml file will be save in {os.path.realpath(prodsDir)}")

    print("\nGenerating ...")
    try:
        xml_file = gen_suiteinfo(prodsDir, suiteName, suiteVer)
    except PackagerError as e:
        print(f"\n{e}")
        sys.exit("\nBye")
    print(f"\nSuccessfully generated: {os.path.realpath(xml_file)}\n")
