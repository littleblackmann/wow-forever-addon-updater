from pathlib import Path
from unittest.mock import patch
import json
import unittest
from dataclasses import replace
import build_share
import release_tools
import online
import updater as u
import test_updater as fixtures


class PublishingTests(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.InstallTests()
        self.f.setUp()
        self.app_patch=patch.object(u,'APP',self.f.root)
        self.app_patch.start()
        self.f.pkg=replace(self.f.pkg,archive=r'Sample-(\d+\.\d+)\.zip')
        raw, release=self.f.archive()
        self.f.run_sample(True,raw,release)
        hub=self.f.addons/'XiaoHeiAddonHub'
        hub.mkdir()
        (hub/'XiaoHeiAddonHub.toc').write_text('## Interface: 16001\n## Version: 0.1.11\nHub.lua\n')
        (hub/'Hub.lua').write_text('local value = 1\n')

    def tearDown(self):
        self.app_patch.stop()
        self.f.tearDown()

    def test_author_only_bundle_drops_local_patches(self):
        target=self.f.addons/'Sample/main.lua'
        original=target.read_bytes()
        target.write_bytes(original.replace(b'English',b'Chinese'))
        output=self.f.root/'bundle'
        with patch.object(u,'PACKAGES',(self.f.pkg,)):
            build_share.build_customizations(self.f.addons,self.f.baselines,output,include_local_patches=True)
            self.assertTrue((output/'sample/local.zip').is_file())
            build_share.build_customizations(self.f.addons,self.f.baselines,output)
        self.assertFalse((output/'sample/local.zip').exists(),'Stale translation must not be published again')
        self.assertEqual(json.loads((output/'manifest.json').read_text()),{})
        self.assertIn(b'Chinese', target.read_bytes())

    def test_failed_build_leaves_previous_complete_bundle_unchanged(self):
        output=self.f.root/'bundle'
        with patch.object(u,'PACKAGES',(self.f.pkg,)):
            build_share.build_customizations(self.f.addons,self.f.baselines,output)
            before={p.relative_to(output):p.read_bytes() for p in output.rglob('*') if p.is_file()}
            target=self.f.addons/'Sample/main.lua'
            target.write_bytes(target.read_bytes().replace(b'English',b'New translation'))
            missing=u.Package('missing','Missing','Missing','official/test','x')
            with patch.object(u,'PACKAGES',(self.f.pkg,missing)), self.assertRaises(Exception):
                build_share.build_customizations(self.f.addons,self.f.baselines,output,include_local_patches=True)
        self.assertEqual(before,{p.relative_to(output):p.read_bytes() for p in output.rglob('*') if p.is_file()})

    def test_catalog_only_does_not_require_everyone_to_upgrade_ui(self):
        bundle=self.f.root/'bundle'
        with patch.object(u,'PACKAGES',(self.f.pkg,)):
            build_share.build_customizations(self.f.addons,self.f.baselines,bundle)
            with patch.object(u,'CUSTOMIZATIONS',bundle),patch.object(online,'APP_VERSION','9.0.0'), patch.object(online,'CATALOG_MIN_APP','1.1.0'):
                output=self.f.root/'catalog-release'
                release_tools.prepare(output,None,catalog_only=True)
        catalog=json.loads((output/'catalog.json').read_text(encoding='utf-8'))
        self.assertEqual(catalog['minimum_app'],'1.1.0')
        self.assertFalse((output/'XiaoHeiForeverUpdater.exe').exists())

    def test_catalog_keeps_history_bytes_and_legacy_limit(self):
        import zipfile
        bundle = self.f.root / 'bundle'
        output = self.f.root / 'release'
        history = bytes(range(256)) * 200
        with patch.object(u, 'PACKAGES', (self.f.pkg,)):
            build_share.build_customizations(self.f.addons, self.f.baselines, bundle)
            (bundle / 'history.zip').write_bytes(history)
            with patch.object(u, 'CUSTOMIZATIONS', bundle):
                release_tools.prepare(output, None, catalog_only=True)
            payload = output / 'customizations.zip'
            self.assertLessEqual(payload.stat().st_size, 48 * 1024**2)
            with zipfile.ZipFile(payload) as archive:
                self.assertEqual(archive.getinfo('customizations/history.zip').compress_type, zipfile.ZIP_LZMA)
                self.assertEqual(archive.getinfo('customizations/hub.zip').compress_type, zipfile.ZIP_DEFLATED)
            files = online.unpacked_files(payload, (self.f.pkg,))
            self.assertEqual(files['customizations/history.zip'][1], history)

    def test_wrong_executable_version_cannot_be_published(self):
        output=self.f.root/'bad-release'
        with patch.object(release_tools,'embedded_version',return_value='1.0.0'):
            with self.assertRaises(u.SkipUpdate):release_tools.prepare(output,Path('old.exe'))
        self.assertFalse(output.exists())


class HubLoadOrderTests(unittest.TestCase):
    def test_hub_uses_one_raid_announcer(self):
        hub = Path(__file__).resolve().parent / "customizations" / "hub.zip"
        files = u.read_zip(hub, ("XiaoHeiAddonHub",))
        fields = u.toc_fields(u.archived_toc(files, "XiaoHeiAddonHub"))
        deps = set()
        for key in ("OptionalDeps", "Dependencies", "RequiredDeps", "Dep"):
            deps.update(fields.get(key, "").replace(",", " ").casefold().split())
        routes = files["xiaoheiaddonhub/routes.lua"][1].decode("utf-8")
        for pkg in u.LEGACY_RAID_PACKAGES:
            self.assertNotIn(pkg.anchor.casefold(), deps)
            self.assertNotIn(pkg.anchor, routes)
        for pkg, command in ((u.RURUTIA_COMBAT, "RSAC"), (u.DUNGEON_NAV, "DUNGEONNAV")):
            self.assertIn(pkg.anchor.casefold(), deps)
            self.assertIn(f'slash="{command}"', routes)


    def test_dungeon_alerts_use_author_sources_and_hub_commands(self):
        hub = Path(__file__).resolve().parent / "customizations" / "hub.zip"
        files = u.read_zip(hub, ("XiaoHeiAddonHub",))
        deps = u.toc_fields(u.archived_toc(files, "XiaoHeiAddonHub"))["OptionalDeps"].replace(",", " ").split()
        routes = files["xiaoheiaddonhub/routes.lua"][1].decode("utf-8")
        for pkg, source, command in (
            (u.FOREVER_BOSS_FRAMES, "1820854/forever-boss-frames", "FOREVERBOSSFRAMES"),
            (u.GTFO, "20697/gtfo", "GTFO"),
        ):
            with self.subTest(addon=pkg.anchor):
                self.assertEqual(pkg.source, source)
                self.assertIn(pkg, u.PACKAGES)
                self.assertIsNotNone(u.verified_release(pkg, "1.60.1", None))
                self.assertEqual(deps.count(pkg.anchor), 1)
                line = next(row for row in routes.splitlines() if row.strip().startswith(pkg.anchor + " = "))
                for token in ('area="battle"', f'slash="{command}"', 'argument="test"', 'settings="options"'):
                    self.assertIn(token, line)
        self.assertEqual(u.toc_names("GTFO")[1], "GTFO_Camelot.toc")


if __name__=='__main__':unittest.main()
