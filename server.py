import argparse
import hashlib
import json
import logging
import re
from concurrent.futures import as_completed
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs
from wsgiref.simple_server import WSGIServer, make_server

import catalog

BASE_DIR = Path(__file__).resolve().parent
PUBLIC = BASE_DIR / "public"
ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
    "/maps.js": ("maps.js", "text/javascript"),
    "/maps.css": ("maps.css", "text/css"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/vendor/maplibre-gl-6.23.0/maplibre-gl.mjs": ("vendor/maplibre-gl-6.23.0/maplibre-gl.mjs", "text/javascript"),
    "/vendor/maplibre-gl-6.23.0/maplibre-gl-shared.mjs": ("vendor/maplibre-gl-6.23.0/maplibre-gl-shared.mjs", "text/javascript"),
    "/vendor/maplibre-gl-6.23.0/maplibre-gl-worker.mjs": ("vendor/maplibre-gl-6.23.0/maplibre-gl-worker.mjs", "text/javascript"),
    "/vendor/maplibre-gl-6.23.0/maplibre-gl.css": ("vendor/maplibre-gl-6.23.0/maplibre-gl.css", "text/css"),
    "/vendor/maplibre-gl-6.23.0/LICENSE.txt": ("vendor/maplibre-gl-6.23.0/LICENSE.txt", "text/plain"),
}
LOGGER = logging.getLogger(__name__)


def encode(data):
    return json.dumps(data, ensure_ascii=False).encode("utf-8")


def json_response(data, code=200):
    return code, "application/json", [encode(data)]


def build_version():
    try:
        version = json.loads((BASE_DIR / "version.json").read_text(encoding="utf-8"))["version"]
        if isinstance(version, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,80}", version):
            return version
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return "dev"


def events(editions, total, next_page, libraries, address_ids):
    yield encode({"type": "results", "editions": editions, "total": total, "nextPage": next_page}) + b"\n"
    futures = []
    try:
        for edition in editions:
            futures.append(catalog.EDITION_POOL.submit(
                catalog.load_holdings, edition["id"], libraries, address_ids,
            ))
        for future in as_completed(futures):
            yield encode({"type": "holding", **future.result()}) + b"\n"
        yield b'{"type":"done"}\n'
    except Exception:
        LOGGER.exception("Catalogue progress failed")
        yield encode({"type": "error", "message": "Часть данных каталога не загрузилась."}) + b"\n"
    finally:
        for future in futures:
            future.cancel()


def search(fields):
    title = fields.get("title", "").strip()[:160]
    author = fields.get("author", "").strip()[:100]
    author_id = catalog.number(fields.get("authorId"))
    if not title and not author:
        return json_response({"message": "Введите название книги или автора."}, 400)
    page = catalog.number(fields.get("page", 1)) or 1
    if not 1 <= page <= 1000:
        return json_response({"message": "Недопустимый номер страницы."}, 400)

    author_choice = {"id": author_id, "alias": author} if author and author_id else None
    if author and not author_choice:
        tokens = [token for token in catalog.normalize(author).split() if len(token) >= 2]
        if tokens:
            try:
                options = catalog.author_suggestions(max(tokens, key=len))
            except catalog.NETWORK_ERRORS:
                options = []
            matches = [option for option in options if catalog.matches_author(author, option["alias"])]
            if len(matches) == 1:
                author_choice = matches[0]
        if not title and not author_choice:
            return json_response({"message": "Уточните имя и фамилию автора или добавьте название книги."}, 400)

    raw_library = fields.get("libraryId")
    library_id = catalog.number(raw_library) if raw_library and len(raw_library) <= 10 else None
    if raw_library is not None and (library_id is None or not 1 <= library_id <= 2_147_483_647):
        return json_response({"message": "Недопустимый номер библиотеки."}, 400)

    address = fields.get("address", "").strip()[:120]
    libraries = {}
    try:
        libraries = catalog.library_directory()
    except catalog.NETWORK_ERRORS:
        if address or library_id is not None:
            raise

    address_ids = []
    if library_id is not None:
        if library_id not in libraries:
            return json_response({"message": "Филиал не найден. Выберите библиотеку снова."}, 404)
        address_ids = [library_id]
    elif address:
        needle = catalog.address_key(address)
        exact = [branch["id"] for branch in libraries.values() if needle == branch["key"]]
        address_ids = exact or [branch["id"] for branch in libraries.values()
                                if needle and needle in branch["key"]]
        if not address_ids:
            return 200, "application/x-ndjson", events([], 0, None, libraries, [])

    search_html = catalog.request("/search", catalog.search_path(title, author_choice, address_ids, page))
    editions, total, pages = catalog.parse_search(catalog.Markup(search_html).root)
    if author and (title or not author_choice):
        editions = [edition for edition in editions if catalog.matches_author(author, edition["author"])]
    next_page = page + 1 if page < min(pages, 1000) else None
    return 200, "application/x-ndjson", events(editions, total, next_page, libraries, address_ids)


