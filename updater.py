from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Callable


APP = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
RESOURCES = Path(getattr(sys, "_MEIPASS", APP))
GAME = APP.parent / "World of Warcraft"
ADDONS = GAME / "_forever_" / "Interface" / "AddOns"
BACKUPS = APP.parent / "_codex-backups" / "一鍵更新"
BASELINES = APP / "baselines"
SETTINGS = APP / "settings.json"
CUSTOMIZATIONS = RESOURCES / "customizations"
MAX_ZIP = 150 * 1024**2
MAX_UNPACKED = 400 * 1024**2
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
VERSION = r"(?:[vV]?\d+(?:\.\d+){0,3}(?:[ -]?[a-z])?|[rR]\d+)"
UNMANAGED_ADDON_STATUS = "未納入整合｜已保留"


class SkipUpdate(Exception):
    """A package could not be updated safely."""


@dataclass(frozen=True)
class VerifiedFile:
    patch: str
    file_id: int
    filename: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Package:
    key: str
    label: str
    anchor: str
    source: str
    archive: str
    folders: tuple[str, ...] = ()
    verified_file: VerifiedFile | None = None

    @property
    def managed_folders(self):
        return (self.anchor, *self.folders)

    def catalog_row(self):
        row = asdict(self)
        del row["verified_file"]  # File references are stored separately for older readers.
        return row


DUNGEON_JOURNAL = Package("dungeonjournal", "副本手冊（DungeonJournal）", "ForeverDungeonJournal",
                          "1707971/dungeonjournal", rf"(?:Forever)?DungeonJournal-?({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10431918, "DungeonJournal3.0.13.zip", 45089847,
                                       "4c2e3992feae78f197d88d57275bb96cd7c2deb13d2efc9f9f5a0a3a3abded00"))
ATLASLOOT_FOREVER = Package("atlasloot", "AtlasLoot Forever", "AtlasLootClassic", "1422985/atlasloot-forever",
                            rf"AtlasLoot-Classic-Forever-({VERSION})-\d+-\d+\.zip",
                            ("AtlasBIStooltips", *(f"AtlasLootClassic_{suffix}" for suffix in
                             ("Collections", "Crafting", "Data", "DungeonsAndRaids", "Factions", "Options", "PvP"))))


BIGWIGS = Package(
    "bigwigs", "首領警報（BigWigs）", "BigWigs", "2382/bigwigs", rf"BigWigs-({VERSION})\.zip",
    ("BigWigs_Core", "BigWigs_Plugins", "BigWigs_Options"),
    VerifiedFile("1.60.1", 10298737, "BigWigs-v431.1.zip", 4676141,
                 "302012c1f60aaf88e9c63830e3bc6157031076dd5655e30c9de212ec387df3d6"),
)
BIGWIGS_FOREVER = Package(
    "bigwigs-forever", "永恆團本（BigWigs）", "BigWigs_Forever", "1863778/bigwigs-forever",
    rf"BigWigs_Forever-({VERSION})-forever\.zip", (),
    VerifiedFile("1.60.1", 10321074, "BigWigs_Forever-v12.1.7-forever.zip", 66363,
                 "8f00b3154e0a2403931ad018bb7a54a2be06dfeccf3717a05739b47fc42c4931"),
)
KAZ_BOSS_TIMERS = Package(
    "kazboss", "職責提示（Kaz）", "KazBossTimers", "1866257/kazbosstools",
    rf"KazBossTimers-({VERSION})\.zip", (),
    VerifiedFile("1.60.1", 10315362, "KazBossTimers-0.25.1.zip", 2261743,
                 "f8e0d24f9e15f24259483fc7977464da3b2ab947d490436221e1331a87eda4ec"),
)
LEGACY_RAID_PACKAGES = (BIGWIGS, BIGWIGS_FOREVER, KAZ_BOSS_TIMERS)
RURUTIA_COMBAT = Package(
    "rurutia-combat", "露露團本語音", "RurutiaSA_Combat", "1721754/rurutiasa-combat",
    rf"RurutiaSA_Combat-({VERSION})-forever\.zip",
    verified_file=VerifiedFile("1.60.1", 10420360, "RurutiaSA_Combat-v1.2.8-forever.zip", 3343403,
                               "e71d391d9614cdef82111ad319a584931d8ea0b0826d6eac9ecb0e0e11df246b"),
)
DUNGEON_NAV = Package(
    "dungeonnav", "副本地圖導航", "DungeonNav", "1833468/dungeon-maps-navigation",
    rf"DungeonNav-({VERSION})\.zip",
    verified_file=VerifiedFile("1.60.1", 10423214, "DungeonNav-2.9.6.zip", 29509028,
                               "e86ec286287f5c2b8ad33c7008b18119bbdc91e43aab46116ef3acd70d876279"),
)
RAID_PACKAGES = (RURUTIA_COMBAT, DUNGEON_NAV)


FOREVER_BOSS_FRAMES = Package(
    "foreverbossframes", "首領施法提示（FBF）", "ForeverBossFrames", "1820854/forever-boss-frames",
    rf"ForeverBossFrames-({VERSION})\.zip",
    verified_file=VerifiedFile("1.60.1", 10362187, "ForeverBossFrames-0.1.45.zip", 5028242,
                               "b89f437a1bbf7a99ea740f306b7b20e1f4c96635df46c06c2d2ebe2f8222ff2c"),
)
GTFO = Package(
    "gtfo", "危險區域警示（GTFO）", "GTFO", "20697/gtfo", rf"GTFO-({VERSION})\.zip",
    verified_file=VerifiedFile("1.60.1", 10257625, "GTFO-6.13.zip", 496446,
                               "37b51d2ac6f36aa014c3fdd3c59e45eb771d09d65c13d1f6a55474efcb4403b2"),
)
DUNGEON_ALERTS = (FOREVER_BOSS_FRAMES, GTFO)

# Retire only recognized originals. Never use live content as a pristine baseline.
DBM_FOLDERS = {
    "dbm": ("DBM-Core", "DBM-GUI", "DBM-StatusBarTimers", "DBM-VPVEM"),
    "dbm-party": ("DBM-Party-Forever", "DBM-Party-Vanilla"),
    "dbm-raid": ("DBM-Raids-Vanilla", "DBM-Azeroth", "DBM-Raids-Forever"),
    "rurutia": ("DBM-VPRurutia",),
}
# Original ZIP and installed-file SHA-256. No local settings are packaged.
DBM_ORIGINALS = {
    "dbm-12.1.21.zip": (
        "cfb5c4d297d0f055f6305de9c323478f44b7d38a2adbfb8bc964564cac340be6",
        "553f5b2f10265fdfe3b9d2404a6ccb862afc426b3b645e6db4570df92914cc3e",
    ),
    "dbm-12.1.30.zip": (
        "7cf9b0a0b6cde5804b8fe8b3e9a4db0e450042d591ce44b6c0f7d206093e50e3",
        "bdf55b79192628feaef2450bcfc2b9968732c3aabaa87e9f82b6dc5b3abc134b",
    ),
    "dbm-party-r275.zip": (
        "b890dc831db0f2b33cef5146786706f343c34e59236f1944246927ca43cd0861",
        "5a98d1fbec2b61a5f9d0339999b9561b60140e0b9ab9ff099cd6ab95fe0bea15",
    ),
    "dbm-raid-r841.zip": (
        "dea0368273c4bbd0525caed6d562081d095421e7b62cb1d21eac68bb13fff272",
        "977ef31fd35aaafd6cfeaccbc8598b6fd66c92e9c862803e97b96f2623a9480d",
    ),
    "dbm-raid-r844.zip": (
        "1b0e1ba8ed19913bf6e8bc491591ff5d91b7b9a7c74a3e5913261d774f993c04",
        "7fe4aaab60b8c8c2e48fad6b0610810d8172a26abd0ed6d9406cb5ea8e54caf5",
    ),
    "rurutia-1.4.7.zip": (
        "6b403d0bb0793edd166e6e821c1fb99f417fac5be7f23ae5003806d48fed8789",
        "410520202c6316d9466940cd3710b518e7293f0a53057cd66bfe2b5c10bc0bf8",
    ),
}


DETAILS = Package(
    "details", "戰鬥統計（Details!）", "Details", "61284/details",
    r"Details-Details\.(\d{8}\.\d+\.\d+)\.zip",
    tuple("Details_" + name for name in ("Compare2", "DataStorage", "EncounterDetails", "RaidCheck",
                                         "Streamer", "TinyThreat", "Vanguard")),
    VerifiedFile("1.60.1", 10187926, "Details-Details.20261210.15472.172.zip", 7227255,
                 "2196197369b014884a46eec9f672bfa59866df366662007147ed9a6c0eb2cff3"),
)
# The only Skill Damage Meter build distributed in the integration (1.5.0).
SKILL_METER_TREE = "e3a2f53801ffacd68ed6c604c4e25e5e29b1fb41274e20c684a22af3c68b27c5"
SKILL_METER_ZIP = "0447e2c08dcc03066a05c04e27e42eba8fc8269404662f523098eaffc4ea087d"

FOREVER_BULK_BUY = Package(
    "foreverbulkbuy", "商人批量購買（Forever Bulk Buy）", "ForeverBulkBuy", "1746595/forever-bulk-buy",
    rf"ForeverBulkBuy-({VERSION})\.zip",
    verified_file=VerifiedFile("1.60.1", 9192504, "ForeverBulkBuy-1.0.zip", 49689,
                               "25c6cffb0d0d0e7837bb24563e9bf6cc2eaad4cafd075733c941bf88b4295fa1"),
)

FOREVER_CHARACTER = Package(
    "forevercharacter", "角色面板美化（Forever Character）", "ForeverCharacter", "1803336/forever-character",
    rf"ForeverCharacter-({VERSION})\.zip",
    verified_file=VerifiedFile("1.60.1", 9810431, "ForeverCharacter-1.7.2.zip", 64854688,
                               "f0a127d7a13ca0229ca3c2314e23b1dac1242374d98e830240b0f6c0f44e6b3c"),
)

