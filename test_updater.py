from dataclasses import replace
from pathlib import Path
from io import BytesIO
import hashlib
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import updater as u


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="永恆更新測試-")
        self.root = Path(self.temp.name)
        self.game = self.root / "朋友 遊戲"
        (self.game / "_forever_").mkdir(parents=True)
        (self.game / "_forever_/Wow.exe").write_bytes(b"test only")
        (self.game / ".build.info").write_text("Product!STRING:0|Active!DEC:1|Version!STRING:0\nwowf|1|1.60.1.12345\n")
        self.addons = self.game / "_forever_/Interface/AddOns"
        self.baselines = self.root / "基準"
        self.backups = self.root / "備份"
        self.pkg = u.Package("sample", "測試插件", "Sample", "official/test", "", ("Sample_Options",))
        self.custom = self.root / "customizations"
        self.custom.mkdir()
        self.custom_patch = patch.object(u, "CUSTOMIZATIONS", self.custom)
        self.custom_patch.start()

    def tearDown(self):
        self.custom_patch.stop()
        self.temp.cleanup()


    def test_raid_sources_and_game_token(self):
        self.assertEqual(u.toc_load_files("Init_[Game].lua"), ("Init_Camelot.lua",))
        self.assertEqual([u.verified_release(pkg, "1.60.1", None).version for pkg in u.RAID_PACKAGES],
                         ["1.2.8", "2.9.6"])
        for p in u.RAID_PACKAGES:
            self.assertIn(p, u.PACKAGES)
        for p in u.LEGACY_RAID_PACKAGES:
            self.assertNotIn(p, u.PACKAGES)
            with self.assertRaises(u.SkipUpdate):
                u.archived_version(p, b"## Version: 1.0\n## X-Curse-Project-ID: 999\n", {})
        self.assertFalse(set(u.DBM_FOLDERS) & {p.key for p in u.PACKAGES})

    def test_raid_pack_requires_compatible_bigwigs(self):
        folder = self.addons / "BigWigs"
        folder.mkdir(parents=True)
        files = {"bigwigs_forever/bigwigs_forever.toc": (
            "BigWigs_Forever/BigWigs_Forever.toc", b"## Dependencies: BigWigs\n## X-BigWigs-Minimum: 431\n")}
        for version in ("430.9", "431.1"):
            (folder / "BigWigs.toc").write_text("## X-Curse-Project-ID: 2382\n## Version: v" + version)
            if version.startswith("430"):
                with self.assertRaisesRegex(u.SkipUpdate, "431"):
                    u.validate_dependencies(files, self.addons, ("BigWigs_Forever",))
            else:
                u.validate_dependencies(files, self.addons, ("BigWigs_Forever",))

    def test_manual_dbm_is_not_repeatedly_removed(self):
        self.assertFalse(u.managed_dbm(self.addons, {}))
        folder = self.addons / "XiaoHeiAddonHub"
        folder.mkdir(parents=True)
        for ver in ("0.2.14", "0.2.15"):
            (folder / "XiaoHeiAddonHub.toc").write_text("## OptionalDeps: DBM-Core, Details\n## Version: " + ver)
            self.assertEqual(u.managed_dbm(self.addons, {}), ver == "0.2.14")
        self.assertTrue(u.managed_dbm(self.addons, {"dbm": "old"}))
        self.assertTrue(u.managed_dbm(self.addons, {"dbm-pending": "old"}))

    def test_dbm_removal_is_guarded_and_restores_every_folder(self):
        group = {"dbm": ("DBM-Core", "DBM-GUI")}
        for name in group["dbm"]:
            folder = self.addons / name
            folder.mkdir(parents=True)
            (folder / (name + ".toc")).write_bytes(b"## Version: 1.0\n")
        snapshot = u.read_live(self.addons, group["dbm"])
        tree = sorted((n, hashlib.sha256(v).hexdigest()) for n, v in snapshot.values())
        self.baselines.mkdir()
        archive = self.baselines / "dbm-1.0.zip"
        archive.write_bytes(b"old")
        known = {archive.name: (hashlib.sha256(b"old").hexdigest(),
                                hashlib.sha256(u.json.dumps(tree).encode()).hexdigest())}
        releases = {p.key: object() for p in u.RAID_PACKAGES}
        def retire(running=lambda: False, release=releases):
            u.retire_dbm(self.addons, self.baselines, self.backups, release, "16001", running)
        with patch.object(u, "verify_replacement"), patch.object(u, "DBM_FOLDERS", group), \
                patch.object(u, "DBM_ORIGINALS", known):
            with self.assertRaisesRegex(u.SkipUpdate, "尚未"):
                retire(release={})
            extra = folder / "personal.lua"
            extra.write_bytes(b"keep")
            with self.assertRaisesRegex(u.SkipUpdate, "個人修改"):
                retire()
            extra.unlink()
            dep = self.addons / "Dependent"
            dep.mkdir()
            toc = dep / "Dependent.toc"
            toc.write_bytes(b"## RequiredDeps: DBM-Core\n")
            with self.assertRaisesRegex(u.SkipUpdate, "仍需要"):
                retire()
            toc.write_bytes(b"## OptionalDeps: DBM-Core\n")
            calls = iter((False, True))
            with self.assertRaisesRegex(u.SkipUpdate, "已還原"):
                retire(lambda: next(calls))
            self.assertEqual(u.read_live(self.addons, group["dbm"]), snapshot)
            self.assertEqual(archive.read_bytes(), b"old")
            retire()
            self.assertFalse(archive.exists())
            self.assertTrue(all(not (self.addons / name).exists() for name in group["dbm"]))

    def test_details_forever_identity_and_release(self):
        release = u.verified_release(u.DETAILS, "1.60.1", None)
        toc = b"## X-Curse-Project-ID: 61284\n## Version: #Details.20261210.15472.172\n"
        self.assertEqual(u.archived_version(u.DETAILS, toc, {}), release.version)
        self.assertEqual(len(u.DETAILS.managed_folders), 8)
        self.assertIsNone(u.verified_release(u.DETAILS, "1.60.0", None))
        for invalid in (toc.replace(b"61284", b"61285"), toc.replace(b"Details.", b"Other.")):
            with self.assertRaises(u.SkipUpdate):
                u.archived_version(u.DETAILS, invalid, {})
        with self.assertRaises(u.SkipUpdate):
            u.archived_version(self.pkg, toc, {})

    def test_meter_retirement_rejects_changed_files_and_dependencies(self):
        folder = self.addons / "SkillDamageMeter"
        folder.mkdir(parents=True)
        own = folder / "notes.txt"
        own.write_bytes(b"mine")
        def retire():
            u.retire_skill_meter(self.addons, self.baselines, self.backups, None, "16001", lambda: False)
        with patch.object(u, "verify_replacement"):
            with self.assertRaisesRegex(u.SkipUpdate, "個人修改"):
                retire()
            other = self.addons / "Dependent"
            other.mkdir()
            (other / "Dependent.toc").write_bytes(b"## RequiredDeps: SkillDamageMeter\n")
            with self.assertRaisesRegex(u.SkipUpdate, "仍需要"):
                retire()
        self.assertEqual(own.read_bytes(), b"mine")

    def test_meter_retirement_reverts_if_client_opens(self):
        folder = self.addons / "SkillDamageMeter"
        folder.mkdir(parents=True)
        (folder / "a").write_bytes(b"old")
        self.baselines.mkdir()
        archive = self.baselines / "skillmeter-1.5.0.zip"
        archive.write_bytes(b"original")
        import json
        tree = json.dumps([("SkillDamageMeter/a", hashlib.sha256(b"old").hexdigest())]).encode()
        calls = iter([False, True])
        with patch.object(u, "verify_replacement"), \
                patch.object(u, "SKILL_METER_TREE", hashlib.sha256(tree).hexdigest()), \
                patch.object(u, "SKILL_METER_ZIP", hashlib.sha256(b"original").hexdigest()):
            with self.assertRaises(u.SkipUpdate):
                u.retire_skill_meter(self.addons, self.baselines, self.backups, None, "16001", lambda: next(calls))
        self.assertEqual((folder / "a").read_bytes(), b"old")
        self.assertEqual(archive.read_bytes(), b"original")

    def test_meter_is_kept_when_details_download_fails(self):
        old = self.addons / "SkillDamageMeter"
        old.mkdir(parents=True)
        (old / "a").write_bytes(b"old")
        (self.addons / "XiaoHeiAddonHub").mkdir()
        with patch.object(u, "PACKAGES", (u.DETAILS,)), \
                patch.object(u, "find_release", side_effect=u.SkipUpdate("offline")):
            result = u.update_packages(True, lambda *row: None, self.addons, self.backups,
                                       self.baselines, lambda: False, "1.60.1", "16001")
        self.assertEqual(result[2], 2)
        self.assertEqual((old / "a").read_bytes(), b"old")

    def archive(self, version="1.0", extra=None, interface="16001", dep=""):
        contents = {}
        for folder in self.pkg.managed_folders:
            contents[f"{folder}/{folder}.toc"] = f"## Interface: {interface}\n## Version: {version}\n## Dependencies: {dep}\nmain.lua\n".encode()
            contents[f"{folder}/main.lua"] = b'local label = "English"\nlocal value = 1\n'
        contents.update(extra or {})
        stream = BytesIO()
        with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in contents.items():
                # Repeated fixture builds must not look like author repacks
                # merely because the wall clock crossed a ZIP timestamp tick.
                z.writestr(zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0)),
                           data, compress_type=zipfile.ZIP_DEFLATED)
        raw = stream.getvalue()
        return raw, u.Release(version, "https://example.invalid/official.zip", len(raw), "sha256:" + hashlib.sha256(raw).hexdigest())

    def run_sample(self, apply, raw, release, running=lambda: False):
        rows = []
        with patch.object(u, "PACKAGES", (self.pkg,)), patch.object(u, "fetch", return_value=raw), \
                patch.object(u, "find_release", return_value=release):
            result = u.run_updates(apply, lambda *r: rows.append(r), game=self.game,
                                   baselines=self.baselines, backups=self.backups, running=running)
        return result, rows

    def test_validate_each_allowed_text_locale_and_require_zh_tw(self):
        toc = b"## Interface: 16001\n## Version: 1.0\nLocales\\[TextLocale].lua [AllowLoadTextLocale deDE, zhTW]\n"
        files = {"sample/sample.toc": ("Sample/Sample.toc", toc),
                 "sample/locales/dede.lua": ("Sample/Locales/deDE.lua", b""),
                 "sample/locales/zhtw.lua": ("Sample/Locales/zhTW.lua", b"")}
        u.validate_package(files, self.pkg, ("Sample",), "16001", "1.0")
        del files["sample/locales/zhtw.lua"]
        with self.assertRaisesRegex(u.SkipUpdate, "zhTW"):
            u.validate_package(files, self.pkg, ("Sample",), "16001", "1.0")

    def test_invalid_or_unbounded_text_locale_never_skips_file_checks(self):
        for suffix in ("", " [AllowLoadTextLocale ]", " [AllowLoadTextLocale ../x]", " [AllowLoadTextLocale deDE,]"):
            with self.assertRaises(u.SkipUpdate):
                u.toc_load_files("Locales/[TextLocale].lua" + suffix)
        self.assertEqual(u.toc_load_files("main.lua [AllowLoadGameType vanilla]"), ("main.lua",))

    def test_raid_adds_forever_module_to_two_folder_install(self):
        (self.addons / "XiaoHeiAddonHub").mkdir(parents=True)
        # Historical catalog entries remain supported by the updater.
        pkg = u.Package("dbm-raid", "DBM", "DBM-Raids-Vanilla", "DeadlyBossMods/DBM-Vanilla",
                        r"DBM-Vanilla_Forever-(r\d+)\.zip", ("DBM-Azeroth", "DBM-Raids-Forever"))
        self.assertEqual(pkg.managed_folders, ("DBM-Raids-Vanilla", "DBM-Azeroth", "DBM-Raids-Forever"))
        self.pkg = replace(pkg, folders=("DBM-Azeroth",))
        self.assertEqual(self.run_sample(True, *self.archive("r837"))[0][2], 0)
        self.pkg = pkg
        raw, release = self.archive("r841")
        self.assertEqual(self.run_sample(True, raw, release)[0], (1, 1, 0))
        self.assertTrue((self.addons / "DBM-Raids-Forever/main.lua").is_file())
        self.assertEqual(self.run_sample(True, raw, release)[0], (0, 0, 0))

    def test_bugsack_needs_collector_even_with_optional_load_order(self):
        (self.addons / "XiaoHeiAddonHub").mkdir(parents=True)
        self.pkg = next(p for p in u.PACKAGES if p.key == "bugsack")
        raw, release = self.archive()
        result, rows = self.run_sample(True, raw, release)
        self.assertEqual(result[2], 1)
        self.assertIn("!BugGrabber", rows[0][-1])
        self.assertFalse((self.addons / "BugSack").exists())
        (self.addons / "!BugGrabber").mkdir()
        (self.addons / "!BugGrabber/!BugGrabber.toc").write_text("## Interface: 16001\n")
        self.assertEqual(self.run_sample(True, raw, release)[0], (1, 1, 0))

    def test_folder_forms_and_wrong_client(self):
        for path in (self.game, self.game / "_forever_", self.addons, self.addons.parent):
            self.assertEqual(u.resolve_game(path), self.game)
        (self.game / ".build.info").write_text("Product|Active|Version\nwow|1|12.0.0.100\n")
        with self.assertRaises(u.SkipUpdate): u.resolve_game(self.game)

    def test_check_empty_client_has_no_writes(self):
        raw, release = self.archive()
        before = {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        result, rows = self.run_sample(False, raw, release)
        self.assertEqual(result, (0, 2, 0))  # sample + bundled hub
        self.assertIn("可安裝", rows[0][-1])
        after = {str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_new_install_downloads_complete_package_and_keeps_zip(self):
        raw, release = self.archive()
        result, rows = self.run_sample(True, raw, release)
        self.assertEqual(result[0], 1)
        self.assertEqual((self.baselines / "sample-1.0.zip").read_bytes(), raw)
        self.assertTrue((self.addons / 'Sample_Options/main.lua').is_file())
        self.assertIn('已安裝', rows[0][-1])

    def test_running_game_refused_before_any_write(self):
        raw, release = self.archive()
        with self.assertRaises(u.SkipUpdate): self.run_sample(True, raw, release, lambda: True)
        self.assertFalse(self.addons.exists())
        self.assertFalse(self.baselines.exists())

    def test_bad_archive_and_dependency_refused(self):
        for options in ({'interface': '110000'}, {'dep': 'MissingDependency'}, {'extra': {'../escape.txt': b'evil'}}):
            raw, release = self.archive(**options)
            result, rows = self.run_sample(True, raw, release)
            self.assertEqual(result[0], 0)
            self.assertFalse((self.addons / 'Sample').exists())

    def test_existing_customization_survives_update_without_git(self):
        raw, release = self.archive()
        self.run_sample(True, raw, release)
        changed = self.addons / 'Sample/main.lua'
        changed.write_bytes(b'local label = "Traditional Chinese"\nlocal value = 1\n')
        fresh, rel = self.archive('1.1', {'Sample/main.lua': b'local label = "English"\nlocal value = 2\n'})
        with patch.object(u.shutil, 'which', return_value=None):
            result, rows = self.run_sample(True, fresh, rel)
        self.assertEqual(result[0], 1, rows)
        self.assertEqual(changed.read_bytes(), b'local label = "Traditional Chinese"\nlocal value = 2\n')

    def test_success_deletes_only_this_updates_replaced_files(self):
        raw, release = self.archive()
        self.run_sample(True, raw, release)
        history = self.backups / 'older-backup'
        history.mkdir()
        (history / 'keep.lua').write_bytes(b'retain old history')
        other = self.baselines / 'other-1.0.zip'
        other.write_bytes(b'unrelated archive')
        fresh, rel = self.archive('1.1')

        result, rows = self.run_sample(True, fresh, rel)

        self.assertEqual(result[0], 1, rows)
        self.assertIn('舊版已刪除', rows[0][-1])
        self.assertEqual(u.installed_version(self.addons, self.pkg), '1.1')
        self.assertFalse((self.baselines / 'sample-1.0.zip').exists())
        self.assertEqual((self.baselines / 'sample-1.1.zip').read_bytes(), fresh)
        self.assertEqual(list(self.backups.iterdir()), [history])
        self.assertEqual((history / 'keep.lua').read_bytes(), b'retain old history')
        self.assertEqual(other.read_bytes(), b'unrelated archive')

    def test_cleanup_rejects_a_directory_outside_the_expected_parent(self):
        self.backups.mkdir()
        other = self.root / 'outside'
        other.mkdir()
        child = other / 'file'
        child.write_bytes(b'keep')
        with self.assertRaises(OSError):
            u.delete_replaced_file(other, self.backups, directory=True)
        self.assertEqual(child.read_bytes(), b'keep')

    def test_conflict_preserves_live_plugin(self):
        raw, release = self.archive()
        self.run_sample(True, raw, release)
        changed = self.addons / 'Sample/main.lua'
        changed.write_bytes(b'local label = "My label"\nlocal value = 1\n')
        fresh, rel = self.archive('1.1', {'Sample/main.lua': b'local label = "New upstream label"\nlocal value = 1\n'})
        with patch.object(u.shutil, 'which', return_value=None): result, rows = self.run_sample(True, fresh, rel)
        self.assertEqual(result[0], 0, rows)
        self.assertIn('衝突', rows[0][-1])
        self.assertIn(b'My label', changed.read_bytes())

    def test_install_failure_rolls_back_new_and_old_folders(self):
        raw, release = self.archive()
        self.run_sample(True, raw, release)
        before = u.read_live(self.addons, self.pkg.managed_folders)
        fresh, rel = self.archive('1.1')
        original_rename = Path.rename
        def fail_one(path, target):
            if path.name == 'Sample_Options' and path.parent.name == 'new': raise OSError('simulated failure')
            return original_rename(path, target)
        with patch.object(Path, 'rename', fail_one): result, rows = self.run_sample(True, fresh, rel)
        self.assertEqual(result[0], 0)
        self.assertEqual(u.read_live(self.addons, self.pkg.managed_folders), before)
        self.assertEqual((self.baselines / 'sample-1.0.zip').read_bytes(), raw)

    def test_same_version_can_fill_missing_modules(self):
        raw, release = self.archive()
        self.run_sample(True, raw, release)
        # Move just one module aside to simulate a partially installed package.
        (self.addons / 'Sample_Options').rename(self.root / 'module-off')
        with patch.object(u, 'delete_replaced_file'): result, rows = self.run_sample(True, raw, release)
        self.assertEqual(result[0], 1, rows)
        self.assertTrue((self.addons / 'Sample_Options/main.lua').is_file())
        self.assertTrue((self.baselines / 'sample-1.0.zip').is_file())

    def test_no_baseline_same_version_is_recovered_without_overwrite(self):
        raw, release = self.archive()
        self.run_sample(True, raw, release)
        (self.baselines / 'sample-1.0.zip').rename(self.root / 'archive-off.zip')
        (self.addons / 'Sample/main.lua').write_bytes(b'local personal = true\n')
        with patch.object(u, 'delete_replaced_file'): result, rows = self.run_sample(True, raw, release)
        self.assertEqual(result[0], 1, rows)
        self.assertEqual((self.addons / 'Sample/main.lua').read_bytes(), b'local personal = true\n')
        self.assertEqual((self.baselines / 'sample-1.0.zip').read_bytes(), raw)

    def test_different_clients_have_separate_baselines_and_settings(self):
        other = self.game.with_name('另一個遊戲')
        self.assertNotEqual(u.baseline_location(self.game), u.baseline_location(other))
        settings = self.root / 'settings.json'
        u.remember_game(self.game, settings)
        self.assertEqual(u.remembered_game(settings), self.game)

    def test_excluded_addons_not_planned(self):
        names = {p.anchor for p in u.PACKAGES}
        self.assertTrue(names.isdisjoint({'RXPGuides', 'AmobiCompanion', 'ForeverQuestPins'}))

    def test_newer_local_version_is_not_downgraded_by_stale_author_metadata(self):
        raw, release = self.archive('1.1')
        self.run_sample(True, raw, release)
        before = u.read_live(self.addons, self.pkg.managed_folders)
        old, older_release = self.archive('1.0')
        result, rows = self.run_sample(True, old, older_release)
        self.assertEqual(result[0], 0)
        self.assertEqual(rows[0][-1], '保留較新本機版本')
        self.assertEqual(u.read_live(self.addons, self.pkg.managed_folders), before)

    def test_windows_duplicated_cr_does_not_block_localized_version_update(self):
        base=b'## Title: Test\n## Notes: Original\n## Version: 1.0\n'
        local=base.replace(b'## Notes:',b'## Title-zhTW: Localized\n## Notes:').replace(
            b'## Version:',b'## Notes-zhTW: Localized notes\n## Version:').replace(b'\n',b'\r\r\n')
        fresh=base.replace(b'1.0',b'1.1').replace(b'\n',b'\r\n')
        result=u.merge_text(base,local,fresh,self.root,'Sample/Sample.toc')
        self.assertIn(b'## Title-zhTW: Localized',result)
        self.assertIn(b'## Version: 1.1',result)
        self.assertNotIn(b'\r\r\n',result)


class EmbeddedForeverCoreTests(unittest.TestCase):
    def setUp(self):
        self.fixture = InstallTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        self.fixture.pkg = next(pkg for pkg in u.PACKAGES if pkg.key == 'shortest')

    def embedded_archive(self, *, missing_script=None, declare_scripts=True):
        anchor = self.fixture.pkg.anchor
        scripts = ('Core/Loader.lua', 'Begin.lua', 'Core.lua', 'End.lua')
        toc = '## Interface: 16001\n## Version: 1.43.9\n## X-Forever-Core-Embed: 1\nmain.lua\n'
        if declare_scripts:
            toc += ''.join(f'Libs/ForeverCore/{script}\n' for script in scripts)
        stream = BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr(f'{anchor}/{anchor}.toc', toc)
            archive.writestr(f'{anchor}/main.lua', 'return true\n')
            for script in scripts:
                if script != missing_script:
                    archive.writestr(f'{anchor}/Libs/ForeverCore/{script}', 'return true\n')
        raw = stream.getvalue()
        return raw, u.Release('1.43.9', 'https://example.invalid/new.zip', len(raw))

    def test_fresh_install_needs_no_standalone_core_and_rechecks_cleanly(self):
        f = self.fixture
        raw, release = self.embedded_archive()
        result, rows = f.run_sample(True, raw, release)
        self.assertEqual(result[0], 1, rows)
        self.assertFalse((f.addons/'ForeverCore').exists())
        self.assertEqual((f.baselines/'shortest-1.43.9.zip').read_bytes(), raw)
        for apply in (False, True):
            result, rows = f.run_sample(apply, raw, release)
            self.assertEqual(result[:2], (0, 1), rows)  # The fixture has no bundled hub.
            self.assertEqual(rows[0][-1], '已是最新')

    def test_legacy_upgrade_leaves_standalone_core_and_its_personal_files(self):
        f = self.fixture
        raw, release = f.archive('1.43.2')
        self.assertEqual(f.run_sample(True, raw, release)[0][0], 1)
        extra = f.addons/'ForeverCore/personal.lua'
        extra.write_bytes(b'return true')
        before = u.read_live(f.addons, ('ForeverCore',))
        raw, release = self.embedded_archive()
        result, rows = f.run_sample(True, raw, release)
        self.assertEqual(result[0], 1, rows)
        self.assertEqual(u.read_live(f.addons, ('ForeverCore',)), before)
        self.assertEqual(u.installed_version(f.addons, f.pkg), '1.43.9')
        self.assertFalse((f.baselines/'shortest-1.43.2.zip').exists())

    def test_incomplete_embedded_core_is_rejected(self):
        f = self.fixture
        for options in ({'missing_script': 'Begin.lua'}, {'declare_scripts': False}):
            with self.subTest(**options):
                raw, release = self.embedded_archive(**options)
                result, rows = f.run_sample(True, raw, release)
                self.assertEqual(result[0], 0, rows)
                self.assertIn('ForeverCore', rows[0][-1])
                self.assertFalse((f.addons/f.pkg.anchor).exists())
                self.assertFalse((f.baselines/'shortest-1.43.9.zip').exists())

    def core_archive(self, version, project='1796337'):
        stream = BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('ForeverCore/ForeverCore.toc',
                             f'## Interface: 16001\n## Version: {version}\n## X-Curse-Project-ID: {project}\nmain.lua\n')
            archive.writestr('ForeverCore/main.lua', f'return "{version}"\n')
        raw = stream.getvalue()
        return raw, u.Release(version, f'https://example.invalid/forevercore-{version}.zip', len(raw))

    def test_one_click_updates_retained_core_after_shortest_switches_to_embedded(self):
        f = self.fixture
        core_old, old_release = self.core_archive('1.15.1')
        with zipfile.ZipFile(BytesIO(core_old)) as archive:
            contents = {name: archive.read(name) for name in archive.namelist()}
        bundled, bundled_release = f.archive('1.43.2', contents)
        self.assertEqual(f.run_sample(True, bundled, bundled_release)[0][0], 1)
        core_new, new_release = self.core_archive('1.15.6')
        fresh, release = self.embedded_archive()
        release = replace(release, url='https://example.invalid/shortest.zip')
        archives = {item.url: raw for item, raw in ((old_release, core_old), (new_release, core_new), (release, fresh))}
        def find(pkg, _patch, version=None):
            if pkg is u.FOREVER_CORE:
                return old_release if version == '1.15.1' else new_release
            return release
        with patch.object(u, 'PACKAGES', (f.pkg,)), patch.object(u, 'find_release', side_effect=find), \
                patch.object(u, 'fetch', side_effect=lambda url, _: archives[url]):
            args = dict(game=f.game, baselines=f.baselines, backups=f.backups, running=lambda: False)
            rows = []
            result = u.run_updates(True, lambda *row: rows.append(row), **args)
            self.assertEqual(result[0], 2, rows)
            repeat = u.run_updates(False, lambda *row: rows.append(row), **args)
            self.assertEqual(repeat[:2], (0, 1), rows)  # The fixture has no bundled hub.
        self.assertEqual(u.installed_version(f.addons, u.FOREVER_CORE), '1.15.6')
        self.assertEqual((f.baselines/'forevercore-1.15.6.zip').read_bytes(), core_new)

    def test_other_addon_named_forever_core_is_preserved(self):
        f = self.fixture
        core, _ = self.core_archive('1.15.1', project='12345')
        with zipfile.ZipFile(BytesIO(core)) as archive:
            archive.extractall(f.addons)
        before = u.read_live(f.addons, (u.FOREVER_CORE.anchor,))
        raw, release = self.embedded_archive()
        result, rows = f.run_sample(True, raw, release)
        self.assertEqual(result[0], 1, rows)
        row = next(row for row in rows if row[0] == u.FOREVER_CORE.label)
        self.assertIn('無法確認', row[-1])
        self.assertEqual(u.read_live(f.addons, (u.FOREVER_CORE.anchor,)), before)


class IntegerReleaseTests(unittest.TestCase):
    def test_integer_release_order_and_invalid_versions(self):
        self.assertEqual(u.version_name("v853"), "853")
        self.assertGreater(u.version_order("853"), u.version_order("852"))
        self.assertGreater(u.version_order("346"), u.version_order("345"))
        self.assertEqual(u.version_order("r272"), ((272,), ""))
        for bad in ("853-beta", "../853", "1.2.3.4.5", ""):
            with self.assertRaises(u.SkipUpdate):
                u.version_name(bad)


if __name__ == '__main__':
    unittest.main()
