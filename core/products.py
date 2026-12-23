"""Product package resolution (Application.json, filters, Driver.xml) and download."""

import json
import operator
import os
import re
from xml.etree import ElementTree as ET

from .catalog import Context
from .common import CancelToken, PackagerError, Reporter, download_file, fetch_bytes, url_filename

ADOBE_APPLICATION_JSON_URL = "https://cdn-ffc.oobesaas.adobe.com/core/v3/applications"


# ---------------------------------------------------------------- filters

def language_filter(pkgJson, language: list[str]):
    """Strip out data for languages that were not requested."""
    if "mul" in language or "all" in language:
        return pkgJson

    if isinstance(pkgJson, dict):
        return {
            k: ([lc for lc in v if lc["locale"] in language or lc["locale"] == "mul"]
                if k == "Language" and v else language_filter(v, language))
            for k, v in pkgJson.items()
        }

    if isinstance(pkgJson, list):
        return [language_filter(v, language) for v in pkgJson]

    return pkgJson


def do_test(cond: str, key) -> bool:
    """Test one condition string, e.g. `[OSVersion] >= 10.0`."""
    for sym, opt in (("==", operator.eq), ("!=", operator.ne), ("<=", operator.le),
                     (">=", operator.ge), (">", operator.gt), ("<", operator.lt)):
        if sym in cond:
            val = cond.split(sym)
            break
    else:
        return True

    cmp = val[1].strip()

    if "OSVersion" in val[0]:
        # compare as version numbers: 10.0.26100 >= 6.1
        def nums(v):
            return [int(x) for x in re.findall(r"\d+", v)]
        k, c = nums(key), nums(cmp)
        width = max(len(k), len(c))
        return opt(tuple(k + [0] * (width - len(k))), tuple(c + [0] * (width - len(c))))

    if isinstance(key, list):
        return cmp in key

    return opt(key, cmp)


def test_and(conds: str, osProc: str, osver: str, langs: list[str]) -> bool:
    for c in conds.split("&&"):
        if "OSProcessorFamily" in c and do_test(c, osProc) is not True:
            return False
        if "OSVersion" in c and do_test(c, osver) is not True:
            return False
        if "installLanguage" in c:
            if "all" in langs:
                return True
            if do_test(c, langs) is not True:
                return False
    return True


def test_or(conds: str, osProc: str, osver: str, langs: list[str]) -> bool:
    for c in conds.split("||"):
        if "OSProcessorFamily" in c and do_test(c, osProc) is True:
            return True
        if "OSVersion" in c and do_test(c, osver) is True:
            return True
        if "installLanguage" in c:
            if "all" in langs:
                return True
            if do_test(c, langs) is True:
                return True
    return False


def condition_filter(pkgJson: dict, langs: list[str], platform: str, osver: str) -> dict:
    """Keep only packages whose Condition matches this OS/platform/languages."""
    osProc = "32-bit" if platform == "win32" else "64-bit"

    newPkgs = []
    for pkg in pkgJson["Packages"]["Package"]:
        if "Condition" in pkg:
            conds = pkg["Condition"]
            test = test_or if "||" in conds else test_and
            if test(conds, osProc, osver, langs):
                newPkgs.append(pkg)

        # premiere pro/media encoder
        elif "-esl_lp_" in pkg["PackageName"]:
            if "all" in langs or "mul" in langs:
                newPkgs.append(pkg)
            else:
                _, pproLang = pkg["PackageName"].split("-")
                pproLang = pproLang.replace("esl_lp_", "")
                for lg in langs:
                    main = lg.split("_")[0]
                    if main == pproLang:
                        newPkgs.append(pkg)
                    # for china languages
                    if main == "zh" and pproLang in ("cmn", "yue"):
                        newPkgs.append(pkg)
        else:
            newPkgs.append(pkg)

    pkgJson["Packages"]["Package"] = newPkgs
    return pkgJson


def module_filter(pkgJson: dict) -> dict:
    """Rebuild module list for the remaining packages."""
    if "Modules" in pkgJson:
        names = [p["PackageName"] for p in pkgJson["Packages"]["Package"]]
        newModules = []
        for module in pkgJson["Modules"]["Module"]:
            for ref in module["ReferencePackages"]["ReferencePackage"]:
                if ref in names:
                    newModules.append(module)
        pkgJson["Modules"]["Module"] = newModules
    return pkgJson


def package_filter(pkgJson: dict, langs: list[str], ctx: Context) -> dict:
    pkgJson = language_filter(pkgJson, langs)
    pkgJson = condition_filter(pkgJson, langs, ctx.platform, ctx.os_version)
    return module_filter(pkgJson)


