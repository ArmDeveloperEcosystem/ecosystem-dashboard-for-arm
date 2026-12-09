import contextlib
import copy
import importlib.util
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "check_browser_search_release.py"
SPEC = importlib.util.spec_from_file_location("browser_search_release", SCRIPT)
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)

VALID = {"results": [{
    "doc_type": "Ecosystem Dashboard", "platform": "linux", "edition": "open-source",
    "url": "https://developer.arm.com/ecosystem-dashboard/linux?package=nginx",
}]}


class BrowserSearchReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / "production.toml"
        self.write_config()
        patcher = mock.patch.object(release.urllib.request, "build_opener")
        self.build_opener = patcher.start()
        self.addCleanup(patcher.stop)
        self.response = mock.MagicMock()
        self.response.status = 200
        self.response.headers = {"Access-Control-Allow-Origin": release.ORIGIN}
        self.response.read.return_value = json.dumps(VALID).encode()
        self.open = self.build_opener.return_value.open
        self.open.return_value.__enter__.return_value = self.response

    def write_config(self, enabled="true", transport="browser", endpoint=release.ENDPOINT):
        self.config.write_text(
            '[params]\n'
            f'conversational_search_enabled = {enabled}\n'
            f'conversational_search_transport = "{transport}"\n'
            f'conversational_search_endpoint = "{endpoint}"\n', encoding="utf-8",
        )

    def test_exact_and_wildcard_cors_allow_credential_free_bounded_get(self):
        for origin in (release.ORIGIN, "*"):
            with self.subTest(origin=origin):
                self.response.headers["Access-Control-Allow-Origin"] = origin
                self.assertIn("passed", release.check(self.config))
        request = self.open.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.data, None)
        self.assertEqual(request.get_header("Origin"), release.ORIGIN)
        self.assertEqual(set(dict(request.header_items())), {"Origin", "Accept"})
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query), {
            "q": ["nginx"], "doc_type": ["Ecosystem Dashboard"], "platform": ["linux"], "k": ["1"],
        })
        self.assertEqual(self.open.call_args.kwargs, {"timeout": 15})
        self.response.read.assert_called_with(release.MAX_BODY + 1)
        self.assertIsInstance(self.build_opener.call_args.args[0], release.RejectRedirect)

    def test_missing_or_wrong_cors_is_rejected(self):
        for headers in ({}, {"Access-Control-Allow-Origin": "https://www.arm.com"}):
            with self.subTest(headers=headers):
                self.response.headers = headers
                with self.assertRaisesRegex(ValueError, "CORS"):
                    release.check(self.config)

    def test_tag_arrays_without_edition_are_accepted(self):
        data = copy.deepcopy(VALID)
        hit = data["results"][0]
        del hit["edition"]
        hit.update(doc_type=["compatibility"], platform=["linux", "windows"], product=["arm"])
        self.response.read.return_value = json.dumps(data).encode()
        self.assertIn("passed", release.check(self.config))
        request = self.open.call_args.args[0]
        self.assertNotIn("edition", urllib.parse.parse_qs(urllib.parse.urlsplit(request.full_url).query))

    def test_malformed_empty_and_wrong_scoped_results_are_rejected(self):
        invalid = [b"not json", b"[]", b"{}", b'{"results": []}', b'{"results": [null]}']
        for key, value in (
            ("doc_type", "Learning Path"), ("platform", "windows"), ("edition", "unknown"),
            ("edition", ["open-source"]), ("edition", None),
            ("doc_type", []), ("doc_type", ["tutorial"]), ("doc_type", ["compatibility", None]),
            ("platform", ["windows"]), ("platform", ["linux", 7]),
            ("platform", {"linux": True}), ("platform", None),
            ("url", "https://example.com/ecosystem-dashboard/linux?package=nginx"),
            ("url", "https://developer.arm.com/ecosystem-dashboard/linux?package=nginx#fragment"),
        ):
            data = copy.deepcopy(VALID)
            data["results"][0][key] = value
            invalid.append(json.dumps(data).encode())
        for body in invalid:
            with self.subTest(body=body):
                self.response.read.return_value = body
                with self.assertRaises(ValueError):
                    release.check(self.config)

    def test_response_size_is_capped_before_parsing(self):
        self.response.read.return_value = b" " * (release.MAX_BODY + 1)
        with self.assertRaisesRegex(ValueError, "exceeds 1 MiB"):
            release.check(self.config)

    def test_redirect_handler_rejects_redirects(self):
        with self.assertRaisesRegex(ValueError, "redirects"):
            release.RejectRedirect().redirect_request(None, None, 302, "Found", {}, release.ENDPOINT)

    def test_disabled_search_skips_network_even_with_rollback_settings(self):
        self.write_config(enabled="false", transport="proxy", endpoint="")
        self.assertIn("skipped", release.check(self.config))
        self.build_opener.assert_not_called()

    def test_wrong_enabled_configuration_fails_before_network(self):
        for enabled, transport, endpoint in (
            ('"false"', "browser", release.ENDPOINT),
            ("true", "proxy", release.ENDPOINT),
            ("true", "browser", "https://knowledge-dev.armdevtechapi.com/search"),
        ):
            with self.subTest(enabled=enabled, transport=transport, endpoint=endpoint):
                self.write_config(enabled, transport, endpoint)
                with self.assertRaisesRegex(ValueError, "production search"):
                    release.check(self.config)
        self.build_opener.assert_not_called()

    def test_http_and_network_errors_exit_nonzero_without_traceback(self):
        errors = [
            urllib.error.HTTPError(release.ENDPOINT, 503, "Unavailable", {}, None),
            urllib.error.URLError("connection failed"),
            ValueError("KB CORS does not allow https://developer.arm.com"),
        ]
        for error in errors:
            with self.subTest(error=error), mock.patch.object(release, "check", side_effect=error):
                output = io.StringIO()
                with contextlib.redirect_stderr(output):
                    self.assertEqual(release.main(), 1)
                self.assertIn("preflight failed:", output.getvalue())
                self.assertNotIn("Traceback", output.getvalue())


if __name__ == "__main__":
    unittest.main()
