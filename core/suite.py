"""SuiteInfo.xml generator for suite-like (multi-product) installers."""

import io
import json
import os
from pathlib import Path
from xml.etree import ElementTree as ET

from .common import PackagerError, Reporter

ICON_SIZES = ["20x19", "32x32", "44x42", "64x64", "88x84", "176x168"]


def _icon_list(elem, sap: str) -> None:
    icons = ET.SubElement(elem, "Icons")
    for ic in ICON_SIZES:
        ico = ET.SubElement(icons, f"Size{ic}")
        ET.SubElement(ico, "path").text = f"./resources/icons/{sap.lower()}{ic}.png"


def _calc_size(data: dict) -> str:
    return str(sum(int(p.get("ExtractSize") or 0) for p in data["Packages"]["Package"]))


def suite_products(prods_dir: str, only: set | None = None) -> list[dict]:
    """Main (non-STI) products found in the products folder: [{sapCode, data}].

    `only` limits the result to these SAP codes (ignores leftovers from earlier runs).
    """
    found = []
    for p in sorted(Path(prods_dir).iterdir()) if Path(prods_dir).is_dir() else []:
        file = p / "Application.json"
        if p.is_dir() and file.is_file():
            with open(file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("AddRemoveInfo") and data.get("IsSTI") is False \
                    and (only is None or data.get("SAPCode") in only):
                found.append({"sapCode": data.get("SAPCode"), "data": data})
    return found


def gen_suiteinfo(prods_dir: str, suite_name: str, suite_ver: str,
                  esd_prefix: str | None = None, reporter: Reporter | None = None,
                  only: set | None = None) -> str:
    """Write <prods_dir>/SuiteInfo.xml. Returns its path.

    `esd_prefix` is the products folder as seen from Set-up.exe (default: prods_dir).
    """
    reporter = reporter or Reporter()
    esd_prefix = (esd_prefix or prods_dir).replace("\\", "/").rstrip("/")

    products = suite_products(prods_dir, only)
    if not products:
        raise PackagerError("No products found in products directory")

    suiteInfo = ET.Element("SuiteInfo")
    ET.SubElement(suiteInfo, "SuiteName").text = suite_name
    ET.SubElement(suiteInfo, "CodexVersion").text = suite_ver
    supLangs = ET.SubElement(suiteInfo, "SupportedLanguages")
    for inf in ["IsNonCCSuite", "IsAAMRequired", "IsCCDRequired"]:
        ET.SubElement(suiteInfo, inf).text = "false"
    _icon_list(suiteInfo, "cloud")

    infos = ET.SubElement(suiteInfo, "ProductInfos")
    langs = []
    for item in products:
        data, sapCode = item["data"], item["sapCode"]
        prod = ET.SubElement(infos, "ProductInfo")
        ET.SubElement(prod, "Name").text = data["AddRemoveInfo"]["DisplayName"]["Language"][0]["value"]
        ET.SubElement(prod, "InstallerType").text = "HD"
        ET.SubElement(prod, "HideProductLaunch").text = "true"
        _icon_list(prod, sapCode)

        insData = ET.SubElement(prod, "InstallData")
        hdData = ET.SubElement(insData, "HDData")
        for k, v in {
            "SAPCode": sapCode,
            "CodexVersion": data.get("CodexVersion"),
            "BaseVersion": data.get("BaseVersion"),
            "Platform": data.get("Platform"),
            "EsdDirectory": f"{esd_prefix}/{sapCode}",
            "InstallSize": _calc_size(data),
        }.items():
            ET.SubElement(hdData, k).text = v

        for lg in data["SupportedLanguages"]["Language"]:
            if lg["locale"] not in langs:
                langs.append(lg["locale"])

        if data.get("Dependencies"):
            deps = ET.SubElement(hdData, "Dependencies")
            for d in data["Dependencies"]["Dependency"]:
                depSap = d.get("SAPCode")
                depJson = Path(prods_dir) / depSap / "Application.json"
                size = "0"
                if depJson.is_file():
                    with open(depJson, "r", encoding="utf-8") as f:
                        size = _calc_size(json.load(f)) or "0"
                else:
                    reporter.log(f"Warning: {depSap} (needed by {sapCode}) not downloaded")
                dPkg = ET.SubElement(deps, "Dependency")
                for k, v in {
                    "SAPCode": depSap,
                    "BaseVersion": d.get("BaseVersion"),
                    "EsdDirectory": f"{esd_prefix}/{depSap}",
                    "InstallSize": size,
                }.items():
                    ET.SubElement(dPkg, k).text = v

        if sapCode == "LTRM":
            requestInfo = ET.SubElement(insData, "RequestInfo")
            ET.SubElement(requestInfo, "IsEnterpriseDeployment").text = "true"

    for lg in langs:
        if lg != "mul":
            ET.SubElement(supLangs, "Locale").text = lg

    tree = ET.ElementTree(suiteInfo)
    ET.indent(tree, space="    ", level=0)
    xml_file = os.path.join(prods_dir, "SuiteInfo.xml")
    with io.open(xml_file, "wb") as f:
        f.write(b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n')
        tree.write(f, encoding="utf-8", xml_declaration=False)
    return xml_file