# ---------------------------------------------------------------- Driver.xml

def _xml_langs_list(langRoot, langList):
    for lg in langList:
        if isinstance(lg, dict):
            lg = lg["locale"]
        child = ET.Element("Language")
        child.set("locale", lg)
        langRoot.append(child)


def _add_children(parent, values: dict):
    for key, val in values.items():
        child = ET.Element(key)
        child.text = str(val)
        parent.append(child)


def write_driver_xml(pkgJson: dict, prodDir: str, reqLang: list[str]) -> str:
    """Write <SAP>-Driver.xml to the products folder. Returns its path."""
    driverInfo = ET.Element("DriverInfo")
    productInfo = ET.SubElement(driverInfo, "ProductInfo")
    _add_children(productInfo, {
        "Name": "Adobe {}".format(pkgJson["Name"]),
        "SAPCode": pkgJson["SAPCode"],
        "CodexVersion": pkgJson["CodexVersion"],
        "BaseVersion": pkgJson["BaseVersion"],
        "Platform": pkgJson["Platform"],
        "EsdDirectory": os.path.join("./", pkgJson["SAPCode"]),
    })

    if "Dependencies" in pkgJson:
        depRoot = ET.SubElement(productInfo, "Dependencies")
        for d in pkgJson["Dependencies"]["Dependency"]:
            dep = ET.SubElement(depRoot, "Dependency")
            _add_children(dep, {
                "SAPCode": d["SAPCode"],
                "BaseVersion": d["BaseVersion"],
                "EsdDirectory": os.path.join("./", d["SAPCode"]),
            })

    # for url > v5
    if "IsNonCCProduct" in pkgJson and "IsNglEnabled" in pkgJson:
        _add_children(productInfo, {
            "IsNonCCProduct": pkgJson["IsNonCCProduct"],
            "IsNglEnabled": "NglLicensingInfo" in pkgJson,
        })

    langRoot = ET.SubElement(productInfo, "SupportedLanguages")
    # for mul only apps (AME, etc)
    availLoc = pkgJson["SupportedLanguages"]["Language"]
    if reqLang[0] not in ["mul", "all"]:
        _xml_langs_list(langRoot, reqLang)
    elif availLoc[0]["locale"] != "mul":
        _xml_langs_list(langRoot, availLoc)

    if "MinimumSupportedClientVersion" in pkgJson and "HDBuilderVersion" in pkgJson:
        _add_children(productInfo, {
            "MinimumSupportedClientVersion": pkgJson["MinimumSupportedClientVersion"],
            "HDBuilderVersion": pkgJson["HDBuilderVersion"],
        })

    if pkgJson["SAPCode"] == "LTRM":
        requestInfo = ET.SubElement(driverInfo, "RequestInfo")
        ET.SubElement(requestInfo, "IsEnterpriseDeployment").text = "true"

    tree = ET.ElementTree(driverInfo)
    ET.indent(tree, space="    ", level=0)
    path = os.path.join(prodDir, pkgJson["SAPCode"] + "-Driver.xml")
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return path


# ---------------------------------------------------------------- planning

def get_appjson(ctx: Context, buildGuid: str, reporter=None, cancel=None) -> dict:
    headers = dict(ctx.headers)
    headers["x-adobe-build-guid"] = buildGuid
    data = fetch_bytes(ctx.session, ADOBE_APPLICATION_JSON_URL, headers, reporter, cancel)
    return json.loads(data.decode("utf-8"))


def _dep_build_guid(product: dict) -> str | None:
    """Dependencies use the newest version listed in the catalog that has a build."""
    return next((v["buildGuid"] for v in product["versions"].values() if v["buildGuid"]), None)


SAP_CODE = re.compile(r"[A-Za-z0-9_]+")


