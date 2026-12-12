"""Exercise real official releases against an isolated empty client, never the live game."""
from pathlib import Path
import hashlib
import json
import tempfile
import sys
import shutil
from unittest.mock import patch

import updater as u


def main():
    live_folders = tuple(n for p in u.PACKAGES for n in p.managed_folders if (u.ADDONS / n).is_dir())
    source_packages = u.PACKAGES
    if '--existing' in sys.argv and u.FOREVER_CORE.anchor in live_folders:
        source_packages = (*source_packages, u.FOREVER_CORE)
    # The aggregate install can exceed the per-package size limit. Keep the
    # same safety checks for each folder and retain only file digests.
    def snapshot():
        tracked = (*live_folders, 'XiaoHeiAddonHub')
        return {path: hashlib.sha256(data).digest()
                for folder in tracked if (u.ADDONS / folder).is_dir()
                for path, data in u.read_live(u.ADDONS, (folder,)).values()}
    live_before = snapshot()
    reports = []
    with tempfile.TemporaryDirectory(prefix='空白客戶端-') as tmp:
        root = Path(tmp)
        game = root / '朋友的遊戲'
        (game / '_forever_').mkdir(parents=True)
        (game / '_forever_/Wow.exe').write_bytes(b'isolated test, not an executable')
        (game / '.build.info').write_bytes((u.GAME / '.build.info').read_bytes())
        addons = game / '_forever_/Interface/AddOns'
        assert game.resolve() != u.GAME.resolve()
        def report(*row):
            reports.append(row)
            print(' | '.join(row), flush=True)
        baseline = root / 'baselines'
        if '--existing' in sys.argv:
            addons.mkdir(parents=True)
            baseline.mkdir()
            for folder in (*live_folders, 'XiaoHeiAddonHub'):
                shutil.copytree(u.ADDONS / folder, addons / folder)
            if '--no-baselines' not in sys.argv:
                for pkg in source_packages:
                    version = u.installed_version(u.ADDONS, pkg)
                    name = f'{pkg.key}-{version}.zip'
                    if pkg is u.FOREVER_CORE and not (u.BASELINES / name).is_file() and '--cached' not in sys.argv:
                        continue  # A retained bundled Core may have no standalone history yet.
                    shutil.copy2(u.BASELINES / name, baseline / name)
        args = dict(game=game, backups=root/'backups', baselines=baseline, running=lambda: False)
        if '--online-catalog' in sys.argv:
            import online
            catalog = online.sync_catalog()
            assert catalog.identity is not None, catalog.note
            args['catalog'] = catalog
        # With --cached, use the previously verified original ZIPs as fixture downloads.
        if '--cached' in sys.argv:
            releases, downloads = {}, {}
            for pkg in source_packages:
                version = u.installed_version(u.ADDONS, pkg)
                url = 'https://fixture.invalid/' + pkg.key
                raw = (u.BASELINES / f'{pkg.key}-{version}.zip').read_bytes()
                releases[pkg.key] = u.Release(version, url, len(raw))
                downloads[url] = raw
            with patch.object(u, 'find_release', side_effect=lambda p, _: releases[p.key]), \
                    patch.object(u, 'fetch', side_effect=lambda url, _: downloads[url]):
                result = u.run_updates(True, report, **args)
        else:
            # Retain temporary old fixtures inside this test, not in the user's Recycle Bin.
            with patch.object(u, 'delete_replaced_file'):
                result = u.run_updates(True, report, **args)
        # Author metadata/CDN caches can briefly lag an already installed release.
        # Keeping a newer local version is a successful safety outcome, not failure.
        newer = sum(row[-1] == '保留較新本機版本' for row in reports)
        standalone = any(row[0] == u.FOREVER_CORE.label for row in reports)
        expected = len(u.PACKAGES) + 1 + standalone - newer
        assert result == (expected, expected, 0), (result, reports)
        print(f'PASS: {expected} operations completed, {newer} newer local package(s) preserved, 0 errors', flush=True)
        assert not (addons / 'RXPGuides').exists()
        assert not (addons / 'ForeverQuestPins').exists()
        assert not (addons / 'AmobiCompanion').exists()
        assert (addons / 'XiaoHeiAddonHub/Routes.lua').is_file()
        customizations = args['catalog'].customizations if '--online-catalog' in sys.argv else u.CUSTOMIZATIONS
        manifest = json.loads((customizations / 'manifest.json').read_text(encoding='utf-8'))
        if not manifest:
            for pkg in source_packages:
                version = u.installed_version(addons, pkg)
                archive = baseline / f'{pkg.key}-{version}.zip'
                if archive.is_file():
                    files = u.read_zip(archive, pkg.managed_folders)
                    folders = u.archive_folders(pkg, pkg.managed_folders, files)
                    assert u.read_live(addons, folders) == {
                        key: entry for key, entry in files.items() if entry[0].split('/')[0] in folders
                    }, pkg.key
        # Repeated check must be idempotent and see all installed official packages as current.
        if '--cached' in sys.argv:
            with patch.object(u, 'find_release', side_effect=lambda p, _: releases[p.key]):
                assert u.run_updates(False, lambda *r: None, **args) == (0, 0, 0)
        else:
            assert u.run_updates(False, lambda *r: None, **args) == (0, 0, 0)
        print('PASS: verified plugin contents, hub, preserved baselines and idempotent check', flush=True)
    assert live_before == snapshot()
    print('PASS: all live managed addons unchanged', flush=True)


if __name__ == '__main__':
    main()
