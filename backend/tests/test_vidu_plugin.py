"""Offline packaging, integrity, compatibility and billing state checks."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from integrations import vidu_manager as manager
from tools.package_vidu import package


class PluginTests(TestCase):
    def setUp(self):
        # Match bridge_paths.DATA. Hosted Windows runners can supply an 8.3
        # alias in TEMP, while the plugin verifies canonical component paths.
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve(strict=True)
        self.enterContext(patch.object(manager, "HOME", self.root / "installed"))
        self.enterContext(patch.object(manager, "LEGACY", None))
        self.enterContext(patch.object(manager, "occupied", return_value=False))
        self.release = {"tag_name": "vidu-v1.0.0"}
        self.manifest = package("1.0.0", self.root)
        self.archive = (self.root / "vidu-v1.0.0.zip").read_bytes()

    def test_integrity_and_uninstall_preserve_billing_hold(self):
        with patch.object(manager, "asset", return_value=self.archive):
            manager.install(self.release, self.manifest)
        self.assertEqual(manager.pointer()["active"], self.manifest)
        manager.state().mkdir()
        hold = manager.state() / "billing-hold.dpapi"
        hold.write_bytes(b"pending")
        with self.assertRaises(ValueError):
            manager.describe("ignored")
        manager.manage(SimpleNamespace(operation="remove"))
        self.assertFalse(manager.pointer())
        self.assertEqual(hold.read_bytes(), b"pending")
        with patch.object(manager, "available") as latest:
            manager.ensure()
        latest.assert_not_called()

    def test_changed_component_is_rejected_before_launch(self):
        with patch.object(manager, "asset", return_value=self.archive):
            manager.install(self.release, self.manifest)
        worker = manager.folder(self.manifest) / "vidu_adapter" / "worker.py"
        worker.write_bytes(b"changed")
        with patch.object(manager.subprocess, "run") as launch:
            with self.assertRaisesRegex(ValueError, "damaged plugin"):
                manager.invoke(self.manifest, "check")
            launch.assert_not_called()

    def test_compatible_is_unchanged_and_failed_upgrade_does_not_switch(self):
        manager.switch(dict(active=self.manifest))
        with patch.object(manager, "available") as latest:
            manager.ensure()
            latest.assert_not_called()
        old = dict(self.manifest, maximum=0)
        manager.switch(dict(active=old))
        with (
            patch.object(manager, "available", return_value=(self.release, self.manifest)),
            patch.object(manager, "asset", return_value=b"damaged"),
        ):
            with self.assertRaises(ValueError):
                manager.ensure()
        self.assertEqual(manager.pointer()["active"], old)
        with (
            patch.object(manager, "available", return_value=(self.release, self.manifest)),
            patch.object(manager, "asset", return_value=self.archive),
        ):
            manager.ensure()
        self.assertEqual(manager.pointer()["previous"], old)

    def test_github_url_and_digest_must_both_match(self):
        name = "vidu-v1.0.0.zip"
        item = dict(
            state="uploaded",
            name=name,
            digest="sha256:" + self.manifest["digest"],
            browser_download_url=manager.RELEASES_URL + "/download/vidu-v1.0.0/" + name,
        )
        with patch.object(manager, "fetch", return_value=self.archive):
            self.assertEqual(manager.asset(dict(self.release, assets=[item]), name, 999999), self.archive)
            for change in [
                dict(digest="sha256:invalid"),
                dict(browser_download_url="http://untrusted.invalid"),
            ]:
                with self.assertRaises(ValueError):
                    manager.asset(dict(self.release, assets=[dict(item, **change)]), name, 999999)
