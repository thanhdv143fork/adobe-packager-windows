"""Unit tests for core/. Run: python -m unittest discover -s tests"""

import functools
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from collections import OrderedDict
from unittest import mock
from xml.etree import ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import requests  # noqa: E402

from core import products as P  # noqa: E402
from core import setupexe as S  # noqa: E402
from core.catalog import Context, get_last_version, parse_products  # noqa: E402
from core.common import Cancelled, CancelToken, PackagerError, Reporter, download_file  # noqa: E402
from core.suite import gen_suiteinfo  # noqa: E402


class Quiet(Reporter):
    def __init__(self):
        self.logs, self.bytes = [], 0

    def log(self, msg):
        self.logs.append(msg)

    def file_progress(self, done):
        self.bytes += done


def ver(v, guid="g"):
    return {"productVersion": v, "buildGuid": guid, "manifestURL": None}


class CatalogTests(unittest.TestCase):
    def test_last_version_is_first_downloadable(self):
        # the catalog lists newest first
        versions = OrderedDict([("3.0", ver("3.0", None)), ("2.0", ver("2.0")), ("1.0", ver("1.0"))])
        self.assertEqual(get_last_version(versions), "2.0")
        self.assertIsNone(get_last_version(OrderedDict([("1.0", ver("1.0", None))])))

    def test_parse_products(self):
        xml = """<root><meta><cdn><secure>https://cdn</secure></cdn></meta><channels>
          <channel name="ccm"><products>
            <product id="PHSP"><displayName>Photoshop</displayName><platforms>
              <platform id="win64"><languageSet packageType="hdPackage" productVersion="28.1" buildGuid="g2">
                <locales><locale name="en_US"/><locale name="fr_FR"/></locales></languageSet></platform>
            </platforms></product>
            <product id="PHSP"><displayName>Photoshop</displayName><platforms>
              <platform id="win32"><languageSet packageType="hdPackage" productVersion="9.0" buildGuid="x">
                <locales><locale name="en_US"/></locales></languageSet></platform>
            </platforms></product>
          </products></channel>
          <channel name="sti"><products>
            <product id="CORG"><displayName>Core</displayName><platforms>
              <platform id="win32"><languageSet packageType="hdPackage" productVersion="1.0" buildGuid="d">
                <locales><locale name="mul"/></locales></languageSet></platform>
            </platforms></product>
          </products></channel></channels></root>"""
        ctx = Context(product_dir=".")
        prods = parse_products(ET.fromstring(xml), ctx)
        self.assertEqual(ctx.cdn, "https://cdn")
        self.assertEqual(list(prods["PHSP"]["versions"]), ["28.1"])  # win32 app filtered out
        self.assertEqual(prods["PHSP"]["versions"]["28.1"]["supportedLanguages"], ["en_US", "fr_FR"])
        self.assertEqual(prods["CORG"]["appType"], "dep")  # win32 deps allowed for win64


class FilterTests(unittest.TestCase):
    def test_language_filter_keeps_siblings_of_language(self):
        data = {"X": {"Language": [{"locale": "en_US"}, {"locale": "fr_FR"}, {"locale": "mul"}], "Other": 1}}
        out = P.language_filter(data, ["fr_FR"])
        self.assertEqual(out["X"]["Language"], [{"locale": "fr_FR"}, {"locale": "mul"}])
        self.assertEqual(out["X"]["Other"], 1)

    def test_language_filter_all(self):
        data = {"Language": [{"locale": "en_US"}]}
        self.assertIs(P.language_filter(data, ["all"]), data)

    def test_condition_filter(self):
        pkgs = {"Packages": {"Package": [
            {"PackageName": "a", "Condition": "[OSProcessorFamily] == 64-bit"},
            {"PackageName": "b", "Condition": "[OSProcessorFamily] == 32-bit"},
            {"PackageName": "c", "Condition": "[OSVersion] >= 10.0"},
            {"PackageName": "d", "Condition": "[installLanguage] == fr_FR || [installLanguage] == de_DE"},
            {"PackageName": "app-esl_lp_fr"},
            {"PackageName": "app-esl_lp_de"},
            {"PackageName": "plain"},
        ]}}
        out = P.condition_filter(pkgs, ["fr_FR"], "win64", "10.0.26100")
        self.assertEqual([p["PackageName"] for p in out["Packages"]["Package"]],
                         ["a", "c", "d", "app-esl_lp_fr", "plain"])


