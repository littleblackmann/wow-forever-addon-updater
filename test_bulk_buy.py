"""Keep the Forever Bulk Buy release, TOC and recovery baseline in agreement."""
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import updater as u


class BulkBuyTests(unittest.TestCase):
    pkg = u.FOREVER_BULK_BUY

    def index(self, **fields):
        file = self.pkg.verified_file
        project = "https://www.curseforge.com/wow/addons/forever-bulk-buy"
        row = dict(name=file.filename, id=file.file_id, type="release",
                   versions=["1.60.1"], filesize=file.size)
        row.update(fields)
        row["url"] = f"{project}/files/{row['id']}"
        return json.dumps(dict(id=1746595, urls={"curseforge": project}, files=[row])).encode()

    def test_author_filename_alias_and_previous_version(self):
        with patch.object(u, "fetch", return_value=self.index()):
            latest = u.find_release(self.pkg, "1.60.1")
            recovered = u.find_release(self.pkg, "1.60.1", "1.2.1")
            self.assertEqual(latest, recovered)
            self.assertEqual(latest.version, "1.2.1")
            self.assertTrue(latest.url.endswith("/9192/504/ForeverBulkBuy-1.0.zip"))
            self.assertEqual(latest.digest, "sha256:" + self.pkg.verified_file.sha256)
            with self.assertRaises(u.SkipUpdate):
                u.find_release(self.pkg, "1.60.1", "1.0")

    def test_verified_fallback_does_not_accept_unrelated_data(self):
        with patch.object(u, "fetch", side_effect=TimeoutError()):
            self.assertEqual(u.find_release(self.pkg, "1.60.1").version, "1.2.1")
            with self.assertRaises(TimeoutError):
                u.find_release(self.pkg, "1.60.2")
        bad_file = replace(self.pkg.verified_file, sha256="0" * 64)
        for pkg in (replace(self.pkg, source="1/other"), replace(self.pkg, anchor="Other"),
                    replace(self.pkg, verified_file=bad_file)):
            with self.assertRaises(u.SkipUpdate):
                u.verified_release(pkg, "1.60.1", None)
        for data in (self.index(filesize=17), self.index(name="ForeverBulkBuy-2.0.zip")):
            with patch.object(u, "fetch", return_value=data), self.assertRaises(u.SkipUpdate):
                u.find_release(self.pkg, "1.60.1")

    def test_other_releases_keep_their_own_versions(self):
        with patch.object(u, "fetch", return_value=self.index(name="ForeverBulkBuy-1.3.zip", id=9200000)):
            self.assertEqual(u.find_release(self.pkg, "1.60.1").version, "1.3")
            self.assertEqual(u.find_release(self.pkg, "1.60.1", "1.2.1").version, "1.2.1")
        with patch.object(u, "fetch", return_value=self.index(id=9200001)):
            self.assertEqual(u.find_release(self.pkg, "1.60.1").version, "1.0")
        self.assertEqual(u.archived_version(self.pkg, b"## Version: 1.2.1\n", {}), "1.2.1")
        with self.assertRaises(u.SkipUpdate):
            u.archived_version(replace(self.pkg, source="2/other"), b"## Version: 1.2.1\n", {})

    def test_hub_help_has_no_purchase_side_effect(self):
        hub = "XiaoHeiAddonHub"
        files = u.read_zip(u.CUSTOMIZATIONS / "hub.zip", (hub,))
        deps = u.toc_fields(u.archived_toc(files, hub))["OptionalDeps"].replace(",", " ").split()
        self.assertEqual(deps.count(self.pkg.anchor), 1)
        routes = files["xiaoheiaddonhub/routes.lua"][1].decode("utf-8")
        row = next(r for r in routes.splitlines() if r.strip().startswith("ForeverBulkBuy = "))
        for expected in ('area="bags"', 'slash="FOREVERBULKBUY"', 'action="操作說明"', '/fbb stop'):
            self.assertIn(expected, row)
        for unexpected in ("argument=", "settings=", "BuyMerchantItem"):
            self.assertNotIn(unexpected, row)