def resolve(ctx: Context, allProducts: dict, prodInfo: dict, langs: list[str],
            reporter: Reporter, cancel: CancelToken | None = None,
            seen: set | None = None) -> list[dict]:
    """Resolve a product and its dependencies into a list of download units.

    Each unit: {sapCode, version, appJson, urls: [(url, size)], isApp}.
    `seen` prevents resolving a shared dependency twice for the same languages.
    """
    seen = set() if seen is None else seen
    sapCode = prodInfo["sapCode"]
    if not SAP_CODE.fullmatch(sapCode or ""):
        raise PackagerError(f"Unexpected SAP code: {sapCode!r}")
    key = (sapCode, tuple(sorted(langs)))
    if key in seen:
        return []
    seen.add(key)

    reporter.log(f"[{sapCode}] Reading package list...")
    appJson = get_appjson(ctx, prodInfo["buildGuid"], None, cancel)
    appJson = package_filter(appJson, langs, ctx)

    cdn = appJson["Cdn"]["Secure"]
    urls = [(cdn + p["Path"], int(p.get("DownloadSize") or 0)) for p in appJson["Packages"]["Package"]]
    units = [{
        "sapCode": sapCode,
        "version": appJson["ProductVersion"],
        "appJson": appJson,
        "urls": urls,
        "isApp": allProducts.get(sapCode, {}).get("appType") == "app",
    }]

    for dep in appJson.get("Dependencies", {}).get("Dependency", []):
        depSap = dep["SAPCode"]
        depProduct = allProducts.get(depSap)
        guid = _dep_build_guid(depProduct) if depProduct else None
        if not guid:
            reporter.log(f"[{sapCode}] Warning: dependency {depSap} not found in catalog, skipped")
            continue
        units += resolve(ctx, allProducts, {"sapCode": depSap, "buildGuid": guid},
                         langs, reporter, cancel, seen)
    return units


def display_name(appJson: dict) -> str:
    if appJson.get("AddRemoveInfo"):
        return appJson["AddRemoveInfo"]["DisplayName"]["Language"][0]["value"]
    return "Adobe " + str(appJson.get("FamilyName"))


def download_units(ctx: Context, units: list[dict], langs_by_sap: dict, reporter: Reporter,
                   cancel: CancelToken | None = None) -> None:
    """Write Application.json / Driver.xml and download every package of `units`."""
    for unit in units:
        sapCode = unit["sapCode"]
        pkgDir = os.path.join(ctx.product_dir, sapCode)
        os.makedirs(pkgDir, exist_ok=True)

        if unit["isApp"]:
            reporter.log(f"Downloading packages for {display_name(unit['appJson'])}, version {unit['version']}")
            write_driver_xml(unit["appJson"], ctx.product_dir, langs_by_sap.get(sapCode, ["all"]))

        with open(os.path.join(pkgDir, "Application.json"), "w") as f:
            json.dump(unit["appJson"], f)

        for url, _size in unit["urls"]:
            if cancel:
                cancel.check()
            reporter.log(f"[{sapCode}_{unit['version']}] {url_filename(url)}")
            download_file(ctx.session, url, os.path.join(pkgDir, url_filename(url)),
                          ctx.skip_existing, reporter, cancel, get_headers=ctx.headers)


def download_icons(ctx: Context, prodInfo: dict, reporter: Reporter, cancel=None) -> None:
    iconsDir = os.path.join(ctx.product_dir, "icons")
    os.makedirs(iconsDir, exist_ok=True)
    prefix = prodInfo["sapCode"].lower()
    for url in prodInfo.get("productIcons", []):
        download_file(ctx.session, url, os.path.join(iconsDir, prefix + url_filename(url)),
                      ctx.skip_existing, reporter, cancel, get_headers=ctx.headers)


# ---------------------------------------------------------------- Acrobat

def full_installer(assets: list[dict]) -> dict:
    """The Acrobat full installer (the one without a base version)."""
    return next((a for a in assets if a["baseVersion"] is None), assets[0])


def acrobat_assets(ctx: Context, prodInfo: dict, cancel=None) -> list[dict]:
    """List Acrobat downloads: full installer (baseVersion None) and update packages."""
    data = fetch_bytes(ctx.session, ctx.cdn + prodInfo["manifestURL"], ctx.headers, None, cancel)
    manifest = ET.fromstring(data)
    assets = []
    for asset in manifest.findall("./asset_list/asset"):
        path = asset.find("./asset_path").text
        base = asset.find(".//baseVersion")
        assets.append({
            "assetName": url_filename(path),
            "assetSize": int(asset.find("./asset_size").text or 0),
            "assetPath": path,
            "baseVersion": base.text if base is not None else None,
        })
    if not assets:
        raise PackagerError("No Acrobat downloads found in manifest")
    return assets


def download_acrobat(ctx: Context, asset: dict, reporter: Reporter, cancel=None) -> None:
    aproDir = os.path.join(ctx.product_dir, "APRO")
    os.makedirs(aproDir, exist_ok=True)
    download_file(ctx.session, asset["assetPath"], os.path.join(aproDir, asset["assetName"]),
                  ctx.skip_existing, reporter, cancel, get_headers=ctx.headers)
