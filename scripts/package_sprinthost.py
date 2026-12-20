import argparse
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PROJECT = Path(__file__).resolve().parents[1]
BUILD_ID = re.compile(r"[0-9a-f]{40}|dev")
ASSET_SUFFIXES = {".css", ".gif", ".ico", ".jpeg", ".jpg", ".js", ".json", ".mjs", ".png", ".svg", ".txt",
                  ".webp", ".woff", ".woff2"}


def build(archive_path, version):
    if not BUILD_ID.fullmatch(version):
        raise ValueError("Version must be the full Git SHA or dev")
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    entries = {
        ".htaccess": (PROJECT / "deploy/.htaccess").read_bytes(),
        "site.wsgi": (PROJECT / "deploy/site.wsgi").read_bytes(),
        "_polka/catalog.py": (PROJECT / "catalog.py").read_bytes(),
        "_polka/server.py": (PROJECT / "server.py").read_bytes(),
        "_polka/version.json": (json.dumps({"version": version}) + "\n").encode(),
    }
    for file in sorted((PROJECT / "public").rglob("*")):
        relative = file.relative_to(PROJECT)
        if file.is_symlink() or any(name.startswith(".") for name in relative.parts[1:]):
            raise ValueError(f"Unexpected public path {relative}")
        if file.is_dir():
            continue
        is_page = relative.as_posix() == "public/index.html"
        is_license = file.name.casefold().endswith(("license", "notice", "license.md", "notice.md"))
        if file.suffix.lower() not in ASSET_SUFFIXES and not is_page and not is_license:
            raise ValueError(f"Unexpected public asset {relative}")
        entries[f"_polka/{relative.as_posix()}"] = file.read_bytes()

    timestamp = datetime.now(timezone.utc).timetuple()[:6]
    with ZipFile(archive_path, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for path, content in sorted(entries.items()):
            entry = ZipInfo(path, date_time=timestamp)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(archive_path) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != entries.keys():
            raise ValueError("Archive verification failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Собрать ZIP для SprintHost")
    parser.add_argument("--version", required=True, help="Полный SHA коммита или dev")
    parser.add_argument("--output", type=Path, default=PROJECT / "dist/polka-sprinthost.zip")
    args = parser.parse_args()
    build(args.output, args.version)
    print(args.output)