class ResolveTests(unittest.TestCase):
    def appjson(self, sap, deps=()):
        return {"SAPCode": sap, "ProductVersion": "1.0", "Cdn": {"Secure": "https://cdn"},
                "Packages": {"Package": [{"PackageName": sap, "Path": f"/{sap}.zip", "DownloadSize": 10}]},
                "Dependencies": {"Dependency": [{"SAPCode": d, "BaseVersion": "1"} for d in deps]}}

    def test_shared_and_missing_dependencies(self):
        jsons = {"gA": self.appjson("A", ["C", "MISSING"]), "gB": self.appjson("B", ["C"]),
                 "gC": self.appjson("C")}
        allProducts = {
            "A": {"appType": "app", "versions": {"1.0": {"sapCode": "A", "buildGuid": "gA"}}},
            "B": {"appType": "app", "versions": {"1.0": {"sapCode": "B", "buildGuid": "gB"}}},
            "C": {"appType": "dep", "versions": {"1.0": {"sapCode": "C", "buildGuid": "gC"}}},
        }
        ctx, rep, seen = Context(product_dir="."), Quiet(), set()
        with mock.patch.object(P, "get_appjson", side_effect=lambda c, g, *a: json.loads(json.dumps(jsons[g]))):
            units = P.resolve(ctx, allProducts, allProducts["A"]["versions"]["1.0"], ["all"], rep, seen=seen)
            units += P.resolve(ctx, allProducts, allProducts["B"]["versions"]["1.0"], ["all"], rep, seen=seen)
        self.assertEqual([u["sapCode"] for u in units], ["A", "C", "B"])
        self.assertEqual(units[0]["urls"], [("https://cdn/A.zip", 10)])
        self.assertTrue(any("MISSING" in m for m in rep.logs))


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        rng = self.headers.get("Range")
        path = self.translate_path(self.path)
        if not rng or not os.path.isfile(path):
            return super().do_GET()
        start = int(rng.split("=")[1].split("-")[0])
        with open(path, "rb") as f:
            data = f.read()[start:]
        self.send_response(206)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class DownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp()
        with open(os.path.join(cls.dir, "f.bin"), "wb") as f:
            f.write(os.urandom(600_000))
        handler = functools.partial(_Handler, directory=cls.dir)
        cls.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_download_and_skip(self):
        out = tempfile.mkdtemp()
        dest = os.path.join(out, "f.bin")
        rep = Quiet()
        self.assertEqual(download_file(requests.Session(), self.base + "/f.bin", dest, True, rep), 600_000)
        self.assertEqual(os.path.getsize(dest), 600_000)
        self.assertFalse(os.path.exists(dest + ".part"))
        download_file(requests.Session(), self.base + "/f.bin", dest, True, rep)
        self.assertTrue(any("skipping" in m for m in rep.logs))

    def test_http_error_raises(self):
        with self.assertRaises(PackagerError):
            download_file(requests.Session(), self.base + "/nope.bin",
                          os.path.join(tempfile.mkdtemp(), "x"), False, Quiet(), retries=1)

    def test_cancel_leaves_no_final_file(self):
        dest = os.path.join(tempfile.mkdtemp(), "f.bin")
        tok = CancelToken()
        tok.cancel()
        with self.assertRaises(Cancelled):
            download_file(requests.Session(), self.base + "/f.bin", dest, False, Quiet(), tok)
        self.assertFalse(os.path.exists(dest))


    def test_resume_part_file(self):
        dest = os.path.join(tempfile.mkdtemp(), "f.bin")
        with open(os.path.join(self.dir, "f.bin"), "rb") as f:
            data = f.read()
        with open(dest + ".part", "wb") as f:
            f.write(data[:100_000])
        rep = Quiet()
        download_file(requests.Session(), self.base + "/f.bin", dest, True, rep)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertEqual(rep.bytes, 600_000)  # resumed bytes + new bytes
        self.assertTrue(any("resuming" in m for m in rep.logs))


