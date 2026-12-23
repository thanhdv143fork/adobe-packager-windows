"""
Build the GUI into a Windows app folder with PyInstaller.

    pip install -r requirements.txt pyinstaller
    python build_exe.py

Output: dist/AdobePackager/AdobePackager.exe (ship the whole AdobePackager folder).
"""

import glob
import os
import sys

import PyInstaller.__main__

ROOT = os.path.dirname(os.path.abspath(__file__))


def data(src: str, dest: str) -> list[str]:
    return ["--add-data", f"{os.path.join(ROOT, src)}{os.pathsep}{dest}"]


def main() -> None:
    args = [
        os.path.join(ROOT, "gui.py"),
        "--name", "AdobePackager",
        "--onedir",          # starts faster and trips antivirus less than --onefile
        "--windowed",
        "--noconfirm",
        "--clean",
        "--distpath", os.path.join(ROOT, "dist"),
        "--workpath", os.path.join(ROOT, "build"),
        "--specpath", os.path.join(ROOT, "build"),
        "--collect-data", "customtkinter",
    ]
    args += data("resources", "resources")
    args += data(os.path.join("suite_installer", "resources"), os.path.join("suite_installer", "resources"))

    setups = sorted(glob.glob(os.path.join(ROOT, "Set-up_*.zip")) + glob.glob(os.path.join(ROOT, "Set-up_*.rar")))
    if not setups:
        sys.exit("No Set-up_*.zip / Set-up_*.rar archives found next to build_exe.py")
    for s in setups:
        args += data(os.path.basename(s), ".")

    PyInstaller.__main__.run(args)
    print(f"\nDone: {os.path.join(ROOT, 'dist', 'AdobePackager', 'AdobePackager.exe')}")


if __name__ == "__main__":
    main()
