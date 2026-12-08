"""Check the public-path browser build using Hugo and the real package metadata."""

from hashlib import sha256
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from urllib.parse import urljoin, urlsplit


ROOT = Path(__file__).resolve().parents[3]
HUGO = os.environ.get("PACKAGE_CATALOG_HUGO_BINARY") or shutil.which("hugo")
PUBLIC_PAGE = "https://developer.arm.com/ecosystem-dashboard/linux/"
PUBLIC_PREFIX = "/ecosystem-dashboard/"
FINGERPRINT = re.compile(r"\.([0-9a-f]{64})\.(?:js|css)$")


class DashboardHTML(HTMLParser):
    def __init__(self, path):
        super().__init__(convert_charrefs=True)
        self.bases = []
        self.search = []
        self.legacy_search = []
        self.rows = []
        self.scripts = []
        self.script_attributes = {}
        self.styles = []
        self.text = {}
        self.capture = None
        self.feed(path.read_text(encoding="utf-8"))

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "base":
            self.bases.append(attrs.get("href"))
        if "data-conversational-search" in attrs:
            self.search.append(attrs)
        if tag == "ads-search" and attrs.get("id") == "search-box":
            self.legacy_search.append(attrs)
        if tag == "tr" and "search-div" in attrs.get("class", "").split():
            self.rows.append(attrs)
        if tag == "script" and attrs.get("src"):
            self.scripts.append(attrs["src"])
            self.script_attributes[attrs["src"]] = attrs
        if tag == "link" and attrs.get("rel") == "stylesheet":
            self.styles.append(attrs["href"])
        if attrs.get("id") in {"nl-search-heading", "nl-search-help"}:
            self.capture = (tag, attrs["id"])
            self.text[attrs["id"]] = ""

    def handle_data(self, value):
        if self.capture:
            self.text[self.capture[1]] += value

    def handle_endtag(self, tag):
        if self.capture and self.capture[0] == tag:
            self.capture = None


