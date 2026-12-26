"""Durable memory keeps facts one by one and only believes what the user said."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import memory_facts
import user_memory
from features.ai_chat import GrokChat


def said(message_id, content, role="user"):
    return {"id": message_id, "role": role, "content": content}


def proposal(text, message_id, quote, **changes):
    return {
        "text": text, "subject": "user", "certainty": "explicit", "retention": "lasting",
        "evidence": {"message_id": message_id, "quote": quote}, **changes,
    }


def parse(messages, *, add=(), forget=(), facts=()):
    return memory_facts.parse_changes(json.dumps({"add": add, "forget": forget}), list(facts), messages)


class EvidenceTests(unittest.TestCase):
    def test_direct_statement_is_kept(self):
        add, forget = parse(
            [said(5, "Hôm nay vui ghê. Mình nuôi mèo tên Mơ á!")],
            add=[proposal("Người dùng nuôi mèo tên Mơ", 5, "mình nuôi mèo tên Mơ")],
        )
        self.assertEqual((add, forget), ([("Người dùng nuôi mèo tên Mơ", 5)], []))

    def test_other_people_and_guesses_never_become_the_users_facts(self):
        for sentence, quote in (
            ("bạn mình có con mèo tên Blue", "con mèo tên Blue"),
            ("ban minh co con meo ten Blue", "con meo ten Blue"),
            ("mèo của Ducky tên Blue", "tên Blue"),
            ("hình như mình bị dị ứng tôm", "mình bị dị ứng tôm"),
            ("trong truyện mình là vua", "mình là vua"),
            ("my friend has a cat named Blue", "a cat named Blue"),
        ):
            with self.subTest(sentence=sentence):
                self.assertEqual(parse([said(1, sentence)], add=[proposal("Người dùng nuôi mèo", 1, quote)])[0], [])

    def test_being_a_fan_of_someone_is_still_about_the_user(self):
        add, _ = parse([said(1, "Mình là fan của Miku")], add=[proposal("Người dùng là fan của Miku", 1, "fan của Miku")])
        self.assertEqual(len(add), 1)

    def test_agreement_with_peto_may_address_peto(self):
        add, _ = parse(
            [said(1, "chốt tóc của bạn màu trắng nha")],
            add=[proposal("Peto có tóc trắng", 1, "tóc của bạn màu trắng", subject="bond")],
        )
        self.assertEqual(add, [("Peto có tóc trắng", 1)])

    def test_missing_or_fake_evidence_is_dropped(self):
        messages = [said(1, "Mình thích trà sữa"), said(2, "Bạn thích mèo đúng không?", role="assistant")]
        good = proposal("Người dùng thích trà sữa", 1, "Mình thích trà sữa")
        for bad in (
            {**good, "evidence": {"message_id": 99, "quote": "Mình thích trà sữa"}},
            {**good, "evidence": {"message_id": 1, "quote": "Mình thích cà phê"}},
            {**good, "evidence": {"message_id": 2, "quote": "thích mèo"}},
            {**good, "evidence": None},
            {**good, "subject": "other"}, {**good, "certainty": "inferred"}, {**good, "retention": "temporary"},
            {**good, "text": "x" * 201}, {**good, "text": "Số của người dùng là 0912 345 678"},
            "Người dùng thích trà sữa",
        ):
            with self.subTest(bad=bad):
                self.assertEqual(parse(messages, add=[bad])[0], [])
        self.assertEqual(len(parse(messages, add=[good, good])[0]), 1)

    def test_forgetting_needs_a_correction_or_a_request(self):
        facts = [{"id": 7, "content": "Người dùng nuôi mèo tên Mơ"}]

        def forget(message, quote, reason, fact_id=7):
            evidence = {"message_id": 3, "quote": quote}
            return parse([said(3, message)], facts=facts, forget=[{"id": fact_id, "reason": reason, "evidence": evidence}])[1]

        self.assertEqual(forget("mình đổi tên nó thành Bơ rồi", "đổi tên nó thành Bơ", "correction"), [7])
        self.assertEqual(forget("quên chuyện con mèo đi nha", "quên chuyện con mèo", "user_request"), [7])
        self.assertEqual(forget("hôm nay mệt quá", "hôm nay mệt", "user_request"), [])
        self.assertEqual(forget("hôm nay mệt quá", "không có câu này", "correction"), [])
        self.assertEqual(forget("mình đổi tên nó rồi", "đổi tên nó", "correction", fact_id=8), [])

    def test_unreadable_answer_raises_so_the_messages_are_read_again(self):
        for raw in ("", "Không có gì mới.", "{hỏng"):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                memory_facts.parse_changes(raw, [], [said(1, "chào")])

    def test_old_summary_is_split_without_losing_words(self):
        long_line = "Thích mèo. " * 30 + "Ghét mưa!"
        summary = f"**Xưng hô**\n- Gọi là An\n\n* Thích trà sữa\n{long_line}"
        facts = memory_facts.split_summary(summary)
        self.assertEqual(facts, ["**Xưng hô**", "Gọi là An", "Thích trà sữa", "Thích mèo.", "Ghét mưa!"])

    def test_rendered_memory_is_bounded_and_keeps_the_newest(self):
        facts = [{"id": index, "content": f"ý {index} " + "x" * 190} for index in range(100)]
        text = memory_facts.render(facts)
        self.assertLessEqual(len(text), memory_facts.MAX_RENDER_CHARS)
        self.assertIn("ý 99 ", text)
        self.assertNotIn("ý 0 ", text)


class MemoryUpdateTests(unittest.IsolatedAsyncioTestCase):
    USER = 1
    SCOPE = "guild:10"

    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.enterContext(patch.object(user_memory, "DB_PATH", str(Path(directory.name) / "memory.db")))
        await user_memory.init_db()
        self.chat = GrokChat.__new__(GrokChat)
        self.chat._memory_locks = {}
        self.chat._create_response = AsyncMock(side_effect=self.answer)
        self.changes = {}
        self.requests = []

    async def answer(self, *, input_data, **_):
        self.requests.append(json.loads(input_data))
        return SimpleNamespace(output_text=json.dumps(self.changes, ensure_ascii=False))

    async def say(self, text, role="user", user_id=USER):
        await user_memory.add_message(20, user_id, self.SCOPE, role, text, None)

    async def old_summary(self, text):
        async with user_memory.aiosqlite.connect(user_memory.DB_PATH) as db:
            await db.execute(
                "INSERT INTO scoped_user_summary VALUES (?, ?, ?)",
                (self.USER, user_memory.GLOBAL_MEMORY_SCOPE, text),
            )
            await db.commit()

    async def last_id(self):
        _, new = await user_memory.get_unread_memory_messages(self.USER)
        return new[-1]["id"]

    async def test_old_summary_survives_and_new_facts_are_added_beside_it(self):
        await self.old_summary("- Gọi là An\n- Thích trà sữa")
        self.assertEqual(await user_memory.get_summary(self.USER, "dm"), "- Gọi là An\n- Thích trà sữa")
        await self.say("Mình nuôi mèo tên Mơ")
        self.changes = {"add": [proposal("Người dùng nuôi mèo tên Mơ", await self.last_id(), "Mình nuôi mèo tên Mơ")]}

        await self.chat._refresh_memory(self.USER)

        self.assertEqual(
            await user_memory.get_summary(self.USER, "dm"),
            "- Gọi là An\n- Thích trà sữa\n- Người dùng nuôi mèo tên Mơ",
        )
        # Read messages are not sent as new again, only as context.
        await self.say("Chào Peto")
        self.changes = {"add": [], "forget": []}
        await self.chat._refresh_memory(self.USER)
        self.assertEqual([item["text"] for item in self.requests[-1]["new_messages"]], ["Chào Peto"])
        self.assertEqual([item["text"] for item in self.requests[-1]["context_only"]], ["Mình nuôi mèo tên Mơ"])
        self.assertEqual(len(await user_memory.get_memory_facts(self.USER)), 3)

    async def test_failed_update_keeps_memory_and_retries_the_same_messages(self):
        await self.old_summary("- Gọi là An")
        await self.say("Mình thích mèo")
        self.chat._create_response.side_effect = [SimpleNamespace(output_text="không phải JSON"), RuntimeError("upstream")]
        for _ in range(2):
            with self.assertLogs("features.ai_chat", "ERROR"):
                await self.chat._refresh_memory(self.USER)
        self.assertEqual(await user_memory.get_summary(self.USER, "dm"), "- Gọi là An")
        _, new = await user_memory.get_unread_memory_messages(self.USER)
        self.assertEqual([row["content"] for row in new], ["Mình thích mèo"])

    async def test_other_users_messages_are_never_read(self):
        await self.say("Mình thích mèo")
        await self.say("Bí mật của người khác", user_id=2)
        await self.chat._refresh_memory(self.USER)
        self.assertNotIn("Bí mật", json.dumps(self.requests, ensure_ascii=False))

    async def test_reset_during_an_update_does_not_bring_memory_back(self):
        await self.say("Mình thích mèo")
        self.changes = {"add": [proposal("Người dùng thích mèo", await self.last_id(), "Mình thích mèo")]}

        async def reset_then_answer(**_):
            await user_memory.clear_user(self.USER)
            return SimpleNamespace(output_text=json.dumps(self.changes))

        self.chat._create_response.side_effect = reset_then_answer
        await self.chat._refresh_memory(self.USER)
        self.assertEqual(await user_memory.get_memory_facts(self.USER), [])
        self.assertIsNone(await user_memory.get_summary(self.USER, "dm"))

    async def test_reset_removes_facts_and_the_old_summary(self):
        for reset in (lambda: user_memory.clear_user(self.USER), user_memory.clear_all):
            await self.old_summary("- Gọi là An")
            await user_memory.import_summary_facts(self.USER)
            self.assertTrue(await user_memory.get_summary(self.USER, "dm"))
            await reset()
            self.assertIsNone(await user_memory.get_summary(self.USER, "dm"))


if __name__ == "__main__":
    unittest.main()