class ReviewRegressionTests(unittest.TestCase):
    def test_os_version_compare(self):
        self.assertTrue(P.do_test("[OSVersion] >= 6.1", "10.0.26100"))
        self.assertFalse(P.do_test("[OSVersion] < 10.0.22000", "10.0.26100"))
        self.assertTrue(P.do_test("[OSVersion] < 10.0.22000", "10.0.19045"))

    def test_invalid_accc_version(self):
        with self.assertRaises(PackagerError):
            S.accc_url("6.5.0")

    def test_cancel_during_accc_stays_cancelled(self):
        tok = CancelToken()
        tok.cancel()
        with mock.patch.object(S, "download_file", side_effect=Cancelled()):
            with self.assertRaises(Cancelled):
                S.download_accc(requests.Session(), "6.5.0.348", tempfile.mkdtemp(), Quiet(), tok)

    def test_shared_dependency_resolved_per_language(self):
        dep = {"SAPCode": "C", "ProductVersion": "1", "Cdn": {"Secure": "https://cdn"},
               "Packages": {"Package": [{"PackageName": "C", "Path": "/C.zip"}]}}
        allProducts = {"C": {"appType": "dep", "versions": {"1": {"sapCode": "C", "buildGuid": "g"}}}}
        seen = set()
        with mock.patch.object(P, "get_appjson", side_effect=lambda *a: json.loads(json.dumps(dep))):
            a = P.resolve(Context(product_dir="."), allProducts, {"sapCode": "C", "buildGuid": "g"},
                          ["en_US"], Quiet(), seen=seen)
            b = P.resolve(Context(product_dir="."), allProducts, {"sapCode": "C", "buildGuid": "g"},
                          ["fr_FR"], Quiet(), seen=seen)
            c = P.resolve(Context(product_dir="."), allProducts, {"sapCode": "C", "buildGuid": "g"},
                          ["en_US"], Quiet(), seen=seen)
        self.assertEqual((len(a), len(b), len(c)), (1, 1, 0))

    def test_bad_sap_code_rejected(self):
        with self.assertRaises(PackagerError):
            P.resolve(Context(product_dir="."), {}, {"sapCode": "..\\x", "buildGuid": "g"}, ["all"], Quiet())

    def test_full_installer_pick(self):
        assets = [{"baseVersion": "11.0"}, {"baseVersion": None, "assetName": "full"}]
        self.assertEqual(P.full_installer(assets)["assetName"], "full")


class SetupTests(unittest.TestCase):
    def test_bundled_setups_sorted(self):
        vers = [s["version"] for s in S.bundled_setups(ROOT)]
        self.assertEqual(vers[:2], ["6.5.0.348", "6.3.0.207"])
        self.assertIn("4.7.0.400", vers)

    def test_extract_zip_and_rar(self):
        for s in S.bundled_setups(ROOT):
            if s["version"] in ("6.5.0.348", "5.2.0.436"):  # one .rar, one .zip
                out = S.extract_setup(s["path"], tempfile.mkdtemp())
                self.assertEqual(S.read_pe_version(out), s["version"])

    def test_pick_setup(self):
        setups = [{"version": "6.5.0.348", "path": "a"}, {"version": "6.3.0.207", "path": "b"},
                  {"version": "4.7.0.400", "path": "c"}]
        with mock.patch.object(S, "accc_available", side_effect=lambda s, v, p: v != "6.5.0.348"):
            ev = S.evaluate_setups(None, setups)
        self.assertEqual(S.pick_setup(ev)["version"], "6.3.0.207")
        self.assertFalse(ev[2]["ok"])
        with mock.patch.object(S, "accc_available", return_value=True):
            ev = S.evaluate_setups(None, setups, min_client="6.4")
        self.assertEqual(S.pick_setup(ev)["version"], "6.5.0.348")
        self.assertFalse(ev[1]["ok"])


class SuiteTests(unittest.TestCase):
    def test_gen_suiteinfo_absolute_dir(self):
        prods = tempfile.mkdtemp()
        app = {"SAPCode": "PHSP", "IsSTI": False, "CodexVersion": "28", "BaseVersion": "28.0",
               "Platform": "win64", "AddRemoveInfo": {"DisplayName": {"Language": [{"value": "Photoshop"}]}},
               "SupportedLanguages": {"Language": [{"locale": "en_US"}, {"locale": "mul"}]},
               "Packages": {"Package": [{"ExtractSize": 5}, {"ExtractSize": 7}]},
               "Dependencies": {"Dependency": [{"SAPCode": "CORG", "BaseVersion": "1"}]}}
        dep = {"SAPCode": "CORG", "IsSTI": True, "Packages": {"Package": [{"ExtractSize": 3}]}}
        for d in (app, dep):
            os.makedirs(os.path.join(prods, d["SAPCode"]))
            with open(os.path.join(prods, d["SAPCode"], "Application.json"), "w") as f:
                json.dump(d, f)
        self.assertRaises(PackagerError, gen_suiteinfo, prods, "Suite", "1.0", "./products", None, {"OTHER"})
        path = gen_suiteinfo(prods, "Suite", "1.0", "./products")
        root = ET.parse(path).getroot()
        self.assertEqual(root.findtext(".//HDData/EsdDirectory"), "./products/PHSP")
        self.assertEqual(root.findtext(".//HDData/InstallSize"), "12")
        self.assertEqual(root.findtext(".//Dependency/InstallSize"), "3")
        self.assertEqual([e.text for e in root.findall("SupportedLanguages/Locale")], ["en_US"])


if __name__ == "__main__":
    unittest.main()
