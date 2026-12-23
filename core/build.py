"""One-shot build: download products, prepare Set-up.exe + ACCC, write Driver.xml / SuiteInfo.xml."""

import os
import shutil
from dataclasses import dataclass, field

import requests

from . import products as P
from . import setupexe as S
from .catalog import Context, language_choices
from .common import CancelToken, PackagerError, Reporter, app_root
from .suite import gen_suiteinfo


@dataclass
class Selection:
    sapCode: str
    version: str
    acrobatAsset: dict | None = None  # APRO only: an item from products.acrobat_assets()


@dataclass
class BuildOptions:
    out_dir: str
    selections: list[Selection]
    langs: list[str] = field(default_factory=lambda: ["all"])
    mode: str = "auto"              # auto | single | suite
    driver_sap: str | None = None   # single mode: product used as Driver.xml (default: first)
    suite_name: str = "Adobe Creative Cloud"
    suite_ver: str = "1.0"
    build_installer: bool = True    # extract Set-up.exe + download ACCC packages
    setup_path: str | None = None   # bundled archive (.zip/.rar) or an existing Set-up.exe
    accc_version: str | None = None  # override ACCC version (default: Set-up.exe version)
    cache_dir: str | None = None    # where the ACCC zip is kept (default: <out_dir>/acc_tmp)


class _ByteCounter(Reporter):
    """Forwards to the real reporter and adds overall byte progress."""

    def __init__(self, inner: Reporter, total: int):
        self.inner, self.total, self.done = inner, total, 0

    def log(self, msg):
        self.inner.log(msg)

    def warn(self, msg):
        self.inner.warn(msg)

    def stage(self, text):
        self.inner.stage(text)

    def file_start(self, name, total):
        self.inner.file_start(name, total)

    def file_progress(self, done):
        self.done += done
        self.inner.file_progress(done)
        self.inner.overall(self.done, max(self.total, self.done))

    def file_end(self):
        self.inner.file_end()


def effective_langs(requested: list[str], supported: list[str]) -> list[str]:
    """Requested languages this product supports; falls back to all languages."""
    if "all" in requested or "mul" in requested:
        return ["all"]
    choices = language_choices(supported)
    return [lg for lg in requested if lg in choices] or ["all"]


def _copy_tree(src: str, dst: str) -> None:
    if os.path.isdir(src):
        shutil.copytree(src, dst, dirs_exist_ok=True)


