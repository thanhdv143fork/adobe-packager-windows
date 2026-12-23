"""
This is the Adobe Offline Package downloader for Windows.

Download package only! (except acrobat pro) Installer not included

Based on https://github.com/Drovosek01/adobe-packager

Interactive CLI front-end; the download logic lives in core/.
"""

import os
import argparse
import sys

try:
    import requests  # noqa: F401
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

from core import products as P
from core.catalog import (Context, PLATFORMS, app_products, downloadable_versions,
                          get_last_version, get_products, os_ui_language)
from core.common import PackagerError, TqdmReporter

SCRIPT_NAME = "Adobe CC Packages Downloader For Windows"
VERSION_STR = "1.3.0"
CODE_QUALITY = "Really_AWFUL"

reporter = TqdmReporter()


def show_info(name: str, version: str, pad: int, bdr: str) -> None:
    """Show script information"""
    tl = len(name) + (pad * 2)
    print(bdr * tl)
    print(bdr + name.center(tl - 2) + bdr)
    print(version.center(tl, bdr))


def get_arguments() -> argparse.Namespace:
    """Get command-line parameters"""
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "-l", "--installLanguage", help="Language code (eg. en_US). For more than one language us comma to separate languages", action="store"
    )
    parser.add_argument(
        "-o", "--osLanguage", help="OS Language code (eg. en_US)", action="store"
    )
    parser.add_argument(
        "-p", "--appPlatform", help="Application platform (eg. win64)", action="store"
    )
    parser.add_argument(
        "-s",
        "--sapCode",
        help="SAP code for desired product (eg. PHSP). For batch download use comma to separate products",
        action="store",
    )
    parser.add_argument(
        "-v",
        "--version",
        help="Version of desired product (eg. 21.0.3)",
        action="store",
    )
    parser.add_argument(
        "-d",
        "--destination",
        help="Directory to download installation files to",
        action="store",
    )
    parser.add_argument(
        "-u",
        "--urlVersion",
        help="Get app info from v4/v5/v6 url (eg. v6)",
        action="store",
    )
    parser.add_argument(
        "-A",
        "--Auth",
        help="Add a bearer_token to to authenticate your account, e.g. downloading Xd",
        action="store",
    )
    parser.add_argument(
        "-n",
        "--noRepeatPrompt",
        help="Don't prompt for additional downloads",
        action="store_true",
    )
    parser.add_argument(
        "-i",
        "--productIcons",
        help="Get app icons",
        action="store_true",
    )
    parser.add_argument(
        "-x",
        "--skipExisting",
        help="Skip existing files, e.g. resuming failed downloads",
        action="store_true",
    )
    return parser.parse_args()


def questiony(question: str) -> bool:
    """Question prompt default Y."""
    reply = None
    while reply not in ("", "y", "n"):
        reply = input(f"{question} (Y/n): ").lower()
    return reply in ("", "y")


def set_url_version(args: argparse.Namespace) -> str:
    """Set url version for downloading ffc.xml"""
    urlVersion = None
    acceptVers = ["v4", "v5", "v6", "4", "5", "6"]

    if args.urlVersion:
        if args.urlVersion.lower() in acceptVers:
            urlVersion = args.urlVersion[-1]
            print(f"\nUsing provided url version: {urlVersion}")
        else:
            print(
                f'Invalid argument "{args.urlVersion}" for URL version! Please select from version list below\n'
            )
            urlVersion = None

    while not urlVersion:
        versions = {
            "v4": "URL version 4",
            "v5": "URL version 5",
            "v6": "URL version 6",
        }
        print("Available URL versions")
        for p, v in versions.items():
            print("[{}]{}{}".format(p, (12 - len(p)) * " ", v))

        usrInput = (
            input(
                "\nPlease enter the URL version(v4/v5/v6), or nothing for v6: "
            )
            or "v6"
        )
        if usrInput in acceptVers:
            urlVersion = usrInput[-1]
        else:
            print(f"Invalid URL version: {usrInput}")

    return urlVersion


def set_app_platform(args: argparse.Namespace) -> str:
    """Set application platform"""
    appPlatform = None
    if args.appPlatform:
        if args.appPlatform in PLATFORMS:
            appPlatform = args.appPlatform
            print(f"\nUsing provided windows platform: {appPlatform}")
        else:
            print(
                f"Invalid windows platform [{args.appPlatform}]! Please select form list below\n"
            )
            appPlatform = None

    while not appPlatform:
        print("Available Platforms")
        for p, v in PLATFORMS.items():
            print("[{}]{}{}".format(p, (12 - len(p)) * " ", v))

        val = (
            input(
                "\nPlease enter application platform (eg win32), or nothing for win64: "
            )
            or "win64"
        )
        if val in PLATFORMS:
            appPlatform = val
        else:
            print(f"Invalid platform: {val}\n")

    return appPlatform