@unittest.skipUnless(HUGO, "Hugo is required for rendered production browser checks")
class ProductionBrowserSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="production-browser-search-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.scratch = Path(cls.temporary.name)
        cls.enabled = cls.scratch / "enabled"
        cls.disabled = cls.scratch / "disabled"
        cls.rollback = cls.scratch / "rollback"
        cls.build(ROOT, cls.enabled, "config.toml,config.browser.production.toml")
        cls.build(ROOT, cls.disabled, "config.toml")
        rollback_config = cls.scratch / "rollback.toml"
        rollback_config.write_text(
            "[params]\nconversational_search_enabled = false\n", encoding="utf-8",
        )
        cls.build(ROOT, cls.rollback,
                  "config.toml,config.browser.production.toml," + str(rollback_config))
        cls.linux = DashboardHTML(cls.enabled / "linux/index.html")
        cls.windows = DashboardHTML(cls.enabled / "windows/index.html")

        # Let Hugo read its supported front matter formats. This independent,
        # scratch-only view reads source metadata without a dashboard partial or
        # the Python API/catalog exporter, so missing or altered rows are visible.
        reference = cls.scratch / "metadata-source"
        (reference / "layouts").mkdir(parents=True)
        (reference / "content").symlink_to(ROOT / "content", target_is_directory=True)
        (reference / "config.toml").write_text('baseURL = "/"\n', encoding="utf-8")
        (reference / "layouts/index.html").write_text(
            '{{- $records := slice -}}'
            '{{- range .Site.RegularPages -}}'
            '{{- if .Params.name -}}'
            '{{- $records = $records | append (dict '
            '"id" .File.Path "name" .Params.name '
            '"description" (.Params.description | default "") '
            '"vendor" (.Params.vendor | default "") '
            '"supported" (.Params.works_on_arm | default false)) -}}'
            '{{- end -}}{{- end -}}'
            '{{- $records | jsonify | safeHTML -}}',
            encoding="utf-8",
        )
        reference_output = cls.scratch / "metadata-output"
        cls.build(reference, reference_output, "config.toml", minify=False)
        records = json.loads((reference_output / "index.html").read_text(encoding="utf-8"))
        cls.metadata = {
            record["id"]: record for record in records
            if Path(record["id"]).parent.as_posix() in {
                "linux/opensource_packages", "linux/commercial_packages"
            } and record["supported"] is True
        }

    @classmethod
    def build(cls, source, destination, config, *, minify=True):
        scratch_config = cls.scratch / (destination.name + "-resources.toml")
        scratch_config.write_text(
            "resourceDir = " + json.dumps(str(cls.scratch / (destination.name + "-resources"))) + "\n",
            encoding="utf-8",
        )
        result = subprocess.run(
            [str(HUGO), *(["--minify"] if minify else []), "--noBuildLock", "--source", str(source),
             "--config", config + "," + str(scratch_config), "--destination", str(destination),
             "--cacheDir", str(cls.scratch / "cache")],
            env={**os.environ, "HUGO_PRODUCTION": "true"},
            capture_output=True, text=True, timeout=90,
        )
        if result.returncode:
            raise AssertionError(result.stdout + result.stderr)

    def test_public_linux_build_selects_production_kb_and_approved_copy(self):
        self.assertEqual(self.linux.bases, [PUBLIC_PREFIX])
        self.assertEqual(len(self.linux.search), 1)
        self.assertEqual(self.linux.legacy_search, [])
        search = self.linux.search[0]
        self.assertEqual(search["data-transport"], "browser")
        self.assertEqual(search["data-endpoint"], "https://knowledge.armdevtechapi.com/search")
        self.assertEqual(
            self.linux.text["nl-search-heading"],
            "Find software packages that run on Linux on Arm",
        )
        self.assertEqual(
            self.linux.text["nl-search-help"],
            "Enter a package name or describe the software you need, "
            "such as “a database for vector search.”",
        )
        self.assertFalse((self.enabled / "poc-catalog.json").exists())

    def test_versioned_assets_resolve_under_public_base_and_load_in_order(self):
        dashboard_scripts = [url for url in self.linux.scripts if "js/eco-dashboard/" in url]
        expected_names = [
            "search", "table_functionality", "filter-and-navigate-mobile-behavior",
            "browser-kb-search", "conversational-search",
        ]
        self.assertEqual(len(dashboard_scripts), len(expected_names))
        self.assertTrue(any(Path(urlsplit(url).path).name.startswith("mini_home_conversational.")
                            for url in self.linux.styles), "Load the search-specific CSS bundle")
        base = urljoin(PUBLIC_PAGE, self.linux.bases[0])
        for name, url in zip(expected_names, dashboard_scripts):
            with self.subTest(script=name):
                self.assertIn("defer", self.linux.script_attributes[url])
                self.assertNotIn("async", self.linux.script_attributes[url])
                self.assertRegex(Path(urlsplit(url).path).name, rf"^{re.escape(name)}\.[0-9a-f]{{64}}\.js$")
                source = ROOT / "themes/arm-design-system-hugo-theme/static/js/eco-dashboard" / (name + ".js")
                resolved = urlsplit(urljoin(base, url))
                self.assertEqual(resolved.netloc, "developer.arm.com")
                self.assertTrue(resolved.path.startswith(PUBLIC_PREFIX), resolved.path)
                asset = self.enabled / resolved.path.removeprefix(PUBLIC_PREFIX)
                self.assertEqual(asset.read_bytes(), source.read_bytes())

        assets = [url for url in self.linux.scripts + self.linux.styles
                  if FINGERPRINT.search(urlsplit(url).path)]
        self.assertGreater(len(assets), len(dashboard_scripts), "Include the search CSS bundle")
        for url in assets:
            with self.subTest(asset=url):
                resolved = urlsplit(urljoin(base, url))
                self.assertEqual(resolved.netloc, "developer.arm.com")
                self.assertTrue(resolved.path.startswith(PUBLIC_PREFIX), resolved.path)
                self.assertFalse(resolved.query or resolved.fragment)
                path = self.enabled / resolved.path.removeprefix(PUBLIC_PREFIX)
                self.assertTrue(path.is_file(), f"Missing public asset: {resolved.path}")
                self.assertEqual(FINGERPRINT.search(resolved.path)[1], sha256(path.read_bytes()).hexdigest())

    def test_browser_rows_preserve_source_identity_and_descriptions(self):
        self.assertGreater(len(self.metadata), 1000)
        rows = {row.get("data-catalog-id"): row for row in self.linux.rows}
        self.assertEqual(len(rows), len(self.linux.rows), "Catalog IDs must be unique")
        self.assertEqual(set(rows), set(self.metadata), "Every supported source package must map to a row")
        identities = set()
        for identity, record in self.metadata.items():
            with self.subTest(package=identity):
                row = rows[identity]
                edition = "commercial" if record["vendor"] else "open-source"
                self.assertEqual(row["data-title"], record["name"])
                self.assertEqual(row["data-kb-description"], record["description"])
                self.assertEqual(row["data-kb-edition"], edition)
                self.assertEqual(row["data-woa"], "true")
                self.assertIn(row["data-has-arm64-tests"], {"true", "false"})
                if edition == "commercial":
                    self.assertEqual(row["data-has-arm64-tests"], "false")
                slug = row["data-title-urlized"]
                self.assertTrue(slug)
                self.assertNotRegex(slug, r"\s|[/\\]|&(?:#\d+|#x[0-9a-fA-F]+|[A-Za-z]+);")
                self.assertNotIn((slug, edition), identities, "KB URL plus edition must resolve uniquely")
                identities.add((slug, edition))

    def test_punctuation_is_browser_decoded_in_package_identity(self):
        expected = {
            ".NET": ".net",
            "Xerces-C++": "xerces-c++",
            "Wazuh (Agent & Manager)": "wazuh-agent-and-manager",
            "Siemens Simcenter STAR-CCM+": "siemens-simcenter-star-ccm+",
        }
        for row in self.linux.rows:
            if row["data-title"] in expected:
                with self.subTest(package=row["data-title"]):
                    self.assertEqual(row["data-title-urlized"], expected[row["data-title"]])
        # Ampersands in descriptions must be actual display text, not escaped
        # a second time while being embedded in the browser's package metadata.
        descriptions = {row["data-catalog-id"]: row["data-kb-description"] for row in self.linux.rows}
        for identity, record in self.metadata.items():
            if "&" in record["description"]:
                with self.subTest(description=identity):
                    self.assertEqual(descriptions[identity], record["description"])

    def test_windows_keeps_existing_package_name_search(self):
        self.assertEqual(self.windows.bases, [PUBLIC_PREFIX])
        self.assertEqual(self.windows.search, [])
        self.assertEqual(len(self.windows.legacy_search), 1)
        self.assertEqual(self.windows.legacy_search[0]["placeholder"], "Search by package name")
        self.assertFalse(any("browser-kb-search" in url or "conversational-search" in url
                             for url in self.windows.scripts))
        self.assertTrue(any(Path(urlsplit(url).path).name.startswith("mini_home.min.")
                            for url in self.windows.styles))
        self.assertFalse(any("mini_home_conversational." in url for url in self.windows.styles))
        self.assertTrue(self.windows.rows)
        self.assertTrue(all("data-catalog-id" not in row for row in self.windows.rows))

    def test_default_and_explicit_rollback_restore_name_search_on_both_platforms(self):
        for site in (self.disabled, self.rollback):
            for platform in ("linux", "windows"):
                with self.subTest(build=site.name, platform=platform):
                    page = DashboardHTML(site / platform / "index.html")
                    self.assertEqual(page.bases, [PUBLIC_PREFIX])
                    self.assertEqual(page.search, [])
                    self.assertEqual(len(page.legacy_search), 1)
                    self.assertTrue(all("data-catalog-id" not in row for row in page.rows))
                    self.assertFalse(any("browser-kb-search" in url or "conversational-search" in url
                                         for url in page.scripts))
                    self.assertTrue(any(Path(urlsplit(url).path).name.startswith("mini_home.min.")
                                        for url in page.styles))
                    self.assertFalse(any("mini_home_conversational." in url for url in page.styles))
            self.assertFalse((site / "poc-catalog.json").exists())


if __name__ == "__main__":
    unittest.main()
