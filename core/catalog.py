"""Adobe product catalog: fetch and parse products.xml."""

import ctypes
import locale
import sys
from collections import OrderedDict
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

import requests

from .common import CancelToken, Reporter, fetch_bytes, req_headers

ADOBE_PRODUCTS_XML_URL = "https://prod-rel-ffc-ccm.oobesaas.adobe.com/adobe-ffc-external/core/v{urlVersion}/products/all?channel=ccm&channel=sti&platform={reqPlatforms}&productType=Desktop&_type=xml"

PLATFORMS = {"win32": "32 Bit Windows", "win64": "64 Bit Windows", "winarm64": "Windows ARM"}
URL_VERSIONS = ["4", "5", "6"]


def get_winver() -> str:
    v = sys.getwindowsversion()
    return f"{v.major}.{v.minor}.{v.build}"


def os_ui_language() -> str:
    """Windows UI language as a locale code, e.g. en_US."""
    try:
        return locale.windows_locale[ctypes.windll.kernel32.GetUserDefaultUILanguage()]
    except (KeyError, AttributeError, OSError):
        return "en_US"


@dataclass
class Context:
    """Settings and shared state for one download session."""
    product_dir: str
    url_ver: str = "6"
    platform: str = "win64"
    skip_existing: bool = True
    icons: bool = False
    auth: str | None = None
    os_version: str = field(default_factory=get_winver)
    session: requests.Session = field(default_factory=requests.Session)
    cdn: str | None = None

    def __post_init__(self):
        self.headers = req_headers(self.auth)

    @property
    def allowed_platforms(self) -> list[str]:
        return [self.platform, "win32"] if self.platform == "win64" else [self.platform]


def _product_icons(elem) -> list[str]:
    return [icon.text for icon in elem.findall("productIcons/icon")]


def _product_languages(elem) -> list[str]:
    return [loc.get("name") for loc in elem.findall("locales/locale")]


def parse_products(productXml, ctx: Context) -> dict:
    """Parse products.xml into {sapCode: {appType, displayName, sapCode, versions}}."""
    ctx.cdn = productXml.find(".//*/cdn/secure").text

    allProducts = {}
    for channel in productXml.findall(".//channel"):
        appType = "app" if channel.attrib["name"] == "ccm" else "dep"

        for product in channel.findall("./products/product"):
            sapCode = product.get("id")
            displayName = product.find("displayName").text
            for plat in [p for p in product.findall("./platforms/platform")
                         if p.attrib["id"] in ctx.allowed_platforms]:
                appPlatform = plat.attrib["id"]
                # platform filter for main app
                if appType == "app" and appPlatform != ctx.platform:
                    continue

                if not (plat.findall("./languageSet[@packageType='hdPackage']")
                        or plat.findall("./languageSet[@packageType='application']")):
                    continue

                if sapCode not in allProducts:
                    allProducts[sapCode] = {
                        "appType": appType,
                        "displayName": displayName,
                        "sapCode": sapCode,
                        "versions": OrderedDict(),
                    }

                for ls in plat.findall("languageSet"):
                    productVersion = ls.attrib.get("productVersion")

                    manifestURL = ls.find(".//manifestURL")
                    if manifestURL is not None:
                        manifestURL = manifestURL.text

                    if productVersion is None and ls.find(".//appVersion") is not None:
                        productVersion = ls.find(".//appVersion").text

                    # check available languages using tutorial pages
                    langList = _product_languages(ls)
                    if len(langList) == 1 and langList[0] == "mul":
                        tutLangs = []
                        for entry in product.findall("./custom-data/custom-entry"):
                            key = entry.get("key")
                            if "tutorialsPage_" in key:
                                tutLocale = key.split("_", 1)[1]
                                if tutLocale != "mul":
                                    tutLangs.append(tutLocale)
                        if tutLangs:
                            langList = tutLangs

                    if productVersion is not None:
                        info = {
                            "sapCode": sapCode,
                            "displayName": displayName,
                            "appPlatform": appPlatform,
                            "productVersion": productVersion,
                            "supportedLanguages": langList,
                            "buildGuid": ls.attrib.get("buildGuid"),
                            "manifestURL": manifestURL,
                            "productIcons": _product_icons(product),
                        }
                        allProducts[sapCode]["versions"][productVersion] = info
                    elif int(ctx.url_ver) >= 5:
                        allProducts.pop(sapCode, None)

    return allProducts


def get_products(ctx: Context, reporter: Reporter | None = None,
                 cancel: CancelToken | None = None) -> dict:
    """Download and parse the product catalog."""
    urlPlatforms = ",".join(ctx.allowed_platforms)
    url = ADOBE_PRODUCTS_XML_URL.format(urlVersion=ctx.url_ver, reqPlatforms=urlPlatforms)
    data = fetch_bytes(ctx.session, url, ctx.headers, reporter, cancel)
    return parse_products(ET.fromstring(data), ctx)


def downloadable_versions(product: dict) -> list[dict]:
    """Versions that can actually be downloaded, newest first (catalog order)."""
    return [v for v in product["versions"].values()
            if v["buildGuid"] is not None or v["manifestURL"] is not None]


def get_last_version(versions: dict) -> str | None:
    """Latest downloadable version (the catalog lists newest first)."""
    for v in versions.values():
        if v["buildGuid"] is not None or v["manifestURL"] is not None:
            return v["productVersion"]
    return None


def app_products(allProducts: dict) -> dict:
    """Main (ccm channel) products that have a downloadable version: {sap: displayName}."""
    return {p["sapCode"]: p["displayName"] for p in allProducts.values()
            if p["appType"] == "app" and get_last_version(p["versions"])}


def language_choices(appLangs: list[str]) -> list[str]:
    """Supported languages for display, with 'mul' shown as 'all'."""
    langs = ["all" if lg == "mul" else lg for lg in appLangs]
    if "all" not in langs:
        langs.append("all")
    return sorted(langs)
