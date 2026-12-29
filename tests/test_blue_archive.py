import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

import blue_archive
from blue_archive import StudentBook, summarize


def student(name, weapon="SMG", **changes):
    return {
        "Name": name, "WeaponType": weapon, "TacticRole": "DamageDealer", "SquadType": "Main", "Position": "Front",
        "BulletType": "Pierce", "School": "Trinity", "StarGrade": 3, "IsReleased": [True, True, False],
        "CharacterAge": "15 years old",
        "Skills": {"Ex": {"Desc": "Deals <?1> damage. <b>2&times;</b> while <s:Fury> or <s:CH01Mod>.",
                          "Parameters": [["1%", "9%"]], "Cost": [6, 5]}},
        **changes,
    }


NAMES = ["Mika", "Hina", "Hina (Swimsuit)", "Shiroko", "Shiroko*Terror", "Ui", "Mine", "Aris",
         "Misaki", "Shokuhou Misaki", "Hoshino (Armed)", "Neru", "Toki"]


def raw(count=blue_archive.MIN_STUDENTS):
    people = [student(name) for name in NAMES] + [student("Hoshino (Armed)", "SG")]
    people += [student(f"Filler{chr(97 + n // 26)}{chr(97 + n % 26)}") for n in range(count)]
    return {str(index): person for index, person in enumerate(people)}


class StudentBookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "students.json"
        self.book = StudentBook(self.path)
        self.book._use(summarize(raw()))

    def found(self, *lines):
        return [line.split(":")[0].removeprefix("- ") for line in self.book.facts(list(lines)).splitlines()]

    def test_summary_is_readable_and_skips_personal_profile(self):
        text = self.book.facts(["Mika"])
        self.assertIn("vũ khí SMG, gây sát thương", text)
        self.assertIn("(5 cost)", text)
        self.assertIn("Deals 9% damage. 2× while Fury or chế độ đặc biệt.", text)
        self.assertNotIn("15", text)
        self.assertNotIn("chưa ra bản Global", text)
        unreleased = summarize({**raw(), "x": student("Mới", IsReleased=[True, False, False])})[-1]
        self.assertIn("chưa ra bản Global", unreleased["text"])

    def test_finds_names_variants_and_aliases(self):
        self.assertEqual(self.found("toki với NERU ai mạnh hơn"), ["Toki", "Neru"])
        self.assertEqual(self.found("hina đồ bơi thì sao"), ["Hina (Swimsuit)"])
        self.assertEqual(self.found("shiroko terror"), ["Shiroko*Terror"])
        self.assertEqual(self.found("shokuhou misaki"), ["Shokuhou Misaki"])
        self.assertEqual(self.found("alice"), ["Aris"])
        self.assertEqual(self.found("mikasa"), [])
        self.assertEqual(len(self.found("mika hina toki neru")), blue_archive.MAX_FACTS)

    def test_everyday_words_need_game_talk(self):
        self.assertEqual(self.found("bigdeck ui"), [])
        self.assertEqual(self.found("ui xài súng gì"), ["Ui"])
        self.assertEqual(self.found("mine đi"), [])

    def test_follow_up_uses_recent_lines(self):
        self.assertEqual(self.found("mika ngon", "ừ", "con đó xài súng gì"), ["Mika"])
        self.assertEqual(self.found("mika ngon", "ừ"), [])
        self.assertEqual(self.book.facts([]), "")

    async def refresh(self, body=None, error=None):
        response = MagicMock(raise_for_status=MagicMock(side_effect=error), read=AsyncMock(return_value=body))
        session = MagicMock()
        for item in (session, response):
            item.__aenter__ = AsyncMock(return_value=item)
            item.__aexit__ = AsyncMock(return_value=False)
        session.get.return_value = response
        with patch("blue_archive.aiohttp.ClientSession", return_value=session):
            return await self.book.refresh()

    async def test_refresh_saves_a_copy_that_can_be_loaded(self):
        self.assertTrue(await self.refresh(json.dumps(raw()).encode()))
        again = StudentBook(self.path)
        self.assertLess(again.load(), 60)
        self.assertEqual(len(again), len(self.book))

    async def test_bad_refresh_keeps_the_old_data(self):
        before = len(self.book)
        for body, error in ((b"<html>", None), (b"{}", None), (b'{"1": {}}', None), (b"[]", None),
                            (None, aiohttp.ClientError())):
            with self.assertLogs(blue_archive.logger, "WARNING"):
                self.assertFalse(await self.refresh(body, error))
        self.assertEqual(len(self.book), before)
        self.assertFalse(self.path.exists())

    def test_missing_or_broken_copy(self):
        self.assertEqual(self.book.load(), float("inf"))
        self.path.write_text("hỏng", encoding="utf-8")
        with self.assertLogs(blue_archive.logger, "WARNING"):
            self.assertEqual(self.book.load(), float("inf"))


if __name__ == "__main__":
    unittest.main()
