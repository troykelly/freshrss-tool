import io
import json
import os
import unittest
from unittest import mock

# Import the script as a module.
import importlib.util
import pathlib

SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "freshrss.py"

spec = importlib.util.spec_from_file_location("freshrss", SCRIPT_PATH)
assert spec and spec.loader
freshrss = importlib.util.module_from_spec(spec)
spec.loader.exec_module(freshrss)  # type: ignore


class FakeResponse:
    def __init__(self, status=200, headers=None, body=b""):
        self.status = status
        self.headers = headers or {"content-type": "text/plain"}
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FreshRSSTests(unittest.TestCase):
    def test_clientlogin_parses_auth(self):
        with mock.patch.object(freshrss, "freshrss_api_base", return_value="https://x/api/greader.php"):
            with mock.patch.object(
                freshrss,
                "_http",
                return_value=(200, {"content-type": "text/plain"}, b"SID=abc\nAuth=token123\n"),
            ):
                auth = freshrss.clientlogin("u", "p")
                self.assertEqual(auth, "token123")

    def test_edit_subscription_uses_quickadd_then_edit_for_metadata(self):
        with mock.patch.object(freshrss, "get_write_token", return_value="WT"):
            with mock.patch.object(freshrss, "authed_post") as ap:
                freshrss.edit_subscription(
                    auth="AUTH",
                    action="subscribe",
                    feed_url="https://example.com/feed.xml",
                    title="Example",
                    labels=["News", "Tech"],
                )

                # First call: quickadd
                first_args, first_kwargs = ap.call_args_list[0]
                self.assertEqual(first_args[0], "/reader/api/0/subscription/quickadd")
                self.assertIn(("quickadd", "https://example.com/feed.xml"), first_kwargs["data"])
                self.assertEqual(first_kwargs["write_token"], "WT")

                # Second call: subscription/edit to apply title/labels
                second_args, second_kwargs = ap.call_args_list[1]
                self.assertEqual(second_args[0], "/reader/api/0/subscription/edit")
                form = second_kwargs["data"]
                self.assertIn(("ac", "edit"), form)
                # stream id uses url-encoding
                self.assertIn(("s", "feed/https%3A%2F%2Fexample.com%2Ffeed.xml"), form)
                self.assertIn(("t", "Example"), form)
                self.assertIn(("a", "user/-/label/News"), form)
                self.assertIn(("a", "user/-/label/Tech"), form)
                self.assertEqual(second_kwargs["write_token"], "WT")

    def test_edit_tags_builds_form(self):
        # Ensure we send expected edit-tag fields.
        with mock.patch.object(freshrss, "get_write_token", return_value="WT"):
            with mock.patch.object(freshrss, "authed_post") as ap:
                freshrss.edit_tags(
                    auth="AUTH",
                    item_ids=["id1", "id2"],
                    add=["user/-/state/com.google/starred"],
                    remove=["user/-/state/com.google/read"],
                    annotation="hello",
                )
                args, kwargs = ap.call_args
                self.assertEqual(args[0], "/reader/api/0/edit-tag")
                form = kwargs["data"]
                self.assertIn(("ac", "edit-tags"), form)
                self.assertIn(("a", "user/-/state/com.google/starred"), form)
                self.assertIn(("r", "user/-/state/com.google/read"), form)
                self.assertIn(("annotation", "hello"), form)
                self.assertIn(("i", "id1"), form)
                self.assertIn(("i", "id2"), form)
                self.assertEqual(kwargs["write_token"], "WT")

    def test_http_encodes_params_doseq(self):
        # Ensure list params get encoded as repeated keys.
        captured = {}

        def fake_urlopen(req, timeout=30):
            captured["url"] = req.full_url
            return FakeResponse(status=200, headers={"content-type": "application/json"}, body=b"{}")

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            freshrss._http(
                "GET",
                "https://example.com/path",
                params={"a": ["1", "2"], "b": "x"},
            )

        self.assertIn("a=1", captured["url"])
        self.assertIn("a=2", captured["url"])
        self.assertIn("b=x", captured["url"])

    def test_auth_cache_roundtrip_disabled_by_default(self):
        # Default should not attempt to load/save.
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(freshrss._load_cached_auth())

    def test_maybe_json(self):
        data = freshrss._maybe_json(b"{\"x\":1}", "application/json")
        self.assertEqual(data["x"], 1)

    def test_html_to_text(self):
        s = "<p>Hello <b>world</b> &amp; friends</p>"
        self.assertEqual(freshrss._html_to_text(s), "Hello world & friends")


if __name__ == "__main__":
    unittest.main()
