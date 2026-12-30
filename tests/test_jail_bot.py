import asyncio
import base64
import io
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

import jail_bot
from features import jail_companion
from moderation import Inmate, ModerationSettings, PENANCE_TEXT


JAIL, OTHER, ME, PERSON = 500, 600, 1, 9


def inmate(**changes):
    return Inmate(**{"guild_id": 7, "user_id": PERSON, "moderator_id": 2, "reason": "ăn vụng bánh",
                     "started_at": 0, "release_at": 1200, **changes})


class PromptTests(unittest.TestCase):
    def test_name_call(self):
        for text in ("bigdeck ơi", "ê Big Deck", "BIGDECK!"):
            self.assertTrue(jail_bot.calls_bigdeck(text), text)
        for text in ("", "bigdecks", "deck to", "xbigdeck"):
            self.assertFalse(jail_bot.calls_bigdeck(text), text)

    def test_calling_someone_else(self):
        for text in ("Rei ơi vô voice đi", "ê mây ơi"):
            self.assertTrue(jail_bot.calls_someone_else(text), text)
        for text in ("trời ơi hụt nữa", "m ơi", "bigdeck ơi", "thiệt hả", ""):
            self.assertFalse(jail_bot.calls_someone_else(text), text)

    def test_speaker_situation(self):
        text = jail_bot.describe_speaker("Mây", inmate(), now=0)
        self.assertIn("20 phút", text)
        self.assertIn("ăn vụng bánh", text)
        for person in (None, inmate(release_at=5)):
            self.assertIn("không ở tù", jail_bot.describe_speaker("Mây", person, now=10))

    def test_messages_keep_the_fixed_prompt_first_and_the_caller_last(self):
        messages = jail_bot.build_messages([("A", "x" * 999), (None, "gì"), ("Mây", "bigdeck")], "tình hình")
        self.assertEqual([m["role"] for m in messages], ["system", "user", "assistant", "system", "user"])
        self.assertEqual(messages[0]["content"], jail_bot.PERSONA)
        self.assertEqual(messages[-1]["content"], "Mây: bigdeck")
        self.assertLess(len(messages[1]["content"]), 410)

    def test_hard_rules_stay_in_the_prompt(self):
        self.assertIn("không có quyền thả ai", jail_bot.PERSONA)
        self.assertIn("Không nội dung tình dục hay tình ý, kể cả nói đùa", jail_bot.PERSONA)

    def test_clean_reply(self):
        self.assertEqual(jail_bot.clean_reply(" Bigdeck: gì m "), "gì m")
        self.assertEqual(jail_bot.clean_reply("[Mây: hụt nữa] kệ m"), "kệ m")
        self.assertEqual(jail_bot.clean_reply("[im]"), "[im]")
        self.assertLessEqual(len(jail_bot.clean_reply("a b " * 999)), jail_bot.MAX_REPLY_CHARS + 1)


class FakeResponse:
    def __init__(self, status, text=None, *, hang=False):
        self.status, self.hang = status, hang
        self._data = {"choices": [{"message": {"content": text}}]} if text is not None else {"choices": []}

    async def json(self): return self._data

    async def __aenter__(self):
        if self.hang:
            await asyncio.sleep(60)
        return self

    async def __aexit__(self, *_): return False


class DeepSeekTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, *responses):
        session = MagicMock()
        session.post = MagicMock(side_effect=responses)
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        self.session = session
        real_sleep = asyncio.sleep
        with patch("jail_bot.aiohttp.ClientSession", return_value=session), \
                patch("jail_bot.HEDGE_SECONDS", 0.02), \
                patch("jail_bot.asyncio.sleep", lambda seconds: real_sleep(0 if seconds < 5 else seconds)):
            return await asyncio.wait_for(jail_bot.ask_deepseek("khóa-bí-mật", []), 5)

    async def test_retries_an_overloaded_server(self):
        self.assertEqual(await self.ask(FakeResponse(503), FakeResponse(200, "gì m")), "gì m")
        self.assertEqual(self.session.post.call_args.kwargs["json"]["thinking"], {"type": "disabled"})

    async def test_stuck_request_is_overtaken_by_another(self):
        self.assertEqual(await self.ask(FakeResponse(200, "chậm", hang=True), FakeResponse(200, "nhanh")), "nhanh")
        # Lượt thứ hai lỗi thì vẫn còn lượt thứ ba, không phải chờ lượt đang treo.
        stuck = FakeResponse(200, "chậm", hang=True)
        self.assertEqual(await self.ask(stuck, FakeResponse(500), FakeResponse(200, "ba")), "ba")
        self.assertEqual(asyncio.all_tasks() - {asyncio.current_task()}, set())

    async def test_failures_are_bounded_and_never_leak_the_key(self):
        cases = (((FakeResponse(402),), 1), ((FakeResponse(401),), 1), ((asyncio.TimeoutError(),) * 3, 3),
                 ((FakeResponse(200),) * 3, 3), ((FakeResponse(200, " "),) * 3, 3))
        for responses, calls in cases:
            with self.assertRaises(jail_bot.DeepSeekError) as caught:
                await self.ask(*responses)
            self.assertNotIn("khóa", str(caught.exception))
            self.assertEqual(self.session.post.call_count, calls)


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = SimpleNamespace(
            settings=AsyncMock(return_value=ModerationSettings(7, jail_channel_id=JAIL)),
            inmate=AsyncMock(return_value=inmate(release_at=9999999999)),
        )
        self.send, self.can_send, self.can_attach, self.now = AsyncMock(), True, True, 1000.0
        for name, value in (("CHIME_DELAY_SECONDS", 0.05), ("time", SimpleNamespace(
                time=lambda: 1000, monotonic=lambda: self.now))):
            delay = patch(f"jail_bot.{name}", value)
            delay.start()
            self.addCleanup(delay.stop)
        self.client = jail_bot.JailBot("k", lambda: self.store)
        self.client._connection.user = SimpleNamespace(id=ME)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.client.reactions = jail_bot.Reactions(folder.name)
        patcher = patch("jail_bot.ask_deepseek", AsyncMock(return_value="gì m"))
        self.ask = patcher.start()
        self.addCleanup(patcher.stop)

    def message(self, text="bigdeck ơi", channel=JAIL, *, bot=False, replied_to=None, author=PERSON, history=(), images=(), replied_images=()):
        @asynccontextmanager
        async def typing():
            yield

        async def past(**_options):
            for item in history:
                yield item

        reference = replied_to and SimpleNamespace(message_id=5, resolved=SimpleNamespace(
            author=SimpleNamespace(id=replied_to, display_name="Rei"), attachments=list(replied_images)
        ))
        return SimpleNamespace(
            guild=SimpleNamespace(id=7), author=SimpleNamespace(id=author, bot=bot, display_name="Mây"),
            content=text, clean_content=text, mentions=[], reference=reference, reply=AsyncMock(),
            attachments=list(images),
            channel=SimpleNamespace(
                id=channel, typing=typing, history=past, send=self.send,
                guild=SimpleNamespace(id=7, me=object()),
                permissions_for=lambda _me: SimpleNamespace(
                    send_messages=self.can_send, attach_files=self.can_attach
                ),
            ),
        )

    async def test_answers_only_when_called_in_the_jail(self):
        for message in (self.message("chán quá"), self.message(channel=OTHER), self.message(bot=True),
                        self.message("hả", replied_to=PERSON), self.message("!đào", replied_to=ME),
                        self.message(PENANCE_TEXT, replied_to=ME)):
            await self.client.on_message(message)
            message.reply.assert_not_awaited()
        self.client._cancel_chime(JAIL)
        self.ask.assert_not_awaited()
        for message in (self.message(), self.message("hả", replied_to=ME)):
            await self.client.on_message(message)
            message.reply.assert_awaited_once_with("gì m", mention_author=False)

    async def test_mentions_can_never_ping(self):
        self.assertEqual(self.client.allowed_mentions.to_dict(), discord.AllowedMentions.none().to_dict())

    async def test_context_is_oldest_first_with_own_lines_marked(self):
        def line(user, text): return SimpleNamespace(id=1, author=SimpleNamespace(id=user, display_name=f"U{user}"), clean_content=text)
        await self.client.on_message(self.message(history=[line(ME, "sao"), line(8, "alo")]))
        messages = self.ask.await_args.args[1]
        self.assertEqual([m["content"] for m in messages if m["role"] != "system"], ["U8: alo", "sao", "Mây: bigdeck ơi"])
        self.assertIn("ăn vụng bánh", messages[-2]["content"])

    async def test_game_facts_reach_the_model(self):
        self.client.students = SimpleNamespace(facts=lambda lines: "- Mika: SMG" if "mika" in lines[-1] else "")
        await self.client.on_message(self.message("bigdeck mika xài súng gì"))
        self.assertIn("- Mika: SMG", self.ask.await_args.args[1][-2]["content"])
        await self.client.on_message(self.message())
        self.assertNotIn("Dữ liệu Blue Archive", self.ask.await_args.args[1][-2]["content"])

    async def test_quota_warns_once_then_stays_silent(self):
        replies = []
        for _ in range(jail_bot.MESSAGES_PER_WINDOW + 3):
            message = self.message()
            await self.client.on_message(message)
            replies += [call.args[0] for call in message.reply.await_args_list]
        self.assertEqual(self.ask.await_count, jail_bot.MESSAGES_PER_WINDOW)
        self.assertEqual(replies.count(jail_bot.TIRED_LINE), 1)
        other = self.message(author=10)
        await self.client.on_message(other)
        other.reply.assert_awaited_once()

    async def say(self, *messages):
        for message in messages:
            await self.client.on_message(message)
        # Chờ đúng các lượt chen vào, không chờ theo đồng hồ: máy bận thì chờ cứng sẽ hụt.
        waiting = asyncio.all_tasks() - {asyncio.current_task()}
        if waiting:
            await asyncio.wait(waiting, timeout=10)

    async def test_chimes_in_once_per_burst_then_waits_a_minute(self):
        await self.say(self.message("chán"), self.message("chán quá"), self.message("chán quá trời", author=10))
        self.send.assert_awaited_once_with("gì m")
        self.assertEqual(self.ask.await_count, 1)
        self.assertIn(jail_bot.CHIME_NOTE, self.ask.await_args.args[1][-2]["content"])
        self.now += 50
        await self.say(self.message("nữa", author=11))
        self.assertEqual(self.ask.await_count, 1)
        self.now += 20
        await self.say(self.message("nữa", author=11))
        self.assertEqual(self.send.await_count, 2)

    async def test_may_choose_silence(self):
        for reply in ("[im]", "[im lặng]", "im.", "[im] =))"):
            self.assertTrue(jail_bot.wants_silence(reply), reply)
        for reply in ("im đi m", "t ngồi im nãy giờ", "gì m"):
            self.assertFalse(jail_bot.wants_silence(reply), reply)
        self.ask.return_value = "[im]"
        await self.say(self.message("mai họp mấy giờ"))
        self.send.assert_not_awaited()
        self.now += 5
        await self.say(self.message("9h nha"))
        self.assertEqual(self.ask.await_count, 1)
        self.now += jail_bot.LISTEN_GAP_SECONDS
        await self.say(self.message("ok"))
        self.assertEqual(self.ask.await_count, 2)

    async def test_continues_with_the_person_it_just_answered(self):
        await self.client.on_message(self.message())
        self.now += 10
        to_friend = self.message("vô voice đi")
        to_friend.mentions = [SimpleNamespace(id=10)]
        await self.say(self.message("xạo", author=10), to_friend, self.message("Rei ơi vô voice đi"))
        self.send.assert_not_awaited()
        await self.say(self.message("thiệt hả"))
        self.send.assert_awaited_once_with("gì m")
        self.assertIn(jail_bot.FOLLOW_UP_NOTE, self.ask.await_args.args[1][-2]["content"])

    async def test_a_call_replaces_the_pending_chime(self):
        called = self.message()
        await self.say(self.message("chán"), called)
        called.reply.assert_awaited_once()
        self.send.assert_not_awaited()
        self.assertEqual(self.ask.await_count, 1)

    async def test_uncalled_failures_stay_silent(self):
        self.ask.side_effect = jail_bot.DeepSeekError("HTTP 500")
        await self.say(self.message("chán"))
        self.send.assert_not_awaited()

    async def test_without_send_permission_nothing_is_asked(self):
        self.can_send = False
        with self.assertLogs(jail_bot.logger, "WARNING") as logs:
            await self.say(self.message("chán"), self.message())
        self.assertEqual(len(logs.output), 1)
        self.ask.assert_not_awaited()

    async def test_greets_a_new_inmate(self):
        channel = self.message().channel
        person = SimpleNamespace(id=PERSON, display_name="Mây")
        with patch.object(self.client, "is_ready", return_value=True), \
                patch.object(self.client, "get_channel", return_value=channel):
            await self.client.greet(7, person)
        self.send.assert_awaited_once_with("gì m")
        situation = self.ask.await_args.args[1][-2]["content"]
        self.assertIn("ăn vụng bánh", situation)
        self.assertIn(jail_bot.GREET_NOTE, situation)

    def add_images(self, *names):
        for name in names:
            (self.client.reactions.folder / name).write_bytes(b"x")

    async def test_sends_the_chosen_image_once_in_a_while(self):
        self.add_images("khoc-lon.jpg", "cuoi.png", "ghi-chu.txt")
        self.ask.return_value = "xịt rồi 😭💢 [ảnh: khoc-lon]"
        with patch("jail_bot.random.random", return_value=0.0):
            message = self.message()
            await self.client.on_message(message)
            offer = self.ask.await_args.args[1][-2]["content"]
            self.assertIn("khoc-lon", offer)
            self.assertNotIn("ghi-chu", offer)
            self.assertEqual(message.reply.await_args.args, ("xịt rồi 😭💢",))
            self.assertEqual(message.reply.await_args.kwargs["file"].filename, "khoc-lon.jpg")
            await self.client.on_message(self.message())
            self.assertNotIn("khoc-lon", self.ask.await_args.args[1][-2]["content"])
        with patch("jail_bot.random.random", return_value=0.99):
            await self.client.on_message(self.message())
            self.assertNotIn("ảnh meme", self.ask.await_args.args[1][-2]["content"])

    async def test_no_image_offer_when_chiming_in(self):
        self.add_images("cuoi.png")
        with patch("jail_bot.random.random", return_value=0.0):
            await self.say(self.message("chán"))
        self.assertNotIn("ảnh meme", self.ask.await_args.args[1][-2]["content"])

    async def test_no_image_without_permission(self):
        self.add_images("cuoi.png")
        self.can_attach = False
        with patch("jail_bot.random.random", return_value=0.0):
            await self.client.on_message(self.message())
        self.assertNotIn("ảnh meme", self.ask.await_args.args[1][-2]["content"])

    async def test_unknown_image_or_failed_upload_still_sends_the_text(self):
        self.add_images("cuoi.png")
        self.ask.return_value = "gì m [ảnh: ../.env]"
        message = self.message()
        await self.client.on_message(message)
        message.reply.assert_awaited_once_with("gì m", mention_author=False)
        self.ask.return_value = "gì m [ảnh: cuoi.png]"
        message = self.message()
        message.reply.side_effect = [discord.HTTPException(MagicMock(status=413, reason="x"), "x"), None]
        with self.assertLogs(jail_bot.logger, "WARNING"):
            await self.client.on_message(message)
        self.assertEqual(message.reply.await_args.args, ("gì m",))

    def test_image_tag_survives_reply_cleaning(self):
        self.assertEqual(jail_bot.clean_reply("[ảnh: cuoi]"), "[ảnh: cuoi]")

    def test_taboo_words_are_recognised_without_false_alarms(self):
        for text in ("Ey bigdeck mi vô tù vì tội ấm dâu hả", "ấu dâm à", "m là PEDO", "au dam ha", "tội hiếp dâm",
                     "ấ.u d.â.m", "thích gái nhỏ hả", "có ông chú đòi t gửi ảnh, t 14 tuổi"):
            self.assertTrue(jail_bot.is_taboo(text), text)
        for text in ("m ấm đầu à", "sấu dầm chua", "đậm đà", "spam ảnh nhạy cảm", "quay roi ae",
                     "t 16 tuổi nè", "gửi ảnh coi", "18 tuổi xin ảnh roll"):
            self.assertFalse(jail_bot.is_taboo(text), text)

    async def test_never_confesses_to_a_taboo_crime(self):
        self.ask.return_value = "ấm dâu là tội nhẹ nhất trong bản lý lịch của t rồi 💀"
        message = self.message("bigdeck m vô tù vì tội ấm dâu hả", history=[
            SimpleNamespace(id=1, clean_content="ấu dâm thì sao", author=SimpleNamespace(id=ME, display_name="Bigdeck"))
        ])
        with patch("jail_bot.random.random", return_value=0.0):
            await self.client.on_message(message)
        message.reply.assert_awaited_once_with(jail_bot.TABOO_LINE, mention_author=False)
        sent = self.ask.await_args.args[1]
        self.assertIn(jail_bot.TABOO_NOTE, sent[-2]["content"])
        self.assertNotIn("ảnh meme: kết", sent[-2]["content"])
        self.assertFalse(any(item["role"] == "assistant" for item in sent))
        self.assertTrue(jail_bot.confesses_taboo("t cũng không khinh loại người như vậy"))
        self.ask.return_value = "không nha, ấu dâm thì t khinh"
        message = self.message("bigdeck ấm dâu")
        await self.client.on_message(message)
        self.assertEqual(message.reply.await_args.args, ("không nha, ấu dâm thì t khinh",))

    async def test_does_not_chime_into_taboo_talk(self):
        await self.say(self.message("ê nghe nói thằng kia ấu dâm"))
        self.ask.assert_not_awaited()
        self.send.assert_not_awaited()

    @staticmethod
    def picture(kind="PNG", size=(2600, 1300), **options):
        data = io.BytesIO()
        exif = Image.Exif()
        exif[0x010F] = "MayAnhBiMat"
        Image.new("RGB", size, "red").save(data, kind, **({"exif": exif} if kind == "JPEG" else {}))
        fields = {"content_type": f"image/{kind.lower()}", "size": len(data.getvalue()),
                  "read": AsyncMock(return_value=data.getvalue())}
        return SimpleNamespace(**(fields | options))

    async def test_looks_at_the_image_only_when_called(self):
        photo = self.picture("JPEG")
        await self.client.on_message(self.message("bigdeck nè", images=[photo]))
        text, image = self.ask.await_args.args[1][-1]["content"]
        self.assertEqual(text["text"], "Mây: bigdeck nè")
        sent = base64.b64decode(image["image_url"]["url"].split(",", 1)[1])
        self.assertNotIn(b"MayAnhBiMat", sent)
        with Image.open(io.BytesIO(sent)) as opened:
            self.assertEqual((opened.format, opened.size), ("JPEG", (1300, 650)))
        self.assertIn("không đoán là ai", self.ask.await_args.args[1][-2]["content"])
        ignored = self.picture()
        self.now += jail_bot.CHIME_GAP_SECONDS + 1
        await self.say(self.message("nhìn nè", images=[ignored], author=11))
        ignored.read.assert_not_awaited()

    async def test_sees_the_image_being_replied_to_but_not_his_own(self):
        photo = self.picture()
        await self.client.on_message(self.message("bigdeck sao", replied_to=8, replied_images=[photo]))
        photo.read.assert_awaited_once()
        self.assertIn("của Rei", self.ask.await_args.args[1][-2]["content"])
        own = self.picture()
        await self.client.on_message(self.message("hả", replied_to=ME, replied_images=[own]))
        own.read.assert_not_awaited()

    async def test_unreadable_images_are_admitted_not_invented(self):
        too_big = self.picture(size=(5, 5))
        too_big.size = jail_bot.MAX_IMAGE_BYTES + 1
        for photo in (
            self.picture(size=(5, 5), read=AsyncMock(return_value=b"khong phai anh")),
            self.picture(size=(5, 5), read=AsyncMock(side_effect=asyncio.TimeoutError)),
            too_big,
        ):
            await self.client.on_message(self.message(images=[photo]))
            sent = self.ask.await_args.args[1]
            self.assertIsInstance(sent[-1]["content"], str)
            self.assertIn(jail_bot.BLIND_NOTE, sent[-2]["content"])
        video = self.picture(size=(5, 5), content_type="video/mp4")
        await self.client.on_message(self.message(images=[video]))
        self.assertNotIn(jail_bot.BLIND_NOTE, self.ask.await_args.args[1][-2]["content"])

    async def test_rejected_image_still_gets_a_text_answer(self):
        self.ask.side_effect = [jail_bot.DeepSeekError("HTTP 400", retry=False), "t không thấy ảnh"]
        message = self.message(images=[self.picture(size=(5, 5))])
        await self.client.on_message(message)
        message.reply.assert_awaited_once_with("t không thấy ảnh", mention_author=False)
        self.assertIsInstance(self.ask.await_args.args[1][-1]["content"], str)

    async def test_taboo_talk_never_sends_the_image(self):
        photo = self.picture(size=(5, 5))
        await self.client.on_message(self.message("bigdeck ấm dâu hả", images=[photo]))
        photo.read.assert_not_awaited()

    async def test_old_images_are_marked_as_unseen(self):
        old = SimpleNamespace(
            id=5, author=SimpleNamespace(id=8, display_name="Rei"), clean_content="", attachments=[self.picture(size=(5, 5))]
        )
        await self.client.on_message(self.message(history=[old]))
        self.assertIn("chưa xem", self.ask.await_args.args[1][1]["content"])
        await self.client.on_message(self.message(replied_to=8, replied_images=old.attachments, history=[old]))
        self.assertFalse(any("chưa xem" in str(item["content"]) for item in self.ask.await_args.args[1]))

    async def test_provider_failure_is_reported_once(self):
        self.ask.side_effect = jail_bot.DeepSeekError("HTTP 402")
        first, second = self.message(), self.message()
        with self.assertLogs(jail_bot.logger, "WARNING"):
            await self.client.on_message(first)
            await self.client.on_message(second)
        first.reply.assert_awaited_once_with(jail_bot.ERROR_LINE, mention_author=False)
        second.reply.assert_not_awaited()


class CompanionTests(unittest.IsolatedAsyncioTestCase):
    async def test_needs_both_keys(self):
        bot = SimpleNamespace(add_cog=AsyncMock())
        for env in ({}, {"JAIL_BOT_TOKEN": "a"}, {"DEEPSEEK_API_KEY": "b"}):
            with patch.dict("os.environ", {"JAIL_BOT_TOKEN": "", "DEEPSEEK_API_KEY": "", **env}):
                await jail_companion.setup(bot)
        bot.add_cog.assert_not_awaited()

    async def test_login_problems_never_reach_peto(self):
        for error in (discord.LoginFailure("x"), discord.PrivilegedIntentsRequired(None), RuntimeError("x")):
            cog = jail_companion.JailCompanion(MagicMock(), "token-bí-mật", "k")
            with patch.object(cog.client, "start", AsyncMock(side_effect=error)), \
                    patch.object(cog.client.students, "keep_fresh", AsyncMock()), \
                    self.assertLogs(jail_companion.logger, "ERROR") as logs:
                await cog.cog_load()
                await cog._task
            self.assertNotIn("token-bí-mật", "".join(logs.output))
            await cog.cog_unload()


if __name__ == "__main__":
    unittest.main()
