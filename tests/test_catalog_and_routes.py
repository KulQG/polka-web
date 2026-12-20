import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlencode

import catalog
import server


DIRECTORY_HTML = """
<div id="SetupQueryFundDialog-View">
  <div class="shui-row" data-shui-id="140" data-shui-latitude="56.2941" data-shui-longitude="44.0067">
    <i class="shui-address">г. Нижний Новгород, ул. Горная, д. 30</i>
    <i class="shui-name">Библиотека № 6</i>
    <i class="shui-cbs">Приокский район</i>
  </div>
  <div class="shui-row" data-shui-id="141" data-shui-latitude="0" data-shui-longitude="0">
    <i class="shui-address">ул. Горная, д. 30</i>
    <i class="shui-name">06:ф2</i>
  </div>
</div>
"""

FUND_HTML = """
<div class="shui-library-list">
  <div class="shui-library-instance-info" data-shui-id="140" data-shui-available="2"></div>
  <div class="shui-library-instance-info" data-shui-id="141" data-shui-latitude="56.2" data-shui-longitude="44"></div>
</div>
"""


def request(path, fields=None, **extra):
    result = {}
    chunks = server.application(
        {"REQUEST_METHOD": "GET", "PATH_INFO": path, "QUERY_STRING": urlencode(fields or {}), **extra},
        lambda status, headers: result.update(status=int(status.split()[0]), headers=dict(headers)),
    )
    return result["status"], result["headers"], b"".join(chunks)


class CatalogueTests(TestCase):
    def setUp(self):
        self.libraries = catalog.parse_libraries(catalog.Markup(DIRECTORY_HTML).root)

    def test_shared_address_keeps_distinct_branches(self):
        directory = catalog.directories(self.libraries)
        self.assertCountEqual([item["id"] for item in directory], [140, 141])
        self.assertEqual(directory[0]["address"], directory[1]["address"])
        first = self.libraries[140]
        self.assertEqual((first["latitude"], first["longitude"]), (56.2941, 44.0067))
        self.assertIsNone(self.libraries[141]["latitude"])
        self.assertEqual(self.libraries[140]["name"], "Библиотека № 6")
        self.assertEqual(self.libraries[141]["name"], "")

    def test_holdings_have_directory_coordinates_and_use_row_fallback(self):
        additions = catalog.parse_fund(catalog.Markup(FUND_HTML).root, self.libraries)
        self.assertEqual((additions[0]["latitude"], additions[0]["longitude"]), (56.2941, 44.0067))
        self.assertEqual((additions[1]["latitude"], additions[1]["longitude"]), (56.2, 44))
        self.assertEqual(additions[0]["available"], 2)

    def test_ndjson_search_filters_exactly_one_branch(self):
        selected = [{"id": 50, "author": "Булгаков Михаил Афанасьевич"}]
        mixed = selected + [{"id": 51, "author": "Белов Василий Иванович"}]
        with (
            patch.object(catalog, "library_directory", return_value=self.libraries),
            patch.object(catalog, "author_suggestions", return_value=[]),
            patch.object(catalog, "request", return_value="<div></div>") as upstream,
            patch.object(catalog, "parse_search", return_value=(mixed, 2, 1)),
            patch.object(catalog, "load_holdings", return_value={"id": 50, "holdings": []}) as holdings,
        ):
            status, headers, payload = request("/api/search", {
                "title": "Мастер и Маргарита", "author": "Булгаков", "libraryId": 140,
            })
        self.assertEqual(status, 200)
        self.assertEqual(headers["X-Accel-Buffering"], "no")
        self.assertEqual(json.loads(upstream.call_args.args[1]["queryFund"])["libraries"], [140])
        holdings.assert_called_once_with(50, self.libraries, [140])
        frames = [json.loads(line) for line in payload.splitlines()]
        self.assertEqual(frames[0]["editions"], selected)
        self.assertEqual(frames[-1]["type"], "done")

    def test_invalid_or_gone_branch_never_falls_back_to_unfiltered_search(self):
        for value in ("", "abc", "-1", "2147483648"):
            with self.subTest(value=value):
                self.assertEqual(request("/api/search", {"title": "Книга", "libraryId": value})[0], 400)
        with patch.object(catalog, "library_directory", return_value=self.libraries):
            self.assertEqual(request("/api/search", {"title": "Книга", "libraryId": 999})[0], 404)

    def test_ambiguous_author_has_actionable_message(self):
        with patch.object(catalog, "author_suggestions", return_value=[]):
            status, _, reply = request("/api/search", {"author": "Иванов"})
        self.assertEqual(status, 400)
        self.assertIn("добавьте название", json.loads(reply)["message"])


class WsgiTests(TestCase):
    def test_version_health_and_template_share_a_release_id(self):
        with TemporaryDirectory() as path:
            base = Path(path)
            (base / "version.json").write_text('{"version":"abcdef123456"}', encoding="utf-8")
            with patch.object(server, "BASE_DIR", base):
                status, headers, body = request("/api/version")
                html = request("/")[2]
            self.assertEqual(status, 200)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(json.loads(body), {"version": "abcdef123456"})
            self.assertIn(b'content="abcdef123456"', html)
            self.assertNotIn(b"__POLKA_BUILD_VERSION__", html)

    def test_first_visit_loads_map_modules_and_icon_with_valid_mime_types(self):
        for path, mime in (
            ("/icon.svg", "image/svg+xml"),
            ("/maps.js", "text/javascript"),
            ("/maps.css", "text/css"),
            ("/vendor/maplibre-gl-6.23.0/maplibre-gl.mjs", "text/javascript"),
            ("/vendor/maplibre-gl-6.23.0/maplibre-gl-worker.mjs", "text/javascript"),
            ("/vendor/maplibre-gl-6.23.0/maplibre-gl.css", "text/css"),
        ):
            with self.subTest(path=path):
                status, headers, body = request(path)
                self.assertEqual(status, 200)
                self.assertTrue(headers["Content-Type"].startswith(mime))
                self.assertTrue(body)
                status, _, body = request(path, HTTP_IF_NONE_MATCH=headers["ETag"])
                self.assertEqual((status, body), (304, b""))
