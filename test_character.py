"""Author identity, split client interfaces and the bounded artwork exception."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

import online
import updater as u


class CharacterPackageTest(TestCase):
    def test_forever_character(self):
        pkg = u.FOREVER_CHARACTER
        self.assertEqual(online.CATALOG_MIN_APP, "1.3.13")
        self.assertIn(pkg, u.PACKAGES)
        self.assertEqual(pkg.source, "1803336/forever-character")
        info = u.verified_release(pkg, "1.60.1", None)
        self.assertEqual((info.version, info.size), ("1.7.2", 64854688))
        self.assertEqual(info.url, u.forge_url(9810431, "ForeverCharacter-1.7.2.zip"))
        toc = b"## Interface: 16001, 120105\n## Author: neko\n## Version: 1.7.2\n"
        self.assertEqual(u.archived_version(pkg, toc, {}), "1.7.2")
        for other in (replace(pkg, source="123/other"), replace(pkg, anchor="Other"),
                      replace(pkg, folders=("Other",))):
            with self.assertRaises(u.SkipUpdate):
                u.archived_version(other, toc, {})
        with self.assertRaises(u.SkipUpdate):
            u.archived_version(pkg, toc.replace(b"neko", b"other"), {})

    def test_artwork_exception_has_one_scope(self):
        folder = ("ForeverCharacter",)
        self.assertEqual(u.unpacked_limit(folder), 448 * 1024**2)
        for other in [("Another",), ("customizations",), (*folder, "Other")]:
            self.assertEqual(u.unpacked_limit(other), 400 * 1024**2)
        with TemporaryDirectory() as temp, patch.object(u, "MAX_UNPACKED", 8):
            root = Path(temp)
            for name in ("ForeverCharacter", "Other"):
                (root / name).mkdir()
                (root / name / "a").write_bytes(b"a" * 9)
                buf = BytesIO()
                with ZipFile(buf, "w") as z:
                    z.writestr(name + "/a", b"a" * 9)
                if name == "Other":
                    with self.assertRaises(u.SkipUpdate):
                        u.read_zip(buf, (name,))
                    with self.assertRaises(u.SkipUpdate):
                        u.read_live(root, (name,))
                else:
                    self.assertEqual(u.read_zip(buf, folder), u.read_live(root, folder))

    def test_dual_interface_still_needs_forever_and_scripts(self):
        pkg = u.FOREVER_CHARACTER
        toc = b"## Interface: 16001, 120105\n## Author: neko\n## Version: 1.7.2\nFrame.lua\n"
        path = "ForeverCharacter/ForeverCharacter.toc"
        files = {path.lower(): (path, toc)}
        def validate():
            u.validate_package(files, pkg, pkg.managed_folders, "16001", "1.7.2")
        with self.assertRaises(u.SkipUpdate):
            validate()
        files["forevercharacter/frame.lua"] = ("ForeverCharacter/Frame.lua", b"-- test")
        validate()
        files[path.lower()] = (path, toc.replace(b"16001, ", b""))
        with self.assertRaises(u.SkipUpdate):
            validate()
