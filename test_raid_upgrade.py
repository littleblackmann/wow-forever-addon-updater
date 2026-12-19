from dataclasses import replace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import updater as u
import online


class RaidUpgradeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.addons = self.root / "AddOns"
        self.base = self.root / "baselines"
        self.base.mkdir()
        self.paths = ("BigWigs", "BigWigs_Core")
        for name in self.paths:
            path = self.addons / name
            path.mkdir(parents=True)
            (path / (name + ".toc")).write_text("## Version: v431.1\n")
        self.archive = self.base / "bigwigs-431.1.zip"
        self.archive.write_bytes(b"known")
        self.before = u.read_live(self.addons, self.paths)
        tree = sorted((n, hashlib.sha256(v).hexdigest()) for n, v in self.before.values())
        self.known = {self.archive.name: (hashlib.sha256(b"known").hexdigest(),
                                          hashlib.sha256(json.dumps(tree).encode()).hexdigest())}
        self.releases = {p.key: object() for p in u.RAID_PACKAGES}

    def retire(self, running=lambda: False):
        with patch.object(u, "verify_replacement"):
            u.retire_alert_set(self.addons, self.base, self.root / "backups", self.releases,
                               "16001", running, {"bigwigs": self.paths}, self.known, "BigWigs")

    def test_bound_sources_and_catalog(self):
        self.assertEqual(online.CATALOG_MIN_APP, "1.3.12")
        self.assertEqual(u.RURUTIA_COMBAT.source, "1721754/rurutiasa-combat")
        self.assertEqual(u.DUNGEON_NAV.source, "1833468/dungeon-maps-navigation")
        for pkg in u.RAID_PACKAGES:
            other = replace(pkg, source="999/unrelated")
            with self.assertRaises(u.SkipUpdate):
                u.archived_version(other, b"## Version: 1.0\n", {})
        for other in ("RurutiaSA_Combat-v3.1.9.zip", "RurutiaSA_Combat-v3.1.9-retail.zip"):
            with self.assertRaises(u.SkipUpdate):
                u.verified_release(replace(u.RURUTIA_COMBAT, verified_file=replace(
                    u.RURUTIA_COMBAT.verified_file, filename=other)), "1.60.1", None)
        with self.assertRaises(u.SkipUpdate):
            u.archived_version(u.RURUTIA_COMBAT, b"## Version: 1.2.8\n## X-RSAC-Product: retail\n", {})

    def test_recognizes_previous_hub_only(self):
        path = self.addons / "XiaoHeiAddonHub"
        path.mkdir()
        toc = path / "XiaoHeiAddonHub.toc"
        for ver, deps, expected in (("0.2.15", "KazBossTimers, BigWigs", True),
                                    ("0.2.18", "BigWigs, KazBossTimers", True),
                                    ("0.2.18", "KazBossTimers", False),
                                    ("0.2.19", "BigWigs, KazBossTimers", False)):
            toc.write_text(f"## OptionalDeps: {deps}\n## Version: {ver}\n")
            self.assertEqual(u.old_alert_hub(self.addons), expected)

    def test_requires_both_successors(self):
        self.releases.pop(u.DUNGEON_NAV.key)
        with self.assertRaisesRegex(u.SkipUpdate, "尚未"):
            self.retire()
        self.assertEqual(u.read_live(self.addons, self.paths), self.before)

    def test_keep_personal_edits(self):
        extra = self.addons / "BigWigs" / "private.lua"
        extra.write_bytes(b"test")
        with self.assertRaisesRegex(u.SkipUpdate, "個人修改"):
            self.retire()
        self.assertEqual(extra.read_bytes(), b"test")
        self.assertTrue(self.archive.exists())

    def test_keep_unverified_baseline(self):
        self.archive.write_bytes(b"mismatch")
        with self.assertRaisesRegex(u.SkipUpdate, "ZIP"):
            self.retire()
        self.assertEqual(u.read_live(self.addons, self.paths), self.before)

    def test_dependencies_protect_entire_group(self):
        folder = self.addons / "ThirdParty"
        folder.mkdir()
        (folder / "ThirdParty.toc").write_text("## RequiredDeps: BigWigs_Core\n")
        with self.assertRaisesRegex(u.SkipUpdate, "仍需要"):
            self.retire()
        self.assertEqual(u.read_live(self.addons, self.paths), self.before)

    def test_interrupted_moves_are_rolled_back(self):
        checks = iter((False, True))
        with self.assertRaisesRegex(u.SkipUpdate, "已還原"):
            self.retire(lambda: next(checks))
        self.assertEqual(u.read_live(self.addons, self.paths), self.before)
        self.assertEqual(self.archive.read_bytes(), b"known")

    def test_only_remove_matching_baseline(self):
        history = self.base / "bigwigs-401.zip"
        history.write_bytes(b"old")
        self.retire()
        self.assertFalse(self.archive.exists())
        self.assertFalse(any((self.addons / path).exists() for path in self.paths))
        self.assertEqual(history.read_bytes(), b"old")