def set_config() -> tuple[dict, Context]:
    """Set configuration data from arguments"""
    args = get_arguments()

    reqUrlVer = set_url_version(args)
    reqAppPlatform = set_app_platform(args)
    print(
        f"\nPrepare to download {reqAppPlatform} products form url version {reqUrlVer}")

    # destination dir
    if args.destination:
        print(f"\nUsing provided destination: {args.destination}")
        dest = args.destination
    else:
        dest = os.getcwd()

    # create products directory
    prodDir = os.path.join(dest, "products")
    os.makedirs(prodDir, exist_ok=True)

    ctx = Context(product_dir=prodDir, url_ver=reqUrlVer, platform=reqAppPlatform,
                  skip_existing=args.skipExisting, icons=args.productIcons, auth=args.Auth)

    print(
        f"\nSet windows version to {ctx.os_version}. You may not install or run products on Windows version below: {ctx.os_version}!")

    print(f"\nDownloaded files will be saved in: {prodDir}")

    cfg = {
        "noRepeat": args.noRepeatPrompt,
        "osLang": args.osLanguage,
        "reqLang": args.installLanguage,
        "toDown": args.sapCode,
        "reqVer": args.version,
    }
    return cfg, ctx


def select_product(allProducts: dict) -> str:
    """Select a product to down"""
    selectedProduct = None
    while selectedProduct is None:
        show_avail_products(allProducts)
        val = input(
            "\nPlease enter SAP Code for desired product: "
        ).upper()
        if allProducts.get(val):
            selectedProduct = val
        else:
            v = val or "empty"
            print(
                f"[{v}] is not available! Please use a value from the list below."
            )
    return selectedProduct


def show_avail_products(allProducts: dict) -> None:
    """Show available products list"""
    print("\n" + ("-" * 40))
    print("Available products and codes")
    print("-" * 40)
    for s, d in app_products(allProducts).items():
        print("[{}]{}{}".format(s, (10 - len(s)) * " ", d))


def download_list(allProducts: dict) -> list[str]:
    """Create products to download list"""
    codeList = []
    toDown = cfg["toDown"]
    # for batch download
    if toDown:
        toDown = toDown.upper().split(',')
        for prodToDown in toDown:
            if prodToDown in allProducts:
                print(f"\nAdd {prodToDown} to download list")
                codeList.append(prodToDown)

            else:
                print(f"\n{prodToDown} is not available!\n")
                answer = None
                while answer is None:
                    answer = input("Are you want to continue? (y/n): ")
                    if answer.lower() in ["y", "yes"]:
                        answer = select_product(allProducts)
                        # for duplicate entry
                        while answer in codeList:
                            print(
                                f"\nAdd [{answer}] already exist in download list")
                            answer = input(
                                "\nPlease enter the SAP Code of the desired product from the list above: "
                            ).upper()
                        else:
                            print(f"\nAdd [{answer}] to download list")
                            codeList.append(answer)
                    elif answer.lower() in ["n", "no"]:
                        print("\nBye!")
                        sys.exit()
                    else:
                        print("\nPlease enter yes or no!")
                        answer = None

    else:
        toDown = select_product(allProducts)
        codeList.append(toDown)

    return codeList


def select_app_version(product: dict, batch: bool) -> dict:
    """Select version for product"""
    availVer = product["versions"]
    version = None
    if batch:
        version = get_last_version(availVer)
    elif cfg["reqVer"]:
        reqVersion = cfg["reqVer"]
        if availVer.get(reqVersion):
            print(f"\nUsing provided version: {reqVersion}")
            version = reqVersion
        else:
            print(f"\nProvided version not found: {reqVersion}")

    if not version:
        lastVersion = None
        print("\nAvailable versions list")
        for v in reversed(downloadable_versions(product)):
            print(
                "{} for {} - {}".format(
                    product["displayName"], v["appPlatform"], v["productVersion"]
                )
            )
            lastVersion = v["productVersion"]

        while version is None:
            val = (
                input(
                    f"\nPlease enter the desired version. Nothing for [{lastVersion}]:"
                )
                or lastVersion
            )
            if availVer.get(val):
                version = val
            else:
                print(
                    f"{val} is not a valid version. Please use a value from the list above."
                )

    print(
        "\nPrepare to download Adobe {}, version {}".format(
            product["displayName"], version
        )
    )

    return availVer[version]


def select_language(appLangs: list, defLang: str) -> str:
    """Select language for product"""
    print("\nAvailable languages: {}".format(", ".join(appLangs)))
    selLang = None
    while selLang is None:
        val = (
            input(
                f"\nPlease enter the desired install language, or nothing for [{defLang}]: "
            )
            or defLang
        )
        if len(val) == 5:
            val = val[0:2].lower() + val[2] + val[3:5].upper()

        if val in appLangs:
            selLang = val
        else:
            print(
                f"{val} is not available. Please use a value from the list above."
            )

    if selLang.lower() == "all":
        selLang = "mul"

    return selLang


