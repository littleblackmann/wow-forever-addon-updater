from dataclasses import replace
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import online as o
import updater as u
import self_update
import test_updater as fixtures


class OnlineTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.InstallTests()
        self.fixture.setUp()
        self.f = self.fixture
        self.f.pkg = replace(self.f.pkg, archive=r'Sample-(\d+\.\d+)\.zip')
        self.cache_patch = patch.object(o, 'CACHE', self.f.root / 'online')
        self.cache_patch.start()

    def tearDown(self):
        self.cache_patch.stop()
        self.fixture.tearDown()

    def bundle(self, revision, label=b'Chinese one', hub_comment=b''):
        raw, _ = self.f.archive()
        with zipfile.ZipFile(BytesIO(raw)) as z:
            original = z.read('Sample/main.lua')
        inner = {}
        for name, contents in [('base', original), ('local', original.replace(b'English', label))]:
            buf = BytesIO()
            with zipfile.ZipFile(buf, 'w') as z: z.writestr('Sample/main.lua', contents)
            inner[f'customizations/sample/{name}.zip'] = buf.getvalue()
        hub_buf = BytesIO()
        # Minimal complete hub fixture, intentionally no dependency on the live game.
        with zipfile.ZipFile(hub_buf, 'w') as z:
            z.writestr('XiaoHeiAddonHub/XiaoHeiAddonHub.toc', b'## Interface: 16001\n## Version: 0.1.11\nHub.lua\n')
            z.writestr('XiaoHeiAddonHub/Hub.lua', b'local value = 1\n' + hub_comment)
        inner['customizations/hub.zip'] = hub_buf.getvalue()
        stream = BytesIO()
        with zipfile.ZipFile(stream, 'w') as z:
            for name, contents in inner.items(): z.writestr(name, contents)
        payload = stream.getvalue()
        manifest = json.dumps({'schema': 1, 'revision': revision, 'minimum_app': '1.1.0',
                               'packages': [self.f.pkg.catalog_row()],
                               'customizations': {'name': 'customizations.zip', 'sha256': hashlib.sha256(payload).hexdigest()}}).encode()
        docs = {'catalog.json': manifest, 'customizations.zip': payload}
        release = {'tag_name': 'catalog', 'assets': [
            {'name': name, 'size': len(contents), 'digest': 'sha256:' + hashlib.sha256(contents).hexdigest(),
             'browser_download_url': f'https://github.com/{o.REPOSITORY}/releases/download/catalog/{name}'}
            for name, contents in docs.items()]}
        return docs, release

    def sync(self, revision='one', label=b'Chinese one', hub_comment=b''):
        docs, release = self.bundle(revision, label, hub_comment)
        def fetch(url, limit): return docs[url.rsplit('/', 1)[1]]
        with patch.object(o, 'release', return_value=release), patch.object(u, 'fetch', side_effect=fetch):
            result = o.sync_catalog()
        self.assertIsNotNone(result.identity, result.note)
        return result

    def install(self, catalog):
        raw, release = self.f.archive()
        rows = []
        with patch.object(u, 'find_release', return_value=release), patch.object(u, 'fetch', return_value=raw):
            result = u.run_updates(True, lambda *row: rows.append(row), game=self.f.game,
                                   backups=self.f.backups, baselines=self.f.baselines,
                                   running=lambda: False, catalog=catalog)
        return result, rows

    def test_verified_catalog_and_offline_cached_fallback(self):
        first = self.sync()
        with patch.object(o, 'release', side_effect=OSError('offline')):
            offline = o.sync_catalog()
        self.assertEqual(first.identity, offline.identity)
        self.assertIn('離線', offline.note)
        self.assertEqual(offline.packages[0].anchor, 'Sample')

    def test_local_catalog_pin_does_not_fetch_or_fall_back_to_public(self):
        candidate = self.sync()
        pointer = o.CACHE / 'local-catalog.txt'
        pointer.write_text(candidate.identity, encoding='ascii')
        with patch.object(o, 'release') as release:
            self.assertEqual(o.sync_catalog().identity, candidate.identity)
            pointer.write_text('invalid', encoding='ascii')
            with self.assertRaises(u.SkipUpdate):
                o.sync_catalog()
            release.assert_not_called()

    def test_bad_download_does_not_replace_last_good_catalog(self):
        good = self.sync()
        docs, release = self.bundle('two')
        with patch.object(o, 'release', return_value=release), \
                patch.object(u, 'fetch', side_effect=lambda url, _: docs['catalog.json'] if url.endswith('catalog.json') else b'corrupt'):
            result = o.sync_catalog()
        self.assertEqual(result.identity, good.identity)
        self.assertEqual((o.CACHE / 'active.txt').read_text(), good.identity)

    def test_tampered_cache_falls_back_to_embedded(self):
        good = self.sync()
        (good.customizations / 'hub.zip').write_bytes(b'changed')
        with patch.object(o, 'release', side_effect=OSError('offline')):
            result = o.sync_catalog()
        self.assertIsNone(result.identity)

    def test_manifest_rejects_path_escape_excluded_and_incompatible_version(self):
        docs, _ = self.bundle('one')
        data = json.loads(docs['catalog.json'])
        for anchor in ('../escape', 'ForeverQuestPins', 'Sample/Other'):
            data['packages'][0]['anchor'] = anchor
            with self.assertRaises(u.SkipUpdate): o.parse_catalog(json.dumps(data).encode())
        data['packages'][0]['anchor'] = 'Sample'
        data['minimum_app'] = '99.0.0'
        with self.assertRaises(u.SkipUpdate): o.parse_catalog(json.dumps(data).encode())

    def test_catalog_accepts_only_the_intended_bang_anchor(self):
        docs, _ = self.bundle('one')
        data = json.loads(docs['catalog.json'])
        pkg = next(p for p in u.PACKAGES if p.key == 'buggrabber')
        data['packages'] = [pkg.catalog_row()]
        self.assertEqual(o.parse_catalog(json.dumps(data).encode())[1][0].anchor, '!BugGrabber')
        self.assertIn('%21BugGrabber', u.verified_release(pkg, '1.60.1', None).url)
        for change in ({'key': '!BugGrabber'}, {'anchor': '!Other'}, {'source': '42/other'},
                       {'folders': ['!Other']}, {'anchor': '!BugGrabber/../Other'}):
            data['packages'] = [dict(pkg.catalog_row(), **change)]
            with self.assertRaises(u.SkipUpdate):
                o.parse_catalog(json.dumps(data).encode())

    def test_new_translation_and_hub_update_preserve_personal_changes(self):
        one = self.sync()
        result, rows = self.install(one)
        self.assertEqual(result, (2, 2, 0), rows)
        target = self.f.addons / 'Sample/main.lua'
        target.write_bytes(target.read_bytes().replace(b'value = 1', b'value = 9'))
        two = self.sync('two', b'Chinese two', b'-- new hub feature\n')
        with patch.object(u.shutil, 'which', return_value=None):
            result, rows = self.install(two)
        self.assertEqual(result, (2, 2, 0), rows)
        self.assertEqual(target.read_bytes(), b'local label = "Chinese two"\nlocal value = 9\n')
        self.assertIn(b'new hub feature', (self.f.addons / 'XiaoHeiAddonHub/Hub.lua').read_bytes())
        self.assertFalse(any(self.f.backups.glob('hub-*')))
        result, rows = self.install(two)
        self.assertEqual(result, (0, 0, 0), rows)

    def test_catalog_conflict_keeps_old_state_and_live_file(self):
        one = self.sync()
        self.install(one)
        target = self.f.addons / 'Sample/main.lua'
        target.write_bytes(target.read_bytes().replace(b'Chinese one', b'My own label'))
        two = self.sync('two', b'Chinese two')
        result, rows = self.install(two)
        self.assertIn('衝突', rows[0][-1])
        self.assertIn(b'My own label', target.read_bytes())
        state = json.loads((self.f.baselines / '.catalog-state.json').read_text())
        self.assertEqual(state['sample'], one.identity)

    def test_catalog_keeps_newer_hub_when_manager_has_no_prior_hub_state(self):
        catalog = self.sync()
        hub = self.f.addons / "XiaoHeiAddonHub"
        hub.mkdir(parents=True, exist_ok=True)
        marker = b"## Interface: 16001\n## Version: 0.2.11\nHub.lua\n"
        (hub / "XiaoHeiAddonHub.toc").write_bytes(marker)
        (hub / "Hub.lua").write_bytes(b"-- newer local release\n")
        for expected in ((1, 1, 0), (0, 0, 0)):
            result, rows = self.install(catalog)
            self.assertEqual(result, expected, rows)
            self.assertIn(("小黑插件總入口", "0.2.11", "0.1.11", "保留較新本機版本"), rows)
            self.assertEqual((hub / "XiaoHeiAddonHub.toc").read_bytes(), marker)
            self.assertEqual((hub / "Hub.lua").read_bytes(), b"-- newer local release\n")

    def test_app_version_check_and_download_validation(self):
        major, minor, patch_version = o.app_order(o.APP_VERSION)
        next_version = f'{major}.{minor}.{patch_version+1}'
        data = {'tag_name': 'v'+next_version, 'assets': [{'name': 'XiaoHeiForeverUpdater.exe', 'size': 10,
                'browser_download_url': f'https://github.com/{o.REPOSITORY}/releases/download/v{next_version}/XiaoHeiForeverUpdater.exe',
                'digest': 'sha256:' + hashlib.sha256(b'MZnew app!').hexdigest()}]}
        with patch.object(o, 'release', return_value=data): info = o.check_app()
        with patch.object(u, 'APP', self.f.root), patch.object(u, 'fetch', return_value=b'MZnew app!'):
            downloaded = o.download_app(info)
        self.assertEqual(downloaded.read_bytes(), b'MZnew app!')
        with patch.object(u, 'APP', self.f.root), patch.object(u, 'fetch', return_value=b'MZchanged!'):
            with self.assertRaises(u.SkipUpdate): o.download_app(info)
        data['assets'][0]['browser_download_url'] = 'https://github.com/other/repo/download/app.exe'
        with patch.object(o, 'release', return_value=data):
            with self.assertRaises(u.SkipUpdate): o.check_app()

    def test_self_update_only_schedules_verified_local_exe(self):
        folder = self.f.root / '.updates'
        folder.mkdir()
        path = folder / 'new.exe'
        path.write_bytes(b'MZtest')
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        with patch.object(u, 'APP', self.f.root), patch.object(self_update.subprocess, 'Popen') as launch:
            self_update.schedule(path, sha)
            self.assertEqual(launch.call_args.kwargs['env']['XIAOHEI_UPDATE_STAGED'], str(path))
            self.assertEqual(launch.call_args.kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'],'1')
            with self.assertRaises(u.SkipUpdate): self_update.schedule(path, '0' * 64)
            with self.assertRaises(u.SkipUpdate): self_update.schedule(self.f.root / 'outside.exe', sha)
        self.assertEqual(launch.call_count, 1)

    def test_published_new_addon_installs_without_changing_old_client_package_list(self):
        one=self.sync()
        self.install(one)
        extra=replace(self.f.pkg,key='extra',label='New addon',anchor='Extra',folders=())
        docs,release=self.bundle('with-new-addon')
        manifest=json.loads(docs['catalog.json'])
        manifest['packages'].append(extra.catalog_row())
        docs['catalog.json']=json.dumps(manifest).encode()
        release['assets'][0].update(size=len(docs['catalog.json']),digest='sha256:'+hashlib.sha256(docs['catalog.json']).hexdigest())
        with patch.object(o,'release',return_value=release),patch.object(u,'fetch',side_effect=lambda url,_:docs[url.rsplit('/',1)[1]]):
            two=o.sync_catalog()
        self.assertEqual(len(two.packages),2)
        sample_raw,sample_release=self.f.archive()
        with patch.object(self.f,'pkg',extra): extra_raw,extra_release=self.f.archive()
        releases={'sample':replace(sample_release,url='https://fixture.invalid/sample.zip'),
                  'extra':replace(extra_release,url='https://fixture.invalid/extra.zip')}
        downloads={releases['sample'].url:sample_raw,releases['extra'].url:extra_raw}
        rows=[]
        with patch.object(u,'PACKAGES',(self.f.pkg,)),patch.object(u,'find_release',side_effect=lambda p,_:releases[p.key]), \
                patch.object(u,'fetch',side_effect=lambda url,_:downloads[url]),patch.object(u,'delete_replaced_file'):
            result=u.run_updates(True,lambda *row:rows.append(row),game=self.f.game,backups=self.f.backups,
                                 baselines=self.f.baselines,running=lambda:False,catalog=two)
            again=u.run_updates(False,lambda *r:None,game=self.f.game,backups=self.f.backups,
                                baselines=self.f.baselines,running=lambda:False,catalog=two)
        self.assertEqual(result[2],0,rows)
        self.assertTrue((self.f.addons/'Extra/main.lua').is_file())
        self.assertEqual(again,(0,0,0))

    def test_vendor_version_update_keeps_catalog_translation(self):
        catalog=self.sync()
        self.install(catalog)
        raw,release=self.f.archive('1.1',{'Sample/main.lua':b'local label = "English"\nlocal value = 2\n'})
        rows=[]
        with patch.object(u,'find_release',return_value=release),patch.object(u,'fetch',return_value=raw),patch.object(u,'delete_replaced_file'):
            result=u.run_updates(True,lambda *row:rows.append(row),game=self.f.game,backups=self.f.backups,
                                 baselines=self.f.baselines,running=lambda:False,catalog=catalog)
        self.assertEqual(result,(1,1,0),rows)
        self.assertEqual((self.f.addons/'Sample/main.lua').read_bytes(),b'local label = "Chinese one"\nlocal value = 2\n')


if __name__ == '__main__':
    unittest.main()