PACKAGES = (
    Package("platynator", "怪物名條（Platynator）", "Platynator", "1361299/platynator", rf"Platynator-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10254176, "Platynator-556.zip", 1470447,
                                       "807ae434be72f759073f285085b53f4b663cc2169bfa5008821216baeee8b208")),
    Package("rarescanner", "稀有與寶箱提醒（RareScanner）", "RareScanner", "84208/rarescanner", rf"RareScanner_FOREVER_({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10414050, "RareScanner_FOREVER_1.60.1.24.zip", 11898386,
                                       "98d57ab4618ffee891b9a83c2120e2e602aa807ee221caf12af3f26bbe40a25e")),
    Package("gathermate", "採集地點紀錄（GatherMate2）", "GatherMate2", "26120/gathermate2", rf"GatherMate2-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10245933, "GatherMate2-1.52.8.zip", 1452962,
                                       "9c773b814b579fd1b02ff19be9dedfa41f99a21f8e67ce55e80149b2a59054e9")),
    Package("syndicator", "背包物品資料庫（Syndicator）", "Syndicator", "988370/syndicator", rf"Syndicator-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10138508, "Syndicator-295.zip", 108215,
                                       "edb34dbb50386ad5d07672a92c0e3aa962c27f44872e38acd222a17481ad975d")),
    Package("baganator", "背包整理（Baganator）", "Baganator", "914482/baganator", rf"Baganator-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10393956, "Baganator-875.zip", 442964,
                                       "6cf86016c0f3ba0cd0210763eb65b28aa1c179bb868f496d31e459283d0ff0d2")),
    Package("auctionator", "拍賣助手（Auctionator）", "Auctionator", "6124/auctionator", rf"Auctionator-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10356071, "Auctionator-360.zip", 833701,
                                       "2a9746f8225db5908cdc5c486ba1b8f929785bbbb0857dbf7e56d05649103ae5")),
    FOREVER_BULK_BUY,
    Package("leatrixplus", "便利功能（Leatrix Plus）", "Leatrix_Plus", "94855/leatrix-plus", rf"Leatrix_Plus-({VERSION})-forever\.zip",
            verified_file=VerifiedFile("1.60.1", 10434510, "Leatrix_Plus-1.60.45-forever.zip", 1078404,
                                       "382239081ef0504a09c787856e9d153e261e6495ecf49189e1b8723d4fa4ebea")),
    Package("quickchannels", "聊天頻道快捷列（QuickChannels）", "QuickChannels", "itsindolence/quickchannelswow",
            rf"QuickChannels-v?({VERSION})\.zip"),
    Package("dialogueui", "任務對話介面（Dialogue UI）", "DialogueUI", "989270/dialogueui", rf"DialogueUI-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 9666149, "DialogueUI-1.0.7-d.zip", 9983254,
                                       "e63b91680993887940dac0dac8d04fcb766da0a1683ed35aad4b2764511660d7")),
    Package("lueur", "Lueur", "Lueur", "1732324/lueur", rf"Lueur-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10084248, "Lueur-2.2.1.zip", 446407,
                                       "f6469bb7fc2ad34ed0c85d4f91e8b5aa7eaafcc495c79a60f0777aeb10b5dc6f")),
    DUNGEON_JOURNAL,
    Package("threat", "仇恨值監控（ThreatClassic2）", "ThreatClassic2", "355497/threatclassic2",
            rf"ThreatClassic2-({VERSION})-forever\.zip",
            verified_file=VerifiedFile("1.60.1", 9869354, "ThreatClassic2-2.80-forever.zip", 4478474,
                                       "87ccae078cc42252f1550f6a8df75965816f08a5346ed4b86ef7daeb4451e7e4")),
    Package("questiedb", "路線地點資料庫（QuestieDB）", "QuestieDB", "1696795/questiedb",
            rf"QuestieDB-({VERSION})-Forever\.zip",
            verified_file=VerifiedFile("1.60.1", 10323909, "QuestieDB-1.1.15-Forever.zip", 8443078,
                                       "a2104e3601f148c309cff45fcc60e0595987d54acfc8a30b87ee355ea58d0a1c")),
    Package("questie", "任務助手（Questie）", "Questie", "334372/questie",
            rf"Questie-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10365101, "Questie-v12.21.0.zip", 2600502,
                                       "d6f5c2d4f3de70a8bff645ac86f31257415fb607ca0c8a9e1068d34e25e9e623")),
    Package("bbf", "BetterBlizzFrames", "BetterBlizzFrames", "940950/betterblizzframes",
            rf"BetterBlizzFrames-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10064331, "BetterBlizzFrames-v2.2.5.zip", 7803911,
                                       "8637a54aaa02acb3f17d8390427afcaa46cd0188b767644af78a8234c1d51ff2")),
    Package("sparkles", "任務戰利品閃光", "ForeverLootSparkles", "1729017/forever-loot-sparkles",
            rf"ForeverLootSparkles-({VERSION})-forever\.zip",
            verified_file=VerifiedFile("1.60.1", 10031239, "ForeverLootSparkles-v2.2.0-forever.zip", 28288,
                                       "b546e46b0bc1c70c6bfd506678f1ac7e82fe1be8814e0aeba9d06d7fac437aec")),
    Package("shortest", "最短路線", "ShortestPathForever", "1708599/shortest-path-forever",
            rf"ShortestPathForever-({VERSION})-forever\.zip", ("ForeverCore",),
            verified_file=VerifiedFile("1.60.1", 10329429, "ShortestPathForever-v1.59.5-forever.zip", 25594799,
                                       "794be65c7e118d255bd668b55901d48fcdfbddd9539c5830f564db43a4507a8b")),
    Package("leatrix", "Leatrix Maps", "Leatrix_Maps", "298842/leatrix-maps",
            rf"Leatrix_Maps-({VERSION})-forever\.zip",
            verified_file=VerifiedFile("1.60.1", 10396912, "Leatrix_Maps-1.60.44-forever.zip", 32735753,
                                       "5bc637af491e7cd8de92d0f1b4b189beb03a5b6c676de3c9c8f0b646b8b76644")),
    Package("zone", "永恆地區資訊", "ZoneInfoForever", "1703102/zone-info-forever",
            rf"ZoneInfoForever-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10085517, "ZoneInfoForever-1.11.3.zip", 96275,
                                       "cbc1eea712ab604577f4ad86df91f31ce02827de38822bbdc10f6ba4a4518e2c")),
    Package("drawer", "小地圖按鈕收納", "MinimapButtonDrawer", "1744034/minimap-button-drawer",
            rf"MinimapButtonDrawer-?({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 9742123, "MinimapButtonDrawer1.5.0.zip", 39651,
                                       "78f32635ce87f231ae356c65d9edb8aca9fe4fa15ebdd3533879462ecb31698e")),
    Package("training", "技能學習清單（永恆分支）", "WhatsTraining", "1701676/project-1701676",
            rf"WhatsTraining-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 9050658, "WhatsTraining-1.1.1.zip", 57758,
                                       "687f2b648afb3795e5b5651af05f2ac6af9355ed42114fe319fd77121668d0ab")),
    *RAID_PACKAGES,
    *DUNGEON_ALERTS,
    Package("hunterpetinfo", "獵人寵物查詢", "ForeverHunterPetInfo", "1811105/hunterpetinfo-forever",
            rf"ForeverHunterPetInfo-({VERSION})-forever\.zip",
            verified_file=VerifiedFile("1.60.1", 9664304, "ForeverHunterPetInfo-v1.1.0-forever.zip", 190723,
                                       "5674e3733b56552997cca76dbdac24debc67013cf12ba62ea78bcbe9326381c4")),
    FOREVER_CHARACTER,
    Package("levelingbis", "練等裝備推薦", "ForeverLevelingBiS", "1719370/forever-leveling-bis",
            rf"ForeverLevelingBiS-({VERSION})-forever\.zip",
            verified_file=VerifiedFile("1.60.1", 10430210, "ForeverLevelingBiS-v1.20.0-forever.zip", 7275856,
                                       "cd394043d5393baffd41db8793876ef4e24828b6e8ac58eb5e6432e4b95ff1d4")),
    Package("plg", "專業技能升級指南（PLG）", "ProfessionLevelingGuide", "1682685/plg-profession-leveling-guide",
            rf"ProfessionLevelingGuide-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10249253, "ProfessionLevelingGuide-v2.9.1.zip", 690092,
                                       "313c3f809920834cd3d969013642ce8f7a9cff189561ecaa59a1687694ff3874")),
    Package("capping", "戰場計時（Capping）", "Capping", "BigWigsMods/Capping",
            rf"Capping-({VERSION})\.zip", ("Capping_Options",)),
    Package("bgenemies", "戰場敵人名單", "BattlegroundsEnemies", "1843814/battlegrounds-enemies",
            rf"BattlegroundsEnemies_Forever_1\.60\.1_({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10309428, "BattlegroundsEnemies_Forever_1.60.1_0.11.4.zip", 24458,
                                       "b002a4f3195532410b59c5df8c4bf602af47159e8897074b74b92214e1f821e9")),
    Package("zenialwatch", "野外敵人警示（ZENIAL Watch）", "ZenialWatch", "1793631/zenial-watch",
            rf"ZenialWatch-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 9939866, "ZenialWatch-0.8.0.zip",
                                       217860, "35af7b2ae1e68ce42be055769f6b69188661085366a4cc7610714da7b246a95d")),
    Package("buggrabber", "錯誤記錄（BugGrabber）", "!BugGrabber", "13344/bug-grabber",
            rf"!BugGrabber-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10148942, "!BugGrabber-v12.1.4.zip",
                                       12167, "fc1ecfa9a7a132d5d9df283fc021ebefe793dc3e15bf40910e6b0577e8dbc3c7")),
    Package("bugsack", "錯誤檢視（BugSack）", "BugSack", "6273/bugsack",
            rf"BugSack-({VERSION})\.zip",
            verified_file=VerifiedFile("1.60.1", 10267406, "BugSack-v12.1.13.zip", 56959,
                                       "59d5e32dbc3d047004fdd792b20e2dc7fe4ad252b621e027c00983282271c5c7")),
    DETAILS,
)

FOREVER_CORE = Package("forevercore", "永恆共用元件（ForeverCore）", "ForeverCore", "1796337/forevercore",
                       rf"ForeverCore-({VERSION})-forever\.zip",
            verified_file=VerifiedFile("1.60.1", 10384679, "ForeverCore-v1.18.13-forever.zip", 480156,
                                       "0aaa09f16dd531c941e236407067476113524f7101326feb926a2f5ffc5248fd"))


def client_patch(game: Path = GAME) -> tuple[str, str]:
    lines = (game / ".build.info").read_text(encoding="utf-8-sig").splitlines()
    headers = [name.split("!", 1)[0] for name in lines[0].split("|")]
    for row in lines[1:]:
        values = dict(zip(headers, row.split("|")))
        if values.get("Product") == "wowf" and values.get("Active") == "1":
            parts = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)\.\d+", values.get("Version", ""))
            if parts:
                major, minor, patch = map(int, parts.groups())
                return ".".join(parts.groups()), str(major * 10000 + minor * 100 + patch)
    raise SkipUpdate("找不到《永恆》的有效客戶端版本。")