def route(path, fields):
    if path in ASSETS:
        file, content_type = ASSETS[path]
        payload = (PUBLIC / file).read_bytes()
        if path == "/":
            payload = payload.replace(b"__POLKA_BUILD_VERSION__", build_version().encode("ascii"))
        return 200, content_type, [payload]
    if path == "/api/version":
        return json_response({"version": build_version()})
    if path == "/api/libraries":
        return json_response({"libraries": catalog.directories(catalog.library_directory())})
    if path == "/api/authors":
        query = fields.get("q", "").strip()[:100]
        return json_response(catalog.author_suggestions(query) if len(query) >= 2 else [])
    if path == "/api/search":
        return search(fields)
    return json_response({"message": "Страница не найдена"}, 404)


def application(environ, start_response):
    path = environ.get("PATH_INFO") or "/"
    fields = {key: values[0] for key, values in parse_qs(environ.get("QUERY_STRING", ""), keep_blank_values=True).items()}
    try:
        if environ["REQUEST_METHOD"] == "GET":
            code, content_type, body = route(path, fields)
        else:
            code, content_type, body = json_response({"message": "Метод не поддерживается"}, 405)
    except catalog.NETWORK_ERRORS:
        LOGGER.exception("Catalogue request failed")
        code, content_type, body = json_response(
            {"message": "Каталог библиотек не ответил. Попробуйте ещё раз."}, 502,
        )
    cache_control = "no-store"
    etag = None
    if code == 200 and path in ASSETS and path != "/":
        etag = '"' + hashlib.sha256(body[0]).hexdigest() + '"'
        cache_control = ("public, max-age=31536000, immutable"
                         if path.startswith("/vendor/maplibre-gl-6.23.0/") else "no-cache")
        validators = environ.get("HTTP_IF_NONE_MATCH", "").split(",")
        if any(value.strip().removeprefix("W/") in (etag, "*") for value in validators):
            code, body = 304, []

    headers = [
        ("Content-Type", content_type + "; charset=utf-8"),
        ("X-Content-Type-Options", "nosniff"),
        ("Cache-Control", cache_control),
    ]
    if etag:
        headers.append(("ETag", etag))
    if isinstance(body, list) and code != 304:
        headers.append(("Content-Length", str(sum(map(len, body)))))
    if code == 405:
        headers.append(("Allow", "GET"))
    if content_type == "application/x-ndjson":
        headers.append(("X-Accel-Buffering", "no"))
    start_response(f"{code} {HTTPStatus(code).phrase}", headers)
    return body


class LocalServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    multithread = True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Полка — поиск в библиотеках Нижнего Новгорода")
    parser.add_argument("--port", type=int, default=8765)
    options = parser.parse_args()
    with make_server("127.0.0.1", options.port, application, server_class=LocalServer) as server:
        print(f"Полка · http://127.0.0.1:{options.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
