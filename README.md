# Adobe Packager for Windows

Download Adobe Creative Cloud apps for offline use and turn them into an installer built on Adobe's own `Set-up.exe`.

There are two ways to use it:

- **GUI app** (recommended): pick products, click Start, get a ready-to-run installer.
- **Command-line scripts**: the original `ccdl-win.py` / `build_installer.py` / `gen-suite.py` workflow.

## GUI

### Get it

**Portable app (no Python needed):** download `AdobePackager-*.zip` from [Releases](../../releases), extract it and run `AdobePackager.exe`. Keep the whole folder together; the exe needs the `_internal` folder next to it.

**From source:**

```
pip install -r requirements.txt
python gui.py
```

Requires Windows 10 or later.

### Use it

1. **Products**: tick the apps you want, choose a version for each and the install language (several: `en_US,fr_FR`, or `all`). The platform (win64 / winarm64 / win32) is next to the Reload button.
2. **Installer**: the defaults work for most people.
   - **Set-up.exe** is chosen automatically: the newest bundled version for which Adobe still hosts the Creative Cloud (ACCC) packages. You can also browse to your own `Set-up.exe`.
   - **Type**: one product creates `products/Driver.xml`; several products create a suite installer (`products/SuiteInfo.xml`).
   - Turn off **Create an installer** to only download products.
3. **Build**: choose where to save and click **Start**. When it finishes, the folder contains:

   ```
   Set-up.exe
   packages\     Creative Cloud packages
   products\     the downloaded apps + Driver.xml or SuiteInfo.xml
   resources\    installer UI files and AdobePIM.dll
   ```

   Run `Set-up.exe` to install. Copy the whole folder to install on other PCs.

Notes:

- **Cancel and resume**: press Cancel any time, then Start again. Finished files are kept and partial files continue where they stopped (keep **Resume downloads** on).
- **Acrobat** has its own installer; it is saved to `products\APRO`.
- **CC Library (LIBS)** and **Adobe Fonts (KFNT)** are listed as components (download only).
- **Advanced options**: catalog version (v4/v5/v6), a bearer token for apps that need sign-in (e.g. Xd), an ACCC version override and product icons.
- The ACCC zip (~335 MB) is cached in `%LOCALAPPDATA%\AdobePackager\cache` so it is not part of the installer folder.

## Command line

Install the dependencies first: `pip install -r requirements.txt`.

### 1. Download products: `ccdl-win.py`

```
python ccdl-win.py -h
python ccdl-win.py -u 6 -l All -x
python ccdl-win.py -u 6 -l en_US -p win64 -x
python ccdl-win.py -u 6 -l en_US -p win64 -s phsp,idsn,ilst -x       # batch (latest versions)
python ccdl-win.py -u 6 -l en_US,fr_FR -p win64 -s phsp,idsn,ilst -x # several languages
```

| Option | Meaning |
| --- | --- |
| `-l`, `--installLanguage` | Language code (e.g. `en_US`), comma-separated for several, or `All` |
| `-o`, `--osLanguage` | OS language code used as the default (e.g. `en_US`) |
| `-p`, `--appPlatform` | Application platform: `win32`, `win64`, `winarm64` |
| `-s`, `--sapCode` | SAP code of the product (e.g. `PHSP`); comma-separated for batch download |
| `-v`, `--version` | Product version (e.g. `21.0.3`) |
| `-d`, `--destination` | Folder to download into (default: current folder) |
| `-u`, `--urlVersion` | Catalog version: `v4`, `v5` or `v6` |
| `-A`, `--Auth` | Bearer token to authenticate your account, e.g. for Xd |
| `-n`, `--noRepeatPrompt` | Don't ask to download another product |
| `-i`, `--productIcons` | Also download app icons |
| `-x`, `--skipExisting` | Skip finished files and resume partial ones |

Products are saved to `products\<SAP>` with a `products\<SAP>-Driver.xml` file for each app. Use SAP code `libs` for CC Library and `kfnt` for Adobe Fonts.

### 2. Build the installer

1. Extract one `Set-up.exe` from the bundled `Set-up_*.zip` / `.rar` archives into the working folder (v4 does not support Windows 10+).
2. Download the ACCC packages for that Set-up.exe version:

   ```
   python build_installer.py
   python build_installer.py -v 6.5.0.348   # use a specific ACCC version
   ```

   This creates the `packages` folder and `resources\AdobePIM.dll`. Its version must match `Set-up.exe`. Of the bundled setups, Adobe still hosts ACCC packages for 6.3.0.207 and 6.5.0.348; for older setups try `build_installer_lg.py`.
3. Rename one `products\<SAP>-Driver.xml` to `products\Driver.xml` (the product Set-up.exe will install).
4. Run `Set-up.exe`.

`acc_tmp\` holds the downloaded ACCC zip and can be deleted to reduce the installer size.

It's also possible to skip building the installer with this Minimal Prerequisites archive, which contains everything needed to install any package without the optional modules:
https://drive.google.com/file/d/1Quc2YgR85VO9_aTMo3HfvcsOXnlwSFid/view?usp=sharing

### Suite installer (several products in one)

Use `suite_installer\gen-suite.py` to generate `SuiteInfo.xml`; see [suite_installer/Readme.md](suite_installer/Readme.md).

## Development

```
python -m unittest discover -s tests   # tests
pip install pyinstaller
python build_exe.py                    # builds dist\AdobePackager\AdobePackager.exe
```

The download and packaging logic lives in `core/` and is shared by the GUI and the command-line scripts.

Based on [Drovosek01/adobe-packager](https://github.com/Drovosek01/adobe-packager).