def install_language(appLangs: list[str]) -> list[str]:
    """Set language for product"""
    appLangs = list(appLangs)
    if "mul" in appLangs:
        appLangs[appLangs.index("mul")] = "all"
    else:
        if "all" not in appLangs:
            appLangs.append("all")
    appLangs.sort()

    osLang = cfg["osLang"] or os_ui_language()

    # if os language in supported languages
    defLang = "all"
    if osLang in appLangs:
        defLang = osLang

    installLanguage = []
    if cfg["reqLang"]:
        # all means all
        if "all" in cfg["reqLang"]:
            cfg["reqLang"] = "all"

        reqLangs = cfg["reqLang"].split(",")
        for l in reqLangs:
            if l in appLangs:
                print(f"\nAdding provided language: {l}")
                installLanguage.append(l)
            else:
                print(f"\nProvided language not available: {l}")
                if len(appLangs) == 1:
                    print(
                        f"\nSet language to available language {appLangs[0]}")
                    installLanguage = appLangs
                    break

                if questiony("\nDo you want to select another language?"):
                    newLang = select_language(appLangs, defLang)
                    # all (mul) means all languages
                    if newLang == "mul" or newLang == "all":
                        installLanguage = ["all"]
                        break

                    while newLang in installLanguage:
                        print(f"\n{newLang} already exist in your list!")
                        newLang = select_language(appLangs, defLang)

                    installLanguage.append(newLang)

        if installLanguage == []:
            if questiony("\nNo language selected. Do you want to quit?"):
                sys.exit("Bye!")

    else:
        installLanguage = [select_language(appLangs, defLang)]

    return installLanguage


def product_download(prodInfo: dict, allProducts: dict, reqLang: list, seen: set) -> None:
    """Download product and dependency packages (shared dependencies only once per run)"""
    units = P.resolve(ctx, allProducts, prodInfo, reqLang, reporter, seen=seen)
    P.download_units(ctx, units, {prodInfo["sapCode"]: reqLang}, reporter)


def download_acrobat(prodInfo, toDown):
    """Download acrobat installer or updates"""
    print("\nDownloading manifest.xml ...")
    assets = P.acrobat_assets(ctx, prodInfo)
    full = next((str(n) for n, a in enumerate(assets, 1) if a["baseVersion"] is None), None)

    # select product to download
    selectedCode = full if len(toDown) > 1 else None

    while selectedCode is None:
        print("\nAvailable downloads\n")
        for n, p in enumerate(assets, 1):
            pad = (35 - len(p["assetName"])) * " "
            if p["baseVersion"] is None:
                print(f"{n}. {p['assetName']}{pad} Full Installer")
            else:
                print(f"{n}. {p['assetName']}{pad} Update package for version {p['baseVersion']}")

        val = input(
            "\nPlease enter the number from the list above or full installer: "
        ) or full

        if val and val.isdigit() and 1 <= int(val) <= len(assets):
            selectedCode = val
        elif not val:
            print("No product selected! Please use a value from the list above.")
        else:
            print(f"{val} is not available! Please check your input.")

    print("\nDownloading Adobe Acrobat v. {} for {}...".format(
        prodInfo["productVersion"], prodInfo["appPlatform"]))

    P.download_acrobat(ctx, assets[int(selectedCode) - 1], reporter)


def run_ccdl(allProducts: dict) -> None:
    """Run Main execution."""
    toDown = download_list(allProducts)
    seen = set()

    for sapCode in toDown:
        product = allProducts.get(sapCode)

        # batch download picks the latest version
        prodInfo = select_app_version(product, len(toDown) > 1)

        # language select
        installLanguage = install_language(prodInfo["supportedLanguages"])

        if ctx.icons and prodInfo["productIcons"]:
            print("\nDownloading product icons...\n")
            P.download_icons(ctx, prodInfo, reporter)

        # download by manifest url
        if sapCode == "APRO":
            download_acrobat(prodInfo, toDown)
            continue

        product_download(prodInfo, allProducts, installLanguage, seen)


if __name__ == "__main__":
    show_info(SCRIPT_NAME, VERSION_STR, 6, "=")

    try:
        # get and set configuration
        cfg, ctx = set_config()

        # get available products
        print("\nDownloading all available products...")
        allProducts = get_products(ctx, reporter)

        while True:
            # run main program
            run_ccdl(allProducts)

            # reset download list
            cfg["toDown"] = None

            if cfg["noRepeat"] or not questiony(
                "\nDo you want to download another package"
            ):
                print("Bye!")
                break

    except KeyboardInterrupt:
        print("\nTerminated by user")
        sys.exit()
    except PackagerError as e:
        sys.exit(f"\n{e}")