def run_build(opts: BuildOptions, ctx: Context, allProducts: dict, reporter: Reporter,
              cancel: CancelToken | None = None) -> str:
    """Run the whole pipeline. Returns a short summary. Raises PackagerError/Cancelled."""
    cancel = cancel or CancelToken()
    if not opts.selections:
        raise PackagerError("No product selected")

    ctx.product_dir = os.path.join(opts.out_dir, "products")
    os.makedirs(ctx.product_dir, exist_ok=True)

    # ---- 1. plan
    reporter.stage("Resolving packages")
    units, seen, langs_by_sap, acrobat = [], set(), {}, None
    for sel in opts.selections:
        cancel.check()
        prodInfo = allProducts[sel.sapCode]["versions"][sel.version]
        if sel.sapCode == "APRO":
            acrobat = sel.acrobatAsset or P.full_installer(P.acrobat_assets(ctx, prodInfo, cancel))
            continue
        langs = effective_langs(opts.langs, prodInfo["supportedLanguages"])
        if langs != opts.langs:
            reporter.log(f"[{sel.sapCode}] Using languages: {', '.join(langs)}")
        langs_by_sap[sel.sapCode] = langs
        units += P.resolve(ctx, allProducts, prodInfo, langs, reporter, cancel, seen)

    hd_apps = [u["sapCode"] for u in units if u["isApp"]]
    mode = opts.mode
    if mode == "auto":
        mode = "suite" if len(hd_apps) > 1 else "single"

    setup_exe = accc_ver = None
    accc_size = 0
    if opts.build_installer and hd_apps:
        if not opts.setup_path:
            raise PackagerError("No Set-up.exe selected")
        setup_exe = opts.setup_path
        need = max((u["appJson"].get("MinimumSupportedClientVersion", "0") for u in units if u["isApp"]),
                   key=S.version_tuple, default="0")
        have = S.read_pe_version(setup_exe) if setup_exe.lower().endswith(".exe") else S.archive_version(setup_exe)
        if have and S.version_tuple(have) < S.version_tuple(need):
            raise PackagerError(f"Selected products need Set-up.exe >= {need}, but {have} was selected")

        # check the Creative Cloud packages exist before downloading gigabytes of products
        accc_ver = opts.accc_version or have
        if not accc_ver:
            raise PackagerError(f"Cannot tell the version of {setup_exe}")
        try:
            h = ctx.session.head(S.accc_url(accc_ver, ctx.platform), headers=S.ADOBE_DL_HEADERS,
                                 timeout=S.TIMEOUT, allow_redirects=True)
            accc_size = int(h.headers.get("content-length", 0)) if h.ok else 0
        except requests.RequestException as e:
            raise PackagerError(f"Cannot reach Adobe to check Creative Cloud packages: {e}") from e
        if accc_size < 2048:
            raise PackagerError(f"Adobe has no Creative Cloud packages for version {accc_ver} "
                                f"({ctx.platform}). Choose another Set-up.exe or ACCC version.")

    total = (sum(size for u in units for _, size in u["urls"]) + (acrobat["assetSize"] if acrobat else 0)
             + accc_size)
    free = shutil.disk_usage(opts.out_dir).free
    if total > free:
        reporter.warn(f"This build needs about {total / 2**30:.1f} GB but only "
                      f"{free / 2**30:.1f} GB is free on the output drive.")
    counter = _ByteCounter(reporter, total)

    # ---- 2. download products
    reporter.stage(f"Downloading {total / 2**30:.2f} GB")
    P.download_units(ctx, units, langs_by_sap, counter, cancel)
    if ctx.icons:
        for sel in opts.selections:
            if sel.sapCode != "APRO":
                P.download_icons(ctx, allProducts[sel.sapCode]["versions"][sel.version], counter, cancel)
    if acrobat:
        reporter.log(f"Downloading Acrobat: {acrobat['assetName']}")
        P.download_acrobat(ctx, acrobat, counter, cancel)

    if not setup_exe:
        if acrobat and not hd_apps:
            return f"Acrobat installer saved to {os.path.join(ctx.product_dir, 'APRO')}"
        return f"Products downloaded to {ctx.product_dir}"

    # ---- 3. Set-up.exe + ACCC packages
    reporter.stage("Preparing Set-up.exe")
    target = os.path.join(opts.out_dir, "Set-up.exe")
    if setup_exe.lower().endswith(".exe"):
        if os.path.abspath(setup_exe) != os.path.abspath(target):
            shutil.copy2(setup_exe, target)
    else:
        S.extract_setup(setup_exe, opts.out_dir)
    reporter.log(f"Set-up.exe version {S.read_pe_version(target)}")
    S.download_accc(ctx.session, accc_ver, opts.out_dir, counter, cancel, platform=ctx.platform,
                    tmp_dir=opts.cache_dir, skip_existing=ctx.skip_existing)

    # ---- 4. installer resources + Driver.xml / SuiteInfo.xml
    reporter.stage("Writing installer files")
    root = app_root()
    res_dir = os.path.join(opts.out_dir, "resources")
    _copy_tree(os.path.join(root, "resources"), res_dir)

    driver = os.path.join(ctx.product_dir, "Driver.xml")
    suite_xml = os.path.join(ctx.product_dir, "SuiteInfo.xml")
    if mode == "suite":
        _copy_tree(os.path.join(root, "suite_installer", "resources"), res_dir)
        for sap in hd_apps:
            if not os.path.isfile(os.path.join(res_dir, "icons", f"{sap.lower()}32x32.png")):
                reporter.log(f"Note: no suite icon for {sap}; the installer will show a blank icon")
        path = gen_suiteinfo(ctx.product_dir, opts.suite_name, opts.suite_ver, "./products", reporter,
                             only=set(hd_apps))
        if os.path.isfile(driver):
            os.remove(driver)  # Set-up.exe would pick the single-product Driver.xml otherwise
        reporter.log(f"Created {path}")
    else:
        sap = opts.driver_sap if opts.driver_sap in hd_apps else hd_apps[0]
        shutil.copyfile(os.path.join(ctx.product_dir, f"{sap}-Driver.xml"), driver)
        if os.path.isfile(suite_xml):
            os.remove(suite_xml)
        reporter.log(f"Driver.xml -> {sap}")

    return f"Installer ready: run {target}"
