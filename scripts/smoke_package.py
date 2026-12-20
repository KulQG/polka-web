import argparse
import json
import runpy
from pathlib import Path
from tempfile import TemporaryDirectory
from wsgiref.util import setup_testing_defaults
from zipfile import ZipFile


def smoke(archive_path, version):
    with TemporaryDirectory() as temp_dir:
        root = Path(temp_dir)
        with ZipFile(archive_path) as archive:
            for entry in archive.namelist():
                destination = root / entry
                if not destination.resolve().is_relative_to(root):
                    raise ValueError(f"Unexpected ZIP entry {entry}")
            archive.extractall(root)
        application = runpy.run_path(str(root / "site.wsgi"))["application"]

        def request(path):
            environ = {"PATH_INFO": path}
            setup_testing_defaults(environ)
            result = {}

            def start_response(status, headers):
                result.update(status=status, headers=dict(headers))

            response = application(environ, start_response)
            try:
                body = b"".join(response)
            finally:
                if hasattr(response, "close"):
                    response.close()
            if not result["status"].startswith("200 "):
                raise ValueError(f"{path} returned {result['status']}")
            return result["headers"], body

        headers, body = request("/api/version")
        if json.loads(body) != {"version": version} or headers["Cache-Control"] != "no-store":
            raise ValueError("Invalid live version contract")
        _, html = request("/")
        if version.encode() not in html or b"__POLKA_BUILD_VERSION__" in html:
            raise ValueError("HTML did not render the current build version")
        for path, mime in {
            "/app.js": "text/javascript", "/style.css": "text/css",
            "/maps.js": "text/javascript", "/maps.css": "text/css", "/icon.svg": "image/svg+xml",
        }.items():
            headers, asset = request(path)
            if (not asset or headers["Cache-Control"] != "no-cache"
                    or not headers["Content-Type"].startswith(mime)):
                raise ValueError(f"Invalid asset response {path}")

        vendor = "/vendor/maplibre-gl-6.23.0"
        for name in ("maplibre-gl.mjs", "maplibre-gl-worker.mjs", "maplibre-gl-shared.mjs"):
            path = f"{vendor}/{name}"
            headers, module = request(path)
            # MapLibre 6.23.0 publishes a zero-byte shared module.
            if ("javascript" not in headers["Content-Type"] or
                    (not module and name != "maplibre-gl-shared.mjs")):
                raise ValueError(f"Invalid map module response {path}")
        headers, css = request(f"{vendor}/maplibre-gl.css")
        if not css or not headers["Content-Type"].startswith("text/css"):
            raise ValueError("Invalid map stylesheet")
        print(f"WSGI package verified for {version}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Проверить сборку через WSGI")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    smoke(args.archive, args.version)
