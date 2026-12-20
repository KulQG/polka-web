"""Install a previously tested Polka archive received on stdin."""

import argparse
import fcntl
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import sys
import time
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory, mkdtemp
from urllib.request import urlopen
from zipfile import ZipFile


SITE = "polka-nn.ru"
VERSION = re.compile(r"[0-9a-f]{40}")
HASH = re.compile(r"[0-9a-f]{64}")
PART = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")
REQUIRED = {".htaccess", "site.wsgi", "_polka/server.py", "_polka/catalog.py",
            "_polka/version.json", "_polka/public/index.html"}
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_EXTRACTED_BYTES = 40 * 1024 * 1024


def extract(payload, stage, version):
    with ZipFile(io.BytesIO(payload)) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if len(entries) != len(names) or not REQUIRED <= names:
            raise ValueError("Invalid archive entries")
        if sum(entry.file_size for entry in entries) > MAX_EXTRACTED_BYTES:
            raise ValueError("Extracted archive too large")
        for entry in entries:
            name = entry.filename
            parts = PurePosixPath(name).parts
            public_asset = (len(parts) >= 3 and parts[:2] == ("_polka", "public")
                            and all(PART.fullmatch(part) for part in parts[2:])
                            and PurePosixPath(name).as_posix() == name)
            if name not in REQUIRED and not public_asset:
                raise ValueError(f"Unexpected archive file {name}")
            path = stage.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as source, path.open("xb") as target:
                shutil.copyfileobj(source, target)
        if json.loads((stage / "_polka/version.json").read_text()) != {"version": version}:
            raise ValueError("Archive version does not match the requested commit")


def confirm_live(version):
    url = f"https://{SITE}/api/version"
    for attempt in range(10):
        try:
            with urlopen(url, timeout=5) as response:
                if json.loads(response.read(4096)).get("version") == version:
                    return
        except (OSError, ValueError):
            pass
        if attempt != 9:
            time.sleep(3)
    raise RuntimeError(f"No live version {version} at {url}")


def publish(domain_dir, payload, version, check_live=confirm_live):
    public = domain_dir / "public_html"
    state = domain_dir / ".polka-deploy"
    if not public.is_dir() or public.is_symlink() or state.is_symlink():
        raise ValueError("Invalid website layout")
    state.mkdir(mode=0o700, exist_ok=True)
    with (state / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with TemporaryDirectory(prefix="stage-", dir=state) as work_dir:
            stage = Path(work_dir)
            extract(payload, stage, version)
            deployed_rules = public / ".htaccess"
            deployed_wsgi = public / "site.wsgi"
            deployed_app = public / "_polka"
            if (not deployed_rules.is_file() or deployed_rules.is_symlink() or
                not deployed_wsgi.is_file() or deployed_wsgi.is_symlink() or
                not deployed_app.is_dir() or deployed_app.is_symlink()):
                raise ValueError("Install the initial Polka package before using this script")
            if deployed_rules.read_text().strip() != (stage / ".htaccess").read_text().strip():
                raise ValueError("Existing .htaccess differs from the package. Review it manually")

            backup = Path(mkdtemp(prefix="before-", dir=state))
            shutil.copy2(deployed_wsgi, backup / "site.wsgi")
            shutil.copy2(deployed_rules, backup / ".htaccess")
            os.replace(deployed_app, backup / "_polka")
            try:
                os.replace(stage / "_polka", deployed_app)
                os.replace(stage / "site.wsgi", deployed_wsgi)
                os.utime(deployed_wsgi)
                check_live(version)
            except BaseException:
                if deployed_app.exists():
                    os.replace(deployed_app, stage / "failed-app")
                os.replace(backup / "_polka", deployed_app)
                os.replace(backup / "site.wsgi", deployed_wsgi)
                raise
            print(f"Published {version}. Previous Polka files: {backup.name}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--sha256", required=True)
    if sys.argv[1:] == ["--forced-command"]:
        remote = shlex.split(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
        if len(remote) != 5 or remote[0] != "polka-deploy" or remote[1] != "--version" or remote[3] != "--sha256":
            parser.error("This key accepts only a Polka release")
        args = parser.parse_args(remote[1:])
    else:
        args = parser.parse_args()
    if not VERSION.fullmatch(args.version) or not HASH.fullmatch(args.sha256):
        parser.error("Expected a complete Git commit and archive SHA-256")
    payload = sys.stdin.buffer.read(MAX_ARCHIVE_BYTES + 1)
    if len(payload) > MAX_ARCHIVE_BYTES or hashlib.sha256(payload).hexdigest() != args.sha256:
        parser.error("Archive size or checksum mismatch")
    publish(Path.home() / "domains" / SITE, payload, args.version)