def resolve_game(selected: Path) -> Path:
    """Accept the game root, _forever_, Interface or AddOns, never a retail client."""
    selected = selected.expanduser().absolute()
    candidates = [selected, *list(selected.parents)[:3]]
    for game in candidates:
        if selected not in (game, game / "_forever_", game / "_forever_/Interface",
                            game / "_forever_/Interface/AddOns"):
            continue
        if not (game / ".build.info").is_file() or not (game / "_forever_/Wow.exe").is_file():
            continue
        for part in [game, *game.parents]:
            assert_plain(part)
        assert_plain(game / ".build.info")
        for part in (game / "_forever_", game / "_forever_/Interface", game / "_forever_/Interface/AddOns"):
            if part.exists() or part.is_symlink():
                assert_plain(part)
                if not part.is_dir():
                    raise SkipUpdate(f"預期的資料夾被其他檔案占用：{part}")
        client_patch(game)
        return game
    raise SkipUpdate("請選擇含 .build.info 與 _forever_ 的《永恆》遊戲資料夾，也可選 _forever_ 或 AddOns。")


def remembered_game(settings: Path = SETTINGS) -> Path:
    try:
        return resolve_game(Path(json.loads(settings.read_text(encoding="utf-8"))["game"]))
    except (OSError, ValueError, KeyError, TypeError, SkipUpdate):
        return GAME


def remember_game(game: Path, settings: Path = SETTINGS):
    pending = settings.with_name(f".{uuid.uuid4().hex}.tmp")
    pending.write_text(json.dumps({"game": str(game)}, ensure_ascii=False), encoding="utf-8")
    pending.replace(settings)


def backup_location(game: Path) -> Path:
    return game.parent / "_codex-backups" / "一鍵更新"


def baseline_location(game: Path) -> Path:
    if game == GAME:
        return BASELINES
    identity = hashlib.sha256(str(game).casefold().encode("utf-8")).hexdigest()[:20]
    return APP / "clients" / identity / "baselines"


def game_running() -> bool:
    tasklist = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tasklist.exe"
    proc = subprocess.run([str(tasklist), "/fo", "csv", "/nh"], capture_output=True,
                          check=True, timeout=12, creationflags=NO_WINDOW)
    rows = list(csv.reader(proc.stdout.decode("mbcs", errors="replace").splitlines()))
    if not rows or not any(len(row) >= 2 and row[1].strip().isdigit() for row in rows):
        raise SkipUpdate("無法確認遊戲是否已關閉。")
    return any(row and re.fullmatch(r"wow(?:t|b|classic(?:t)?|-64)?\.exe", row[0], re.I) for row in rows)


def version_name(value: str) -> str:
    if not re.fullmatch(VERSION, value, re.I):
        raise SkipUpdate(f"無法辨識版本 {value}")
    return value.lower().removeprefix("v").replace(" ", "").replace("-", "")


def version_order(value: str):
    name = version_name(value)
    if name.startswith("r"):
        return (int(name[1:]),), ""
    parts = re.fullmatch(r"(\d+(?:\.\d+){0,3})([a-z]?)", name)
    return tuple(map(int, parts[1].split("."))), parts[2]


def toc_fields(data: bytes):
    return dict(re.findall(r"^##[ \t]+([^:\r\n]+):[ \t]*([^\r\n]*)", data.decode("utf-8-sig"), re.M))


def toc_names(folder: str):
    return tuple(f"{folder}{suffix}.toc" for suffix in ("_Forever", "_Camelot", ""))


def package_version(pkg: Package, toc: bytes, read_file: Callable[[str], bytes]) -> str:
    fields = toc_fields(toc)
    value = fields.get("Version", "")
    for raid in LEGACY_RAID_PACKAGES:
        if pkg.key == raid.key and (pkg.source != raid.source or pkg.anchor != raid.anchor
                                    or fields.get("X-Curse-Project-ID") != raid.source.split("/")[0]):
            raise SkipUpdate(f"{raid.label} 的作者專案不符。")
    # The Retail and Forever packages share an author and project. The
    # Forever TOC declares its product separately from the interface range.
    for replacement in RAID_PACKAGES:
        if pkg.key == replacement.key:
            if pkg.source != replacement.source or pkg.anchor != replacement.anchor or pkg.folders:
                raise SkipUpdate(f"{replacement.label} 的作者來源或資料夾不符。")
            if pkg.key == RURUTIA_COMBAT.key and fields.get("X-RSAC-Product") != "forever":
                raise SkipUpdate("請使用露露的永恆版本。")
    if pkg.key == FOREVER_CHARACTER.key and (
            pkg.source != FOREVER_CHARACTER.source or pkg.anchor != FOREVER_CHARACTER.anchor or pkg.folders
            or fields.get("Author") != "neko"):
        raise SkipUpdate("角色面板美化的作者、來源或資料夾不符。")
    if pkg.key == FOREVER_BULK_BUY.key and (
            pkg.source != FOREVER_BULK_BUY.source or pkg.anchor != FOREVER_BULK_BUY.anchor or pkg.folders):
        raise SkipUpdate("商人批量購買的作者來源或資料夾不符。")
    if pkg.key == "details":
        match = re.fullmatch(r"#Details\.(\d{8}\.\d+\.\d+)", value)
        if not match or fields.get("X-Curse-Project-ID") != "61284":
            raise SkipUpdate("Details! 的來源或版本不符。")
        value = match[1]
    version = version_name(value)
    if pkg.key == "dialogueui" and version == "1.0.7c":
        # CurseForge file 9666149 was released as 1.0.7-d but retained the c TOC.
        marker = read_file("DialogueUI/Code/Dialogue/QuestHeaderWidget.lua")
        if hashlib.sha256(marker).hexdigest() == "2f6c5a1f45e2bf763b4c9ceba695f2645a561767ec33acd3887916b6280a07bd":
            return "1.0.7d"
    return version


def archived_version(pkg: Package, toc: bytes, files) -> str:
    return package_version(pkg, toc, lambda relative: files.get(relative.casefold(), ("", b""))[1])


def assert_plain(path: Path):
    info = path.lstat()
    if path.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise SkipUpdate(f"資料夾或檔案使用連結，請手動檢查 {path.name}")


def installed_toc(path: Path, name: str) -> bytes:
    folder = path / name
    assert_plain(folder)
    for toc in toc_names(name):
        file = folder / toc
        if file.is_file():
            assert_plain(file)
            return file.read_bytes()
    raise SkipUpdate("找不到插件版本檔。")


def installed_version(path: Path, pkg: Package, toc: bytes | None = None) -> str:
    def read_marker(relative):
        marker = path / relative
        if not marker.is_file():
            return b""
        assert_plain(marker)
        return marker.read_bytes()
    return package_version(pkg, installed_toc(path, pkg.anchor) if toc is None else toc, read_marker)


def trusted_url(url: str) -> bool:
    u = urllib.parse.urlsplit(url)
    return u.scheme == "https" and u.username is None and u.password is None and (
        u.netloc in {"api.cfwidget.com", "api.github.com", "github.com", "release-assets.githubusercontent.com",
                     "objects.githubusercontent.com"} or bool(re.fullmatch(r"[a-z0-9-]+\.forgecdn\.net", u.netloc)))


class VerifiedRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not trusted_url(newurl):
            raise SkipUpdate("下載重新導向至未列入的來源。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, limit: int):
    if not trusted_url(url):
        raise SkipUpdate("下載來源不在允許清單。")
    opener = urllib.request.build_opener(VerifiedRedirect())
    req = urllib.request.Request(url, headers={"User-Agent": "ForeverAddonUpdater/1.0",
                                               "Accept": "application/json, text/html"})
    # CFWidget may serve its cached index after a roughly 20-second upstream timeout.
    timeout = 35 if urllib.parse.urlsplit(url).hostname == "api.cfwidget.com" else 18
    with opener.open(req, timeout=timeout) as response:
        content = response.read(limit + 1)
    if len(content) > limit:
        raise SkipUpdate("來源回應超過檔案大小上限。")
    return content


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    digest: str = ""
    from_verified_file: bool = False


def forge_url(ident: int, filename: str) -> str:
    return f"https://edge.forgecdn.net/files/{ident // 1000}/{ident % 1000:03d}/{urllib.parse.quote(filename)}"


def curseforge_version(pkg: Package, file_id: int, filename: str, captured: str) -> str:
    # Only this author upload uses 1.0 in its filename but 1.2.1 in its TOC.
    if pkg.key == FOREVER_BULK_BUY.key and file_id == 9192504:
        if (pkg.source != FOREVER_BULK_BUY.source or pkg.anchor != FOREVER_BULK_BUY.anchor or pkg.folders
                or filename != "ForeverBulkBuy-1.0.zip"):
            raise SkipUpdate("商人批量購買的來源與已核對檔案不符。")
        return "1.2.1"
    return version_name(captured)


def verified_release(pkg: Package, patch: str, version: str | None) -> Release | None:
    item = pkg.verified_file
    if item is None or item.patch != patch:
        return None
    if (not pkg.source.split("/")[0].isdecimal() or type(item.file_id) is not int or item.file_id <= 0
            or type(item.size) is not int or not 0 < item.size <= MAX_ZIP
            or not re.fullmatch(r"!?[A-Za-z0-9_.+ -]{1,200}\.zip", item.filename, re.I)
            or not re.fullmatch(r"[0-9a-f]{64}", item.sha256)):
        raise SkipUpdate("已核對的作者檔案資料無效")
    match = re.fullmatch(pkg.archive, item.filename, re.I)
    if not match or not match.lastindex:
        raise SkipUpdate("已核對的作者檔名與套件不符")
    known = curseforge_version(pkg, item.file_id, item.filename, match[1])
    if pkg.key == FOREVER_BULK_BUY.key and item.file_id == 9192504 and item != FOREVER_BULK_BUY.verified_file:
        raise SkipUpdate("商人批量購買的已核對檔案資料不符。")
    if version is not None and version != known:
        return None
    return Release(known, forge_url(item.file_id, item.filename), item.size, "sha256:" + item.sha256, True)


def head_size(url: str) -> int:
    if not trusted_url(url):
        raise SkipUpdate("下載來源不在允許清單。")
    opener = urllib.request.build_opener(VerifiedRedirect())
    req = urllib.request.Request(url, method='HEAD', headers={'User-Agent':'ForeverAddonUpdater/1.0'})
    with opener.open(req, timeout=18) as response:
        size = int(response.headers.get('Content-Length', '0'))
    if not 0 < size <= MAX_ZIP:
        raise SkipUpdate("官方下載檔未提供有效大小，已保留現況。")
    return size


def github_release_data(repository: str, selector='latest', version_hint=None):
    import github_source
    return github_source.release_data(repository, selector, fetch, head_size,
                                      APP/'release-cache', version_hint)


def find_release(pkg: Package, patch: str, version: str | None = None) -> Release:
    version = version_name(version) if version is not None else None
    owner, project = pkg.source.split("/", 1)
    if owner.isdecimal():
        known = verified_release(pkg, patch, version)
        try:
            raw = fetch(f"https://api.cfwidget.com/{owner}", 6 * 1024**2)
        except (urllib.error.URLError, TimeoutError) as exc:
            if not known or (isinstance(exc, urllib.error.HTTPError) and not 500 <= exc.code < 600):
                raise
            return known
        data = json.loads(raw)
        project_url = f"https://www.curseforge.com/wow/addons/{project}"
        if str(data.get("id")) != owner or data.get("urls", {}).get("curseforge") != project_url:
            raise SkipUpdate("來源的專案資料有變動，需手動核對。")
        releases = []
        for file in data.get("files", []):
            name = file.get("name", "")
            match = re.fullmatch(pkg.archive, name, re.I)
            ident = file.get("id")
            if not (match and type(ident) is int and ident > 0 and file.get("type") == "release"
                    and patch in file.get("versions", []) and file.get("url") == f"{project_url}/files/{ident}"):
                continue
            actual = curseforge_version(pkg, ident, name, match[1])
            if version is not None and actual != version:
                continue
            url = forge_url(ident, name)
            digest = known.digest if known and url == known.url else ""
            if pkg.key == FOREVER_BULK_BUY.key and ident == 9192504:
                item = FOREVER_BULK_BUY.verified_file
                if int(file["filesize"]) != item.size:
                    raise SkipUpdate("商人批量購買的檔案大小與作者原檔不符。")
                digest = "sha256:" + item.sha256
            releases.append((ident, Release(actual, url, int(file["filesize"]), digest)))
        if releases:
            ident, found = max(releases, key=lambda item: item[0])
            if not known or ident >= pkg.verified_file.file_id:
                return found
        if known:
            return known
    else:
        # A portable copy may be taking over an existing, older installation.
        # Recover its exact original from author releases instead of guessing
        # that the installed (possibly translated) files are pristine.
        for page in range(1, 6) if version is not None else (1,):
            selector = f"?per_page=100&page={page}" if version is not None else "latest"
            data = github_release_data(pkg.source, selector, version)
            releases = data if version is not None else [data]
            if not isinstance(releases, list):
                raise SkipUpdate("作者發行清單格式無效。")
            if not releases:
                break
            for release in releases:
                if release.get("draft") or release.get("prerelease"):
                    continue
                for asset in release.get("assets", []):
                    match = re.fullmatch(pkg.archive, asset.get("name", ""), re.I)
                    url = asset.get("browser_download_url", "")
                    if (match and (version is None or version_name(match[1]) == version)
                            and url.startswith(f"https://github.com/{pkg.source}/releases/download/")):
                        return Release(version_name(match[1]), url, int(asset["size"]), asset.get("digest") or "")
    wanted = f"、插件版本 {version}" if version is not None else ""
    raise SkipUpdate(f"找不到適用於《永恆》{patch}{wanted} 的作者正式發行檔。")


def recover_baseline(pkg: Package, version: str, patch: str, interface: str,
                     folders: tuple[str, ...], baselines: Path):
    """Retrieve and validate an exact author original; never derive it from live files."""
    version = version_name(version)
    destination = baselines / f"{pkg.key}-{version}.zip"
    if destination.is_file():
        assert_plain(destination)
        return
    try:
        release = find_release(pkg, patch, version)
        if release.version != version or not 0 < release.size <= MAX_ZIP:
            raise SkipUpdate("舊版原版檔的版本或大小無效。")
        raw = fetch(release.url, MAX_ZIP)
        if (len(raw) != release.size
                or (release.digest and release.digest != "sha256:" + hashlib.sha256(raw).hexdigest())):
            raise SkipUpdate("舊版原版檔完整性驗證失敗。")
        with tempfile.TemporaryDirectory(prefix="舊版比對-", dir=baselines) as tmp:
            archive = Path(tmp) / "original.zip"
            archive.write_bytes(raw)
            original = read_zip(archive, folders)
            validate_package(original, pkg, archive_folders(pkg, folders, original), interface, version)
            if destination.exists():
                raise SkipUpdate("比對檔在準備期間有變動。")
            archive.rename(destination)
    except Exception as exc:
        raise SkipUpdate(f"無法補取 {version} 舊版原版比對檔，已保留插件；{process_error(exc)}") from exc


def unpacked_limit(folders: tuple[str, ...]) -> int:
    # The 1.7.2 artwork brings this one package to 435,329,674 bytes.
    if folders == (FOREVER_CHARACTER.anchor,):
        return 448 * 1024**2
    return MAX_UNPACKED


def read_zip(archive: Path, folders: tuple[str, ...]):
    allowed = {n.casefold(): n for n in folders}
    files = {}
    total = 0
    with zipfile.ZipFile(archive) as zipped:
        for item in zipped.infolist():
            raw = item.filename.replace("\\", "/")
            parts = raw.rstrip("/").split("/")
            if (not parts or any(not p or p in {".", ".."} or p[-1] in " ." or re.search(r'[<>:"|?*\x00-\x1f]', p)
                               or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", p.split(".")[0]) for p in parts)
                    or stat.S_ISLNK(item.external_attr >> 16)):
                raise SkipUpdate("ZIP 含有不安全的檔案路徑。")
            if raw.endswith("/") or parts[0].casefold() not in allowed:
                continue
            if len(parts) < 2:
                raise SkipUpdate("ZIP 的插件目錄結構無效。")
            parts[0] = allowed[parts[0].casefold()]
            relative = "/".join(parts)
            key = relative.casefold()
            total += item.file_size
            if key in files or total > unpacked_limit(folders) or len(files) >= 12000:
                raise SkipUpdate("ZIP 含有重複路徑或超出解壓上限。")
            files[key] = (relative, zipped.read(item))
    return files


def read_live(addons: Path, folders: tuple[str, ...]):
    files = {}
    total = 0
    for name in folders:
        root = addons / name
        assert_plain(root)
        for dirpath, dirs, names in os.walk(root, followlinks=False):
            parent = Path(dirpath)
            for child in dirs + names:
                assert_plain(parent / child)
            for filename in names:
                file = parent / filename
                relative = file.relative_to(addons).as_posix()
                total += file.stat().st_size
                if total > unpacked_limit(folders):
                    raise SkipUpdate("現有插件檔案超過處理上限。")
                files[relative.casefold()] = (relative, file.read_bytes())
    return files


def archived_toc(files, folder: str):
    return next((files[f"{folder}/{name}".casefold()][1] for name in toc_names(folder)
                 if f"{folder}/{name}".casefold() in files), None)


def bundles_forever_core(pkg: Package) -> bool:
    return pkg.key == "shortest" and pkg.anchor == "ShortestPathForever" and FOREVER_CORE.anchor in pkg.folders


def embeds_forever_core(pkg: Package, fields) -> bool:
    return bundles_forever_core(pkg) and fields.get("X-Forever-Core-Embed") == "1"


def validate_forever_core_identity(fields):
    project = fields.get("X-Curse-Project-ID", "").strip()
    if project == "1796337" or (not project and fields.get("X-Website") == "https://github.com/cjber/forever-core"):
        return
    raise SkipUpdate("無法確認此 ForeverCore 是原作者的套件，已保留現況。")


def archive_folders(pkg: Package, folders: tuple[str, ...], files) -> tuple[str, ...]:
    toc = archived_toc(files, pkg.anchor)
    if toc and embeds_forever_core(pkg, toc_fields(toc)):
        return tuple(folder for folder in folders if folder != "ForeverCore")
    return folders


def toc_load_files(line: str):
    """Check every locale promised by a conditional TOC entry, without rewriting the TOC."""
    line = line.strip()
    filename = re.split(r"\s+\[", line, maxsplit=1)[0].replace("\\", "/")
    if filename.startswith("#") or not filename.lower().endswith((".lua", ".xml")):
        return ()
    # WoW Forever expands the client-specific token using the Camelot suffix.
    filename = filename.replace("[Game]", "Camelot")
    if "[TextLocale]" not in filename:
        return (filename,)
    allow = re.search(r"\[AllowLoadTextLocale\s+([^\]]+)\]", line)
    locales = [part.strip() for part in allow[1].split(",")] if allow else []
    if not locales or any(not re.fullmatch(r"[a-z]{2}[A-Z]{2}", locale) for locale in locales):
        raise SkipUpdate(f"無法驗證 TOC 語系載入條件 {filename}")
    return tuple(filename.replace("[TextLocale]", locale) for locale in locales)


def validate_package(files, pkg: Package, folders: tuple[str, ...], interface: str, version: str):
    for folder in folders:
        toc = archived_toc(files, folder)
        if toc is None:
            raise SkipUpdate(f"套件缺少已安裝的模組 {folder}")
        fields = toc_fields(toc)
        if pkg is FOREVER_CORE:
            validate_forever_core_identity(fields)
        if interface not in re.findall(r"\d+", fields.get("Interface", "")):
            raise SkipUpdate(f"{folder} 的 TOC 未標示目前《永恆》介面版本 {interface}。")
        if folder == pkg.anchor and archived_version(pkg, toc, files) != version:
            raise SkipUpdate("ZIP 內版本與發布版本不一致。")
        load_files = set()
        for line in toc.decode("utf-8-sig").splitlines():
            for filename in toc_load_files(line):
                load_files.add(filename.casefold())
                if f"{folder}/{filename}".casefold() not in files:
                    raise SkipUpdate(f"{folder} 缺少 TOC 載入檔 {filename}")
        if folder == pkg.anchor and embeds_forever_core(pkg, fields):
            core_scripts = {f"libs/forevercore/{name}" for name in ("core/loader.lua", "begin.lua", "core.lua", "end.lua")}
            if not core_scripts <= load_files:
                raise SkipUpdate("最短路線的 TOC 缺少內嵌 ForeverCore 載入項目。")


def normalized_text(data: bytes) -> str:
    # Some existing localized files have CRCRLF from repeated Windows writes.
    # Treat that as one line break; keep real blank CRLF/CRLF lines separate.
    return re.sub(r"\r+\n", "\n", data.decode("utf-8-sig")).replace("\r", "\n")


def merge_text(base: bytes, local: bytes, fresh: bytes, temp: Path, relative: str) -> bytes:
    git = shutil.which("git")
    if not git:
        return merge_text_python(base, local, fresh, relative)
    if PurePosixPath(relative).suffix.lower() not in {".lua", ".toc", ".xml", ".md", ".txt", ".json"}:
        raise SkipUpdate(f"本機和新版都修改了 {relative}")
    paths = [temp / name for name in ("local.txt", "base.txt", "new.txt")]
    for path, contents in zip(paths, (local, base, fresh)):
        path.write_bytes(normalized_text(contents).encode("utf-8"))
    result = subprocess.run([git, "merge-file", "-p", "--", *map(str, paths)], capture_output=True,
                            timeout=15, creationflags=NO_WINDOW)
    if result.returncode == 1:
        # Git also conflicts on adjacent, non-overlapping line edits. The built-in
        # merger can resolve only provably separate edits; overlaps still stop.
        return merge_text_python(base, local, fresh, relative)
    if result.returncode:
        raise SkipUpdate(f"本機修改與新版有衝突 {relative}")
    bom = b"\xef\xbb\xbf" if fresh.startswith(b"\xef\xbb\xbf") else b""
    return bom + (result.stdout.replace(b"\n", b"\r\n") if b"\r\n" in fresh else result.stdout)


def merge_text_python(base: bytes, local: bytes, fresh: bytes, relative: str) -> bytes:
    """Conservative three-way fallback for friends' computers without Git."""
    if PurePosixPath(relative).suffix.lower() not in {".lua", ".toc", ".xml", ".md", ".txt", ".json"}:
        raise SkipUpdate(f"本機和新版都修改了 {relative}")
    original, ours, theirs = (normalized_text(b).splitlines(keepends=True)
                              for b in (base, local, fresh))
    def changes(lines):
        return [(i, j, lines[a:b]) for kind, i, j, a, b in
                difflib.SequenceMatcher(None, original, lines, autojunk=False).get_opcodes() if kind != "equal"]
    local_edits, new_edits = changes(ours), changes(theirs)
    edits = list(local_edits)
    for right in new_edits:
        if right in edits:
            continue
        a, b, _ = right
        for c, d, _ in local_edits:
            overlap = max(a, c) < min(b, d)
            # Boundary insertions are ordered before/after the replaced span.
            # Competing insertions or an insertion inside another edit conflict.
            insertion = ((a == b and c == d and a == c) or
                         (a == b and c < a < d) or (c == d and a < c < b))
            if overlap or insertion:
                raise SkipUpdate(f"本機修改與新版有衝突 {relative}")
        edits.append(right)
    result = list(original)
    for i, j, replacement in sorted(edits, key=lambda e: (e[0], e[1]), reverse=True):
        result[i:j] = replacement
    output = "".join(result)
    if b"\r\n" in fresh:
        output = output.replace("\n", "\r\n")
    return (b"\xef\xbb\xbf" if fresh.startswith(b"\xef\xbb\xbf") else b"") + output.encode("utf-8")


def customize_package(pkg: Package, upstream, temp: Path, folders: tuple[str, ...], customizations: Path | None = None):
    customizations = customizations if customizations is not None else CUSTOMIZATIONS
    base_zip = customizations / pkg.key / "base.zip"
    local_zip = customizations / pkg.key / "local.zip"
    if not base_zip.is_file() or not local_zip.is_file():
        return upstream
    base = read_zip(base_zip, folders)
    local = read_zip(local_zip, folders)
    relevant = {k: v for k, v in upstream.items() if k in base or k in local}
    merged, _ = merge_files(base, local, relevant, temp)
    result = dict(upstream)
    for key in base.keys() | local.keys():
        result.pop(key, None)
    result.update(merged)
    return result


def recognized_package(pkg: Package, original, live, temp: Path, folders: tuple[str, ...], customizations: Path):
    """Recognize known translated files, leaving unrelated personal files for merging."""
    base_zip, local_zip = (customizations / pkg.key / f"{label}.zip" for label in ("base", "local"))
    if not base_zip.is_file() or not local_zip.is_file():
        return None
    try:
        expected = customize_package(pkg, original, temp, folders, customizations)
    except SkipUpdate:
        # A current translation may not apply backwards to an older author file.
        # This is only recognition; the desired package is still validated later.
        return None
    touched = set(read_zip(base_zip, folders)) | set(read_zip(local_zip, folders))
    for key in touched:
        left, right = live.get(key), expected.get(key)
        if left is None or right is None:
            if left is not right:
                return None
        elif left[1] != right[1]:
            try:
                if normalized_text(left[1]) != normalized_text(right[1]):
                    return None
            except UnicodeError:
                return None
    return expected if touched else None


def previous_package(pkg: Package, original, live, temp: Path, folders: tuple[str, ...],
                     customizations: Path, previous_customizations: Path | Callable[[], Path] | None):
    """Recognize a shipped historical translation only from its exact live files.

    A fresh portable manager has no catalog state; a manually upgraded client may
    still name an older catalog. Never try to apply today's translation backwards
    to an older author database in either case. Unrecognized edits still use the
    normal conservative merge and are never overwritten by this recovery path.
    """
    recognized = recognized_package(pkg, original, live, temp, folders, customizations)
    if recognized is not None:
        return recognized
    toc = next((original.get(f"{pkg.anchor}/{name}".casefold()) for name in toc_names(pkg.anchor)
                if f"{pkg.anchor}/{name}".casefold() in original), None)
    version = archived_version(pkg, toc[1], original) if toc else ""
    archive = customizations / "history.zip"
    if version and archive.is_file():
        name = f"{pkg.key}-{version}"
        historical = read_zip(archive, (name,))
        if historical:
            root = temp / "history" / name
            target = root / pkg.key
            target.mkdir(parents=True)
            for label in ("base", "local"):
                item = historical.get(f"{name}/{label}.zip".casefold())
                if item is None:
                    raise SkipUpdate("舊版整合比對資料不完整，已保留現況。")
                (target / f"{label}.zip").write_bytes(item[1])
            expected = customize_package(pkg, original, temp, folders, root)
            touched = set(read_zip(target / "base.zip", folders)) | set(read_zip(target / "local.zip", folders))
            def same(key):
                left, right = live.get(key), expected.get(key)
                if left is None or right is None:
                    return left is right
                if left[1] == right[1]:
                    return True
                try:
                    return normalized_text(left[1]) == normalized_text(right[1])
                except UnicodeError:
                    return False
            if touched and all(same(key) for key in touched):
                return expected
    if original and all(k in live and live[k][1] == value[1] for k, value in original.items()):
        return original
    previous_root = previous_customizations() if callable(previous_customizations) else previous_customizations
    return customize_package(pkg, original, temp, folders, previous_root)


def validate_dependencies(files, addons: Path, folders: tuple[str, ...]):
    available = {n.casefold() for n in folders}
    for folder in folders:
        toc = archived_toc(files, folder)
        if toc is None:
            raise SkipUpdate(f"套件缺少模組 {folder}")
        fields = toc_fields(toc)
        # BugSack declares optional load order but exits without a collector.
        if folder == "BigWigs_Forever":
            minimum = fields.get("X-BigWigs-Minimum", "")
            if not minimum.isdecimal() or "BigWigs" not in re.split(r"[,\s]+", fields.get("Dependencies", "")):
                raise SkipUpdate("永恆團本包缺少 BigWigs 版本需求。")
            if not (addons / "BigWigs").is_dir() or version_order(installed_version(addons, BIGWIGS)) < version_order(minimum):
                raise SkipUpdate(f"永恆團本包需要 BigWigs {minimum} 以上。")
        if folder == "BugSack":
            fields["RequiredDeps"] = fields.get("RequiredDeps", "") + " !BugGrabber"
        for name in ("Dependencies", "RequiredDeps"):
            for dep in re.split(r"[,\s]+", fields.get(name, "").strip()):
                if not dep or dep.startswith("Blizzard_") or dep.casefold() in available:
                    continue
                if not (addons / dep).is_dir() or not any((addons / dep / t).is_file() for t in toc_names(dep)):
                    raise SkipUpdate(f"{folder} 需要先安裝 {dep}")


def merge_files(base, current, fresh, temp: Path):
    merged = {}
    preserved = 0
    for key in sorted(base.keys() | current.keys() | fresh.keys()):
        old = base.get(key)
        local = current.get(key)
        new = fresh.get(key)
        old_data, local_data, new_data = (item[1] if item else None for item in (old, local, new))
        if local_data == old_data or local_data == new_data:
            chosen = new
        elif new_data == old_data:
            chosen = (new[0], local[1]) if local and new else local
            preserved += 1
        elif all(item is not None for item in (old, local, new)):
            chosen = new[0], merge_text(old_data, local_data, new_data, temp, new[0])
            preserved += 1
        else:
            raise SkipUpdate(f"新增或移除的檔案與本機修改衝突 {(local or new or old)[0]}")
        if chosen is not None:
            merged[key] = chosen
    return merged, preserved


def install_package(pkg: Package, release: Release, addons: Path, folders: tuple[str, ...],
                    current_version: str | None, interface: str, backups: Path, baselines: Path, running,
                    customizations: Path | None = None, previous_customizations: Path | None = None):
    old_zip = baselines / f"{pkg.key}-{current_version}.zip" if current_version else None
    if old_zip and not old_zip.is_file() and current_version != release.version:
        raise SkipUpdate(f"缺少 {current_version} 舊版原版比對檔，已保留插件，請重新執行更新以補取。")
    if not 0 < release.size <= MAX_ZIP:
        raise SkipUpdate("下載大小超過上限或無效。")
    raw = fetch(release.url, MAX_ZIP)
    if len(raw) != release.size or (release.digest and release.digest != "sha256:" + hashlib.sha256(raw).hexdigest()):
        raise SkipUpdate("下載檔完整性檢查失敗。")

    backups.mkdir(parents=True, exist_ok=True)
    assert_plain(backups)
    if backups.resolve().drive != addons.resolve().drive:
        raise SkipUpdate("備份和插件目錄必須位於同一個磁碟。")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    with tempfile.TemporaryDirectory(prefix="準備-", dir=backups) as tmp:
        work = Path(tmp)
        archive = work / "release.zip"
        archive.write_bytes(raw)
        upstream = read_zip(archive, folders)
        managed_folders = folders
        folders = archive_folders(pkg, managed_folders, upstream)
        if folders != managed_folders:
            # A standalone Core may still carry shared settings or be used by other addons.
            upstream = {key: entry for key, entry in upstream.items() if not key.startswith("forevercore/")}
        existing = tuple(name for name in folders if (addons / name).exists())
        if not current_version and existing:
            raise SkipUpdate("主插件缺少但仍有其他模組，請先手動確認，避免覆蓋現有檔案。")
        validate_package(upstream, pkg, folders, interface, release.version)
        validate_dependencies(upstream, addons, folders)
        live = read_live(addons, existing)
        if current_version:
            if old_zip.is_file():
                assert_plain(old_zip)
            original = read_zip(old_zip if old_zip.is_file() else archive, existing)
            root_toc = archived_toc(original, pkg.anchor)
            if not root_toc or archived_version(pkg, root_toc, original) != current_version:
                raise SkipUpdate("原版 ZIP 與現有版本不相符。")
            if customizations is not None:
                previous = previous_package(pkg, original, live, work, existing,
                                            customizations, previous_customizations)
                desired = customize_package(pkg, upstream, work, folders, customizations)
                merged, count = merge_files(previous, live, desired, work)
            else:
                merged, count = merge_files(original, live, upstream, work)
        else:
            merged, count = customize_package(pkg, upstream, work, folders, customizations), 0
        if archive_folders(pkg, managed_folders, merged) != folders:
            raise SkipUpdate("本機修改影響 ForeverCore 的載入方式，已保留現況。")
        validate_package(merged, pkg, folders, interface, release.version)
        unchanged = current_version == release.version and existing == folders and merged == live
        prepared = work / "new"
        if not unchanged:
            for relative, content in merged.values():
                out = prepared / relative
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(content)
            if read_live(prepared, folders) != merged:
                raise SkipUpdate("更新暫存檔與預期內容不符。")
        new_zip = baselines / f"{pkg.key}-{release.version}.zip"
        if new_zip.exists():
            assert_plain(new_zip)
            if new_zip.read_bytes() != raw:
                raise SkipUpdate("原作者重發了同版號檔案，請手動核對。")
        if (running() or read_live(addons, existing) != live
                or tuple(name for name in folders if (addons / name).exists()) != existing):
            raise SkipUpdate("遊戲已開啟或插件目錄在更新期間有變動。")
        if not new_zip.exists():
            # Keep the pristine archive for the next three-way comparison.
            pending_zip = new_zip.with_name(f".{uuid.uuid4().hex}.tmp")
            pending_zip.write_bytes(raw)
            pending_zip.rename(new_zip)

        if unchanged:
            return None, count

        backup = backups / f"{stamp}-{pkg.key}-{current_version}-{uuid.uuid4().hex[:6]}" if existing else None
        if backup:
            backup.mkdir()
        moved = []
        installed = []
        try:
            for name in folders:
                if (addons / name).resolve().parent != addons.resolve():
                    raise SkipUpdate("插件目錄不在預期路徑。")
                if name in existing:
                    (addons / name).rename(backup / name)
                    moved.append(name)
                (prepared / name).rename(addons / name)
                installed.append(name)
            if read_live(addons, folders) != merged:
                raise SkipUpdate("安裝後檔案驗證失敗。")
        except Exception:
            for name in reversed(installed):
                (addons / name).rename(prepared / name)
            for name in reversed(moved):
                (backup / name).rename(addons / name)
            raise
    return backup, count


def process_error(exc: Exception) -> str:
    if isinstance(exc, urllib.error.HTTPError):
        import github_source
        if github_source.quota_error(exc):
            return "GitHub 查詢暫時達到額度上限，已保留插件；請稍後再試。"
        return f"來源目前無法讀取（HTTP {exc.code}）"
    return str(exc)


def delete_replaced_file(path: Path, parent: Path, directory: bool):
    """Delete only a verified direct child of the updater-owned directory."""
    path = path.absolute()
    parent = parent.resolve(strict=True)
    assert_plain(path)
    target = path.resolve(strict=True)
    if path.parent.resolve(strict=True) != parent or target.parent != parent:
        raise OSError("待清理檔案不在預期的資料夾內")
    if target.is_dir() != directory or (not directory and not target.is_file()):
        raise OSError("待清理檔案類型不符")
    if directory:
        shutil.rmtree(target)
    else:
        target.unlink()


@contextmanager
def update_lock(baselines: Path):
    import msvcrt

    with (baselines / ".update.lock").open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise SkipUpdate("另一個更新器視窗正在更新。") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def run_updates(apply: bool, report, addons: Path | None = None, game: Path = GAME,
                backups: Path | None = None, baselines: Path | None = None, running=game_running, catalog=None):
    game = resolve_game(game)
    target = game / "_forever_/Interface/AddOns"
    if addons is not None and addons.absolute() != target:
        raise SkipUpdate("插件位置與選定的《永恆》遊戲資料夾不符。")
    addons = target
    backups = backups if backups is not None else backup_location(game)
    baselines = baselines if baselines is not None else baseline_location(game)
    patch, interface = client_patch(game)
    if apply and running():
        raise SkipUpdate("請完全關閉《魔獸世界》後，再按一次「一鍵更新」。")
    if apply:
        addons.mkdir(parents=True, exist_ok=True)
        baselines.mkdir(parents=True, exist_ok=True)
        assert_plain(baselines)
    # Also lock the selected client, even when two portable copies are running.
    with (update_lock(addons.parent) if apply else nullcontext()), (update_lock(baselines) if apply else nullcontext()):
        return update_packages(apply, report, addons, backups, baselines, running, patch, interface, catalog)


def check_retirement_deps(addons: Path, paths, label: str):
    names = {path.name.casefold() for path in paths}
    for toc in addons.glob("*/*.toc"):
        if toc.parent.name.casefold() in names:
            continue
        assert_plain(toc.parent)
        assert_plain(toc)
        fields = toc_fields(toc.read_bytes())
        dependencies = " ".join(fields.get(field, "") for field in ("Dependencies", "RequiredDeps", "Dep"))
        if names.intersection(re.split(r"[,\s]+", dependencies.casefold())):
            raise SkipUpdate(f"{toc.parent.name} 仍需要 {label}。")

def verify_replacement(pkg, replacement, addons, baselines, interface):
    baseline = baselines / f"{pkg.key}-{replacement.version}.zip"
    assert_plain(baseline)
    if (baseline.stat().st_size != replacement.size or
            (replacement.digest and replacement.digest != "sha256:" + hashlib.sha256(baseline.read_bytes()).hexdigest())):
        raise SkipUpdate(f"{pkg.label}原版檔未通過完整性檢查。")
    original = read_zip(baseline, pkg.managed_folders)
    live = read_live(addons, pkg.managed_folders)
    validate_package(original, pkg, pkg.managed_folders, interface, replacement.version)
    validate_package(live, pkg, pkg.managed_folders, interface, replacement.version)
    validate_dependencies(live, addons, pkg.managed_folders)
    if original.keys() - live.keys():
        raise SkipUpdate(f"{pkg.label}缺少檔案。")


def managed_dbm(addons, state):
    """An older integrated Hub or the old catalog state identifies an upgrade."""
    if any(key in state for key in (*DBM_FOLDERS, "dbm-pending")):
        return True
    try:
        fields = toc_fields(installed_toc(addons, "XiaoHeiAddonHub"))
        return ("DBM-Core" in re.split(r"[,\s]+", fields.get("OptionalDeps", ""))
                and version_order(fields.get("Version", "")) < version_order("0.2.15"))
    except (OSError, SkipUpdate, UnicodeError):
        return False


# SHA-256 of each original archive and its sorted installed-file manifest.
# A version string alone does not authorize deleting a user's own files.
LEGACY_ALERT_FOLDERS = {p.key: p.managed_folders for p in LEGACY_RAID_PACKAGES}
LEGACY_ALERT_ORIGINALS = {
    "bigwigs-431.1.zip": (BIGWIGS.verified_file.sha256,
                          "7458fef6d717b8719b2d436e9be7d0f76b61039614d7989c21cfa4802c2670fd"),
    "bigwigs-forever-12.1.7.zip": (BIGWIGS_FOREVER.verified_file.sha256,
                                   "73c937ca049d3071bec1b10b1ab56c728cf66b8ac663bb8b31652a8f798efa3f"),
    "bigwigs-forever-12.1.16.zip": ("7071d1243a40db41d021d03880b27cdd07621c1e53416f4bc5841a3421f89043",
                                    "5e39f77cd3564656d6ddd25526223bd5b1d367d505e60f09be12cea1d357dd93"),
    "kazboss-0.25.1.zip": (KAZ_BOSS_TIMERS.verified_file.sha256,
                           "76198cc96c6dae225b42d4cc199d58857e5debc2f7884fdf9d15326edd127fff"),
}


def old_alert_hub(addons):
    try:
        fields = toc_fields(installed_toc(addons, "XiaoHeiAddonHub"))
        deps = set(re.split(r"[,\s]+", fields.get("OptionalDeps", "")))
        return (fields.get("Version") in {"0.2.15", "0.2.16", "0.2.17", "0.2.18"}
                and {"BigWigs", "KazBossTimers"} <= deps)
    except (OSError, SkipUpdate, UnicodeError):
        return False


def retire_dbm(addons, baselines, backups, releases, interface, running):
    retire_alert_set(addons, baselines, backups, releases, interface, running, DBM_FOLDERS, DBM_ORIGINALS, "DBM")


def retire_alert_set(addons, baselines, backups, releases, interface, running, groups, known_files, label):
    """Move the whole recognized alert set together, then recheck before cleanup."""
    for package in RAID_PACKAGES:
        if package.key not in releases:
            raise SkipUpdate(f"新團本插件尚未全部驗證，已保留 {label}。")
        verify_replacement(package, releases[package.key], addons, baselines, interface)
    paths, originals, archives = [], {}, {}
    for key, folders in groups.items():
        paths_in_group = [addons / name for name in folders]
        if not any(path.exists() for path in paths_in_group):
            continue
        for path in paths_in_group:
            if path.exists():
                assert_plain(path)
            if not path.is_dir() or path.resolve().parent != addons.resolve():
                raise SkipUpdate(f"{label} 模組不完整或路徑不符，已保留。")
        live = read_live(addons, folders)
        version = version_name(toc_fields(installed_toc(addons, folders[0])).get("Version", ""))
        archive = baselines / f"{key}-{version}.zip"
        known = known_files.get(archive.name)
        tree = sorted((path, hashlib.sha256(data).hexdigest()) for path, data in live.values())
        if not known or hashlib.sha256(json.dumps(tree).encode()).hexdigest() != known[1]:
            raise SkipUpdate(f"{label} 版本未收錄或有個人修改，已保留全套。")
        if archive.exists():
            if archive.resolve().parent != baselines.resolve():
                raise SkipUpdate(f"{label} 的基準檔位置不符。")
            assert_plain(archive)
            if hashlib.sha256(archive.read_bytes()).hexdigest() != known[0]:
                raise SkipUpdate(f"{label} 原版 ZIP 不符，已保留全套。")
            archives[archive] = known[0]
        paths.extend(paths_in_group)
        originals.update(live)
    if not paths:
        return
    check_retirement_deps(addons, paths, label)
    backups.mkdir(parents=True, exist_ok=True)
    assert_plain(backups)
    if running():
        raise SkipUpdate(f"遊戲已開啟，已保留 {label}。")
    stage = backups / f"alerts-{uuid.uuid4().hex}"
    stage.mkdir()
    moved = []
    try:
        for path in [*paths, *archives]:
            assert_plain(path)
            expected_parent = baselines if path in archives else addons
            if path.resolve().parent != expected_parent.resolve() or stage.resolve().parent != backups.resolve():
                raise SkipUpdate("移除路徑已變更。")
            path.rename(stage / path.name)
            moved.append(path)
        if read_live(stage, tuple(path.name for path in paths)) != originals or any(
                hashlib.sha256((stage / path.name).read_bytes()).hexdigest() != digest
                for path, digest in archives.items()):
            raise SkipUpdate(f"{label} 檔案在移除期間變動，已還原。")
        if running():
            raise SkipUpdate(f"遊戲已開啟，已還原 {label}。")
    except Exception:
        for path in reversed(moved):
            (stage / path.name).rename(path)
        stage.rmdir()
        raise
    delete_replaced_file(stage, backups, True)


def retire_skill_meter(addons, baselines, backups, replacement, interface, running):
    """Remove only the unmodified 1.5.0 files, even when a fresh manager has no baseline."""
    verify_replacement(DETAILS, replacement, addons, baselines, interface)
    name = "SkillDamageMeter"
    folder = addons / name
    assert_plain(folder)
    if folder.resolve(strict=True).parent != addons.resolve():
        raise SkipUpdate("舊傷害表路徑不符。")
    check_retirement_deps(addons, [folder], name)
    live = read_live(addons, (name,))
    tree = sorted((path, hashlib.sha256(data).hexdigest()) for path, data in live.values())
    if hashlib.sha256(json.dumps(tree).encode()).hexdigest() != SKILL_METER_TREE:
        raise SkipUpdate("舊傷害表版本不同或有個人修改，已保留。")
    archive = baselines / "skillmeter-1.5.0.zip"
    has_zip = archive.exists()
    if has_zip:
        assert_plain(archive)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != SKILL_METER_ZIP:
            raise SkipUpdate("舊傷害表原版 ZIP 不符。")
    backups.mkdir(parents=True, exist_ok=True)
    assert_plain(backups)
    if running():
        raise SkipUpdate("遊戲已開啟，已保留舊傷害表。")
    stage = backups / f"SkillDamageMeter-{uuid.uuid4().hex}"
    stage.mkdir()
    folder.rename(stage / name)
    try:
        if has_zip:
            archive.rename(stage / archive.name)
            if hashlib.sha256((stage / archive.name).read_bytes()).hexdigest() != SKILL_METER_ZIP:
                raise SkipUpdate("舊版 ZIP 在移除期間變動。")
        if running() or read_live(stage, (name,)) != live:
            raise SkipUpdate("遊戲已開啟或檔案有變動，已還原舊傷害表。")
    except Exception:
        (stage / name).rename(folder)
        if (stage / archive.name).exists():
            (stage / archive.name).rename(archive)
        stage.rmdir()
        raise
    delete_replaced_file(stage, backups, True)


def retire_atlasloot(addons: Path, baselines: Path, backups: Path, folders: tuple[str, ...],
                     replacement: Release, interface: str, running):
    pkg = DUNGEON_JOURNAL
    verify_replacement(pkg, replacement, addons, baselines, interface)
    atlas = ATLASLOOT_FOREVER
    paths = [addons / name for name in folders]
    core = addons / atlas.anchor
    for path in paths:
        assert_plain(path)
        if path.resolve().parent != addons.resolve():
            raise SkipUpdate("AtlasLoot 模組不在預期路徑。")
        fields = toc_fields(installed_toc(addons, path.name))
        if ("AtlasLoot Forever" not in fields.get("Title", "")
                or not re.search(r"\b16\d{3}\b", fields.get("Interface", ""))
                or (path == core and fields.get("X-Curse-Project-ID") != "1422985")):
            raise SkipUpdate(f"無法辨認 {path.name} 為 AtlasLoot Forever。")

    check_retirement_deps(addons, paths, "AtlasLoot")

    # Keep a complete, restorable copy outside AddOns, including personal files.
    # Move the core last so an interrupted migration can still identify its version.
    original_atlas = None
    if core in paths:
        paths.remove(core)
        archive = baselines / f"{atlas.key}-{installed_version(addons, atlas)}.zip"
        if archive.exists():
            assert_plain(archive)
            original_atlas = archive
        paths.append(core)
    if running():
        raise SkipUpdate("遊戲已重新開啟，已保留 AtlasLoot。")
    backups.mkdir(parents=True, exist_ok=True)
    assert_plain(backups)
    backup = backups / f"AtlasLoot-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
    backup.mkdir()
    moved = []
    try:
        if original_atlas:
            saved = backup / original_atlas.name
            shutil.copy2(original_atlas, saved)
            if saved.read_bytes() != original_atlas.read_bytes():
                raise OSError("AtlasLoot 原版 ZIP 備份驗證失敗。")
        for path in paths:
            path.rename(backup / path.name)
            moved.append(path)
        if running():
            raise OSError("遊戲已重新開啟，已還原 AtlasLoot。")
        if original_atlas:
            original_atlas.unlink()
    except OSError:
        for path in reversed(moved):
            (backup / path.name).rename(path)
        if original_atlas:
            (backup / original_atlas.name).unlink(missing_ok=True)
        backup.rmdir()
        raise


def update_packages(apply, report, addons, backups, baselines, running, patch, interface, catalog=None):
    planned = catalog.packages if catalog is not None else PACKAGES
    # An earlier cached catalog must not silently bring back a second announcer.
    if (addons / RURUTIA_COMBAT.anchor).is_dir() and (addons / DUNGEON_NAV.anchor).is_dir():
        try:
            installed = toc_fields(installed_toc(addons, "XiaoHeiAddonHub"))
            if version_order(installed.get("Version", "")) >= version_order("0.2.19"):
                planned = tuple(p for p in planned if p.key not in LEGACY_ALERT_FOLDERS)
        except (OSError, SkipUpdate, UnicodeError):
            pass
    shortest = next((pkg for pkg in planned if bundles_forever_core(pkg)), None)
    if shortest and (addons / FOREVER_CORE.anchor).exists():
        # Process this after Shortest Path, which may switch from the old bundle to the embedded format.
        planned = (*planned, FOREVER_CORE)
    state_file = baselines / ".catalog-state.json"
    if state_file.is_file():
        state = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise SkipUpdate("整合版本紀錄損壞，請手動檢查")
    else:
        state = {}
    def record(key=None):
        if catalog is not None and catalog.identity is not None:
            if key is not None:
                state[key] = catalog.identity
            pending = state_file.with_name(f".{uuid.uuid4().hex}.tmp")
            pending.write_text(json.dumps(state), encoding="utf-8")
            pending.replace(state_file)
    def previous(key):
        from online import previous_customizations
        return previous_customizations(state.get(key))
    tracked = {folder.casefold() for p in planned for folder in p.managed_folders} | {"xiaoheiaddonhub"}
    atlas_folders = ()
    if DUNGEON_JOURNAL in planned and tracked.isdisjoint(name.casefold() for name in ATLASLOOT_FOREVER.managed_folders):
        atlas_folders = tuple(name for name in ATLASLOOT_FOREVER.managed_folders if (addons / name).exists())
        tracked.update(name.casefold() for name in atlas_folders)
    retire_meter = (DETAILS in planned and "skilldamagemeter" not in tracked
                    and (addons / "SkillDamageMeter").is_dir())
    if retire_meter:
        tracked.add("skilldamagemeter")
    replace_ready = all(p in planned for p in RAID_PACKAGES)
    legacy_names = {name.casefold() for group in LEGACY_ALERT_FOLDERS.values() for name in group}
    replace_alerts = (replace_ready and legacy_names.isdisjoint(tracked)
                      and any((addons / name).exists() for group in LEGACY_ALERT_FOLDERS.values() for name in group)
                      and (any(key in state for key in (*LEGACY_ALERT_FOLDERS, "alerts-pending"))
                           or old_alert_hub(addons)))
    if replace_alerts:
        tracked.update(legacy_names)
        if apply and not any(key in state for key in LEGACY_ALERT_FOLDERS):
            record("alerts-pending")
    dbm_names = {name.casefold() for folders in DBM_FOLDERS.values() for name in folders}
    replace_dbm = (all(p in planned for p in RAID_PACKAGES) and dbm_names.isdisjoint(tracked)
                   and any((addons / name).exists() for folders in DBM_FOLDERS.values() for name in folders)
                   and managed_dbm(addons, state))
    if replace_dbm:
        tracked.update(dbm_names)
        # The old Hub may be upgraded even when an author download fails.
        if apply and not any(key in state for key in DBM_FOLDERS):
            record("dbm-pending")
    elif (apply and all(p in planned for p in RAID_PACKAGES) and dbm_names.isdisjoint(tracked)
          and any(key in state for key in (*DBM_FOLDERS, "dbm-pending"))
          and not any((addons / name).exists() for folders in DBM_FOLDERS.values() for name in folders)):
        for key in (*DBM_FOLDERS, "dbm-pending"):
            state.pop(key, None)
        record()
    raid_releases = {}
    details_release = None
    dungeon_release = None
    for folder in sorted(addons.iterdir() if addons.is_dir() else [], key=lambda path: path.name.casefold()):
        if (folder.name.casefold() not in tracked and folder.is_dir()
                and any(toc.is_file() for toc in folder.glob("*.toc"))):
            report(folder.name, "—", "—", UNMANAGED_ADDON_STATUS)

    updated = available = skipped = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        releases = {pkg.key: pool.submit(find_release, pkg, patch) for pkg in planned}
        for pkg in planned:
            current = latest = "—"
            try:
                exists = (addons / pkg.anchor).exists()
                standalone = pkg is FOREVER_CORE
                if standalone:
                    if not exists:
                        continue
                    if shortest and (addons / shortest.anchor).exists():
                        shortest_toc = installed_toc(addons, shortest.anchor)
                        if not embeds_forever_core(shortest, toc_fields(shortest_toc)):
                            continue
                toc = installed_toc(addons, pkg.anchor) if exists else None
                if standalone:
                    validate_forever_core_identity(toc_fields(toc))
                current = installed_version(addons, pkg, toc) if toc is not None else None
                release = releases[pkg.key].result()
                latest = release.version
                folders = pkg.managed_folders
                embedded = toc is not None and embeds_forever_core(pkg, toc_fields(toc))
                missing = any(not (addons / name).is_dir() for name in folders
                              if not (embedded and name == "ForeverCore"))
                no_baseline = not (baselines / f"{pkg.key}-{current}.zip").is_file()
                active_catalog = None if standalone else catalog
                new_catalog = (active_catalog is not None and active_catalog.identity is not None
                               and state.get(pkg.key) != active_catalog.identity)
                if current and (version_order(latest) < version_order(current)
                                or (latest == current and not missing and not no_baseline and not new_catalog)):
                    if atlas_folders and pkg == DUNGEON_JOURNAL and latest == current:
                        dungeon_release = release
                    if retire_meter and pkg == DETAILS and latest == current:
                        details_release = release
                    if (replace_dbm or replace_alerts) and pkg in RAID_PACKAGES and latest == current:
                        raid_releases[pkg.key] = release
                    status = "已符合整合清單核對版" if release.from_verified_file else "已是最新"
                    report(pkg.label, current, latest, status if latest == current else "保留較新本機版本")
                    continue
                available += 1
                if not apply:
                    note = "可安裝" if not current else "可同步整合／補齊模組" if latest == current else "可更新"
                    if release.from_verified_file:
                        note += "｜使用已核對的作者版"
                    if current and no_baseline and current != latest:
                        note += f"｜更新時會先補取 {current} 舊版原版比對檔"
                    report(pkg.label, current or "未安裝", latest,
                           note)
                    continue
                if current and no_baseline and current != latest:
                    existing = tuple(name for name in folders if (addons / name).is_dir())
                    recover_baseline(pkg, current, patch, interface, existing, baselines)
                backup, count = install_package(pkg, release, addons, folders, current, interface, backups, baselines, running,
                                                active_catalog.customizations if active_catalog is not None else None,
                                                (lambda key=pkg.key: previous(key)) if active_catalog is not None and current else None)
                if active_catalog is not None:
                    record(pkg.key)
                if atlas_folders and pkg == DUNGEON_JOURNAL:
                    dungeon_release = release
                if retire_meter and pkg == DETAILS:
                    details_release = release
                if (replace_dbm or replace_alerts) and pkg in RAID_PACKAGES:
                    raid_releases[pkg.key] = release
                updated += 1
                retained = []
                cleanup = [(backup, backups, True)] if backup else []
                if current and current != latest:
                    cleanup.append((baselines / f"{pkg.key}-{current}.zip", baselines, False))
                for path, parent, is_directory in cleanup:
                    try:
                        delete_replaced_file(path, parent, is_directory)
                    except Exception:
                        retained.append(str(path))
                if retained:
                    skipped += 1
                    result = f"已安裝／更新｜保留 {count} 個本機異動；舊檔未能完整刪除：{'、'.join(retained)}"
                else:
                    result = ("已是最新｜更新紀錄已同步" if current and backup is None else
                              "已安裝" if not current else
                              f"已更新／補齊｜保留 {count} 個本機異動；舊版已刪除")
                if release.from_verified_file:
                    result += "｜使用已核對的作者版"
                report(pkg.label, current or "未安裝", latest, result)
            except Exception as exc:
                skipped += 1
                report(pkg.label, current or "未安裝", latest, f"保留現況｜{process_error(exc)}")
    hub = addons / "XiaoHeiAddonHub"
    hub_changed = catalog is not None and catalog.identity is not None and state.get("hub") != catalog.identity
    hub_ready = False
    try:
        newer_hub = hub_changed and hub.is_dir() and hub_is_newer(addons, catalog.customizations)
        if newer_hub:
            report("小黑插件總入口", newer_hub[0], newer_hub[1], "保留較新本機版本")
        elif hub.exists() and not hub_changed:
            report("小黑插件總入口", "已安裝", "內附版本", "保留現有總入口")
        else:
            available += 1
            if apply:
                backup = install_hub(addons, interface, running,
                                     catalog.customizations if catalog is not None else None,
                                     previous("hub") if catalog is not None and hub.exists() else None, backups)
                record("hub")
                updated += 1
                if backup:
                    try:
                        delete_replaced_file(backup, backups, True)
                    except Exception:
                        skipped += 1
                        report("小黑插件總入口", "已安裝", "整合版本", f"已更新｜舊檔未能完整刪除：{backup}")
                        return updated, available, skipped
            report("小黑插件總入口", "已安裝" if hub_changed else "未安裝", "整合版本", "已同步" if apply else "可安裝／同步")
        hub_ready = True
    except Exception as exc:
        skipped += 1
        report("小黑插件總入口", "未安裝", "內附版本", f"未安裝｜{process_error(exc)}")
    if replace_dbm:
        available += 1
        result = "驗證新團本插件後移除已辨識的 DBM 原版"
        if apply:
            try:
                if not hub_ready:
                    raise SkipUpdate("總入口尚未同步，已保留 DBM。")
                retire_dbm(addons, baselines, backups, raid_releases, interface, running)
                for key in (*DBM_FOLDERS, "dbm-pending"):
                    state.pop(key, None)
                record()
                updated += 1
                result = "已移除 DBM 及附屬模組，保留角色設定"
            except Exception as exc:
                skipped += 1
                result = f"未完成移除｜{process_error(exc)}"
        report("DBM 與語音包", "已安裝", "改用露露", result)
    if replace_alerts:
        available += 1
        result = "驗證露露、副本導航與總入口後移除舊警報"
        if apply:
            try:
                if not hub_ready:
                    raise SkipUpdate("總入口尚未同步。")
                deps = toc_fields(installed_toc(addons, "XiaoHeiAddonHub")).get("OptionalDeps", "")
                if not {p.anchor for p in RAID_PACKAGES} <= set(re.split(r"[,\s]+", deps)):
                    raise SkipUpdate("總入口尚未包含露露和副本導航。")
                retire_alert_set(addons, baselines, backups, raid_releases, interface, running,
                                 LEGACY_ALERT_FOLDERS, LEGACY_ALERT_ORIGINALS, "BigWigs 與 Kaz")
                for key in (*LEGACY_ALERT_FOLDERS, "alerts-pending"):
                    state.pop(key, None)
                record()
                updated += 1
                result = "已移除舊團本警報，保留角色設定"
            except Exception as exc:
                skipped += 1
                result = f"未完成移除｜{process_error(exc)}"
        report("BigWigs 與 Kaz", "已安裝", "改用露露", result)
    if retire_meter:
        available += 1
        result = "Details! 驗證後移除舊版原檔"
        if apply:
            try:
                if details_release is None:
                    raise SkipUpdate("Details! 尚未通過驗證。")
                retire_skill_meter(addons, baselines, backups, details_release, interface, running)
                state.pop("skillmeter", None)
                record("details")
                updated += 1
                result = "已由 Details! 取代，保留角色設定"
            except Exception as exc:
                skipped += 1
                result = f"未完成移除｜{process_error(exc)}"
        report("Skill Damage Meter", "已安裝", "改用 Details!", result)
    if atlas_folders:
        available += 1
        try:
            if apply:
                if dungeon_release is None:
                    raise SkipUpdate("副本手冊尚未通過驗證。")
                retire_atlasloot(addons, baselines, backups, atlas_folders, dungeon_release, interface, running)
                updated += 1
            result = "已移出遊戲，備份在「查看保留檔案」" if apply else "副本手冊驗證後移除舊模組並保留備份"
        except Exception as exc:
            skipped += 1
            result = f"保留現況｜{process_error(exc)}"
        report(ATLASLOOT_FOREVER.label, "已安裝", "已由副本手冊取代", result)
    return updated, available, skipped


def hub_is_newer(addons: Path, customizations: Path) -> tuple[str, str] | None:
    name = "XiaoHeiAddonHub"
    try:
        current = version_name(toc_fields(installed_toc(addons, name)).get("Version", ""))
    except (OSError, UnicodeDecodeError, SkipUpdate):
        return None
    with zipfile.ZipFile(customizations / "hub.zip") as archive:
        bundled = version_name(toc_fields(archive.read(f"{name}/{name}.toc")).get("Version", ""))
    if version_order(current) > version_order(bundled):
        return current, bundled
    return None


def install_hub(addons: Path, interface: str, running, customizations: Path | None = None,
                previous_customizations: Path | None = None, backups: Path | None = None):
    pkg = Package("hub", "小黑插件總入口", "XiaoHeiAddonHub", "", "")
    archive = (customizations if customizations is not None else CUSTOMIZATIONS) / "hub.zip"
    files = read_zip(archive, pkg.managed_folders)
    existing = (addons / pkg.anchor).exists()
    live = read_live(addons, pkg.managed_folders) if existing else {}
    toc = files.get("xiaoheiaddonhub/xiaoheiaddonhub.toc")
    if not toc:
        raise SkipUpdate("缺少內附的插件總入口")
    version = toc_fields(toc[1]).get("Version", "")
    validate_package(files, pkg, pkg.managed_folders, interface, version)
    with tempfile.TemporaryDirectory(prefix="總入口-", dir=addons.parent) as tmp:
        staged = Path(tmp)
        if existing:
            previous_zip = (previous_customizations if previous_customizations is not None else CUSTOMIZATIONS) / "hub.zip"
            previous = read_zip(previous_zip, pkg.managed_folders)
            # A newly extracted manager has no per-client catalog state. Recognize
            # a known shipped hub before merging, otherwise today's bundled hub
            # would become the comparison base and silently preserve the old hub.
            live_toc = live.get("xiaoheiaddonhub/xiaoheiaddonhub.toc")
            live_version = version_name(toc_fields(live_toc[1]).get("Version", "")) if live_toc else ""
            history = (customizations if customizations is not None else CUSTOMIZATIONS) / "history.zip"
            if live_version and history.is_file():
                name = f"hub-{live_version}"
                files_in_history = read_zip(history, (name,))
                old_hub = files_in_history.get(f"{name}/hub.zip".casefold())
                if old_hub is not None:
                    candidate = staged / "previous-hub.zip"
                    candidate.write_bytes(old_hub[1])
                    known = read_zip(candidate, pkg.managed_folders)
                    def same_hub_file(key, value):
                        if key not in live:
                            return False
                        if live[key][1] == value[1]:
                            return True
                        try:
                            return normalized_text(live[key][1]) == normalized_text(value[1])
                        except UnicodeError:
                            return False
                    if known and all(same_hub_file(k, v) for k, v in known.items()):
                        previous = known
            files, _ = merge_files(previous, live, files, staged)
            validate_package(files, pkg, pkg.managed_folders, interface, version)
        for relative, contents in files.values():
            out = staged / relative
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(contents)
        if read_live(staged, pkg.managed_folders) != files:
            raise SkipUpdate("總入口暫存驗證失敗")
        if (running() or (addons / pkg.anchor).exists() != existing
                or (existing and read_live(addons, pkg.managed_folders) != live)):
            raise SkipUpdate("遊戲已開啟或總入口在更新期間變動")
        backup = None
        if existing:
            backups.mkdir(parents=True, exist_ok=True)
            backup = backups / f"hub-{uuid.uuid4().hex}"
            backup.mkdir()
            (addons / pkg.anchor).rename(backup / pkg.anchor)
        try:
            (staged / pkg.anchor).rename(addons / pkg.anchor)
            if read_live(addons, pkg.managed_folders) != files:
                (addons / pkg.anchor).rename(staged / pkg.anchor)
                raise SkipUpdate("總入口安裝後驗證失敗")
        except Exception:
            if backup:
                (backup / pkg.anchor).rename(addons / pkg.anchor)
            raise
        return backup


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="僅檢查版本")
    parser.add_argument("--game", type=Path, default=None, help="《永恆》遊戲位置")
    args = parser.parse_args()
    if args.check:
        print(run_updates(False, lambda *row: print(" | ".join(row), flush=True), game=args.game or remembered_game()))
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
