import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from zipfile import ZipFile

from scripts.package_sprinthost import build


@skipUnless(os.name == "posix", "SprintHost uses the POSIX deployment lock")
class SprintHostDeploymentTests(TestCase):
    def setUp(self):
        from deploy.sprinthost_push import publish

        self.publish = publish
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        root = Path(workspace.name)
        self.domain = root / "polka-nn.ru"
        self.public = self.domain / "public_html"
        self.public.mkdir(parents=True)
        self.old = "1" * 40
        self.new = "2" * 40
        previous = root / "previous.zip"
        candidate = root / "candidate.zip"
        build(previous, self.old)
        build(candidate, self.new)
        with ZipFile(previous) as archive:
            archive.extractall(self.public)
        self.previous_wsgi = (self.public / "site.wsgi").read_bytes() + b"\n# original WSGI\n"
        (self.public / "site.wsgi").write_bytes(self.previous_wsgi)
        self.rules = (self.public / ".htaccess").read_bytes()
        (self.public / "untouched.txt").write_text("outside Polka", encoding="utf-8")
        self.candidate = candidate.read_bytes()

    def version(self):
        return json.loads((self.public / "_polka/version.json").read_text(encoding="utf-8"))["version"]

    def test_installs_real_package_and_keeps_previous_release(self):
        def confirm(version):
            self.assertEqual(self.version(), version)
            self.assertNotEqual((self.public / "site.wsgi").read_bytes(), self.previous_wsgi)
            self.assertGreater((self.public / "_polka/public/maps.js").stat().st_size, 0)
            self.assertGreater((self.public / "_polka/public/vendor/maplibre-gl-6.23.0"
                                / "maplibre-gl-worker.mjs").stat().st_size, 0)

        self.publish(self.domain, self.candidate, self.new, check_live=confirm)
        self.assertEqual(self.version(), self.new)
        self.assertEqual((self.public / ".htaccess").read_bytes(), self.rules)
        self.assertEqual((self.public / "untouched.txt").read_text(), "outside Polka")
        prior = list((self.domain / ".polka-deploy").glob("before-*/_polka/version.json"))
        self.assertEqual(len(prior), 1)
        self.assertEqual(json.loads(prior[0].read_text())["version"], self.old)

    def test_restore_files_when_health_check_fails(self):
        def reject(version):
            self.assertEqual(self.version(), self.new)
            self.assertEqual(version, self.new)
            raise RuntimeError("simulated failed health check")

        with self.assertRaisesRegex(RuntimeError, "failed health check"):
            self.publish(self.domain, self.candidate, self.new, check_live=reject)
        self.assertEqual(self.version(), self.old)
        self.assertEqual((self.public / "site.wsgi").read_bytes(), self.previous_wsgi)
        self.assertEqual((self.public / ".htaccess").read_bytes(), self.rules)
        self.assertEqual((self.public / "untouched.txt").read_text(), "outside Polka")

    def test_wrong_version_does_not_replace_live_files(self):
        with self.assertRaisesRegex(ValueError, "version does not match"):
            self.publish(self.domain, self.candidate, "3" * 40,
                         check_live=lambda _: self.fail("should not check a mismatched release"))
        self.assertEqual(self.version(), self.old)
        self.assertEqual((self.public / "site.wsgi").read_bytes(), self.previous_wsgi)
