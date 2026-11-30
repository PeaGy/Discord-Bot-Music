"""Hồi quy: mọi truy vấn Limbus Wiki phải đóng kết nối SQLite của nó.

Trước đây các khối `with self._connect() as db:` chỉ commit/rollback mà không
close(), nên mỗi lần sync, gọi tool search_limbus_wiki hay /limbusasset lại rò
một kết nối tới limbus_knowledge.db (+ file -wal) cho tới khi bot chạm giới hạn
1024 file đang mở.
"""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from features import limbus_wiki
from features.limbus_wiki import LimbusWiki, WikiPage

_REAL_CONNECT = sqlite3.connect

IDENTITY_TEXT = (
    "## Overview\nThe Index Nursefather Yi Sang uses Pierce attacks.\n"
    "Skill 1Skill 2Skill 3Defense\n## Skills\nSkill 1 deals damage."
)
EGO_TEXT = "## Overview\nRisk Level ZAYIN\n## Skills\nSunshower deals damage."

IDENTITY_PAGE = WikiPage(
    pageid=1,
    title="The House of Spiders: The Index Nursefather Yi Sang",
    url="https://limbuscompany.wiki.gg/wiki/Yi_Sang",
    revid=10,
    timestamp="2026-01-01T00:00:00Z",
    text=IDENTITY_TEXT,
)
EGO_PAGE = WikiPage(
    pageid=2,
    title="Sunshower Yi Sang",
    url="https://limbuscompany.wiki.gg/wiki/Sunshower",
    revid=20,
    timestamp="2026-01-01T00:00:00Z",
    text=EGO_TEXT,
)
ASSET = {
    "pageid": 1,
    "title": IDENTITY_PAGE.title,
    "file_title": "File:Yi_Sang_Profile.png",
    "original_url": "https://cdn.example.test/yi-sang.png",
    "thumbnail_url": "https://cdn.example.test/yi-sang-700px.png",
}


class TrackedConnection(sqlite3.Connection):
    def close(self):
        self.closed = True
        super().close()


class LimbusWikiConnectionTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "limbus_knowledge.db"
        db_patch = patch.object(limbus_wiki, "DB_PATH", self.db_path)
        db_patch.start()
        self.addCleanup(db_patch.stop)

        self.opened: list[TrackedConnection] = []

        def tracking_connect(*args, **kwargs):
            kwargs["factory"] = TrackedConnection
            connection = _REAL_CONNECT(*args, **kwargs)
            connection.closed = False
            self.opened.append(connection)
            return connection

        connect_patch = patch.object(limbus_wiki.sqlite3, "connect", tracking_connect)
        connect_patch.start()
        self.addCleanup(connect_patch.stop)

        # Cog không cần bot/HTTP để truy vấn database cục bộ.
        self.wiki = LimbusWiki.__new__(LimbusWiki)
        self.wiki._init_db_sync()
        self.wiki._upsert_page_sync(IDENTITY_PAGE)
        self.wiki._upsert_page_sync(EGO_PAGE)
        self.wiki._upsert_asset_sync(ASSET, IDENTITY_PAGE.revid)
        self.wiki._set_meta_sync("last_sync", "2026-01-01T00:00:00Z")

    def open_connections(self) -> list[TrackedConnection]:
        return [connection for connection in self.opened if not connection.closed]

    def run_every_wiki_query(self) -> None:
        wiki = self.wiki
        wiki._cached_asset_sync(IDENTITY_PAGE.pageid)
        wiki._asset_status_sync()
        wiki._missing_asset_pages_sync()
        wiki._known_revisions_sync()
        wiki._page_by_title_sync(IDENTITY_PAGE.title)
        wiki._find_identity_page_sync("index nursefather yi sang")
        wiki._ego_pages_for_sinner_sync("Yi Sang")
        wiki._identity_pages_for_sinner_sync("Yi Sang")
        wiki._find_ego_page_sync("sunshower yi sang")
        wiki._search_local_sync("Nursefather Yi Sang", 3)
        wiki._upsert_asset_sync(ASSET, IDENTITY_PAGE.revid)
        wiki._upsert_page_sync(EGO_PAGE)
        wiki._set_meta_sync("last_sync", "2026-01-02T00:00:00Z")
        wiki._delete_missing_sync({IDENTITY_PAGE.pageid, EGO_PAGE.pageid})

    def test_repeated_queries_close_every_connection(self):
        before = len(self.opened)
        for _ in range(50):
            self.run_every_wiki_query()

        self.assertGreaterEqual(len(self.opened) - before, 50 * 14)
        self.assertEqual(self.open_connections(), [])

    def test_queries_still_return_data(self):
        self.assertEqual(
            self.wiki._page_by_title_sync(IDENTITY_PAGE.title).pageid,
            IDENTITY_PAGE.pageid,
        )
        self.assertEqual(
            [page.title for page in self.wiki._identity_pages_for_sinner_sync("Yi Sang")],
            [IDENTITY_PAGE.title],
        )
        results, last_sync = self.wiki._search_local_sync("Nursefather", 3)
        self.assertTrue(results)
        self.assertEqual(last_sync, "2026-01-01T00:00:00Z")
        self.assertEqual(
            self.wiki._cached_asset_sync(1)["asset_url"], ASSET["thumbnail_url"]
        )
        self.assertEqual(self.open_connections(), [])

    def test_writes_are_committed_before_the_connection_closes(self):
        # closing() không tự commit: thiếu db.commit() thì dữ liệu sẽ mất.
        self.wiki._set_meta_sync("probe", "ok")
        self.assertEqual(self.wiki._delete_missing_sync({IDENTITY_PAGE.pageid}), 1)

        with _REAL_CONNECT(self.db_path) as check:
            meta = check.execute(
                "SELECT value FROM wiki_meta WHERE key = 'probe'"
            ).fetchone()
            pages = check.execute("SELECT pageid FROM wiki_pages").fetchall()
            assets = check.execute("SELECT COUNT(*) FROM wiki_assets").fetchone()
        check.close()

        self.assertEqual(meta, ("ok",))
        self.assertEqual(pages, [(IDENTITY_PAGE.pageid,)])
        self.assertEqual(assets, (1,))
        self.assertEqual(self.open_connections(), [])

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "cần /proc/self/fd (Linux)")
    def test_repeated_queries_do_not_grow_open_database_fds(self):
        def database_fds() -> int:
            count = 0
            for name in os.listdir("/proc/self/fd"):
                try:
                    target = os.readlink(f"/proc/self/fd/{name}")
                except OSError:
                    continue
                if target.startswith(str(self.db_path)):
                    count += 1
            return count

        before = database_fds()
        for _ in range(100):
            self.run_every_wiki_query()
        self.assertEqual(database_fds(), before)


if __name__ == "__main__":
    unittest.main()
