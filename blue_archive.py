"""Tra thông tin học sinh Blue Archive theo tên cho Bigdeck, từ dữ liệu cộng đồng SchaleDB.

Chỉ lấy phần chiến đấu (vũ khí, vai trò, skill EX), không lấy hồ sơ cá nhân của nhân vật.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import os
import re
import time
import unicodedata
from pathlib import Path

import aiohttp


logger = logging.getLogger(__name__)

DATA_URL = "https://schaledb.com/data/en/students.min.json"
REFRESH_SECONDS = 24 * 3600
RETRY_SECONDS = 3600
MIN_STUDENTS = 100
MAX_FACTS = 3
MAX_SKILL_CHARS = 260

_WEAPONS = {
    "AR": "súng trường tấn công", "SMG": "SMG", "SG": "shotgun", "MG": "súng máy", "SR": "súng bắn tỉa",
    "HG": "súng lục", "GL": "súng phóng lựu", "RL": "súng phóng rocket", "RG": "railgun", "MT": "cối",
    "FT": "súng phun lửa",
}
_ROLES = {"DamageDealer": "gây sát thương", "Tanker": "đỡ đòn", "Healer": "hồi máu", "Supporter": "hỗ trợ",
          "Vehicle": "lái xe chiến đấu"}
_POSITIONS = {"Front": "tuyến đầu", "Middle": "tuyến giữa", "Back": "tuyến sau"}
_BULLETS = {"Explosion": "nổ (đỏ)", "Pierce": "xuyên (vàng)", "Mystic": "thần bí (xanh)", "Sonic": "rung (tím)"}
_VARIANTS = {
    "Swimsuit": ("đồ bơi", "bikini"), "New Year": ("năm mới",), "Bunny": ("thỏ",), "Maid": ("hầu gái",),
    "Dress": ("váy", "dạ hội"), "Track": ("thể dục",), "Hot Spring": ("suối nước nóng", "onsen"),
    "Christmas": ("giáng sinh", "noel"), "Camp": ("cắm trại",), "Cheer Squad": ("cheer", "cổ vũ"),
}
_ALIASES = {
    "alice": "Aris", "arisu": "Aris", "yuka": "Yuuka", "miku": "Hatsune Miku", "mikoto": "Misaka Mikoto",
    "kuroko": "Shiroko*Terror", "shiroko terror": "Shiroko*Terror",
}
# Trùng tên bạn bè hoặc từ thường gặp ("bigdeck ui"), nên chỉ tra khi câu nói về game.
_AMBIGUOUS = {"mine", "mina", "mari", "miku", "hare", "anna"}
_GAME_TALK = re.compile(
    r"(?<!\w)(?:ba|blue archive|roll|gacha|banner|pity|skill|ex|meta|raid|team|đội hình|súng|vũ khí|game|"
    r"mạnh|yếu|tank|dps|heal|healer|buff|sát thương|học sinh|nhân vật|con nào|con đó|em đó|ẻm|cổ)(?!\w)"
)


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "")).casefold()


def _has(text: str, phrase: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None


def _skill_text(skill: dict) -> str:
    values = skill.get("Parameters") or []

    def value(match):
        index = int(match[1]) - 1
        return str(values[index][-1]) if index < len(values) and values[index] else ""

    text = re.sub(r"<\?(\d+)>", value, str(skill.get("Desc") or ""))
    text = re.sub(r"<[bcds]:(\w+)>", r"\1", text)
    text = re.sub(r"\bCH\d+\w*", "chế độ đặc biệt", text)
    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    text = " ".join(text.split())
    return text if len(text) <= MAX_SKILL_CHARS else text[:MAX_SKILL_CHARS].rsplit(" ", 1)[0] + "…"


def summarize(raw: dict) -> list[dict]:
    """Rút dữ liệu gốc còn ``{"name", "text"}`` cho mỗi học sinh."""
    students = []
    for item in raw.values():
        name = item["Name"]
        parts = [
            f"vũ khí {_WEAPONS.get(item.get('WeaponType'), item.get('WeaponType'))}",
            _ROLES.get(item.get("TacticRole"), str(item.get("TacticRole"))),
            "Striker" if item.get("SquadType") == "Main" else "Special",
            _POSITIONS.get(item.get("Position"), str(item.get("Position"))),
            f"đạn {_BULLETS.get(item.get('BulletType'), item.get('BulletType'))}",
            f"trường {item.get('School')}",
            f"{item.get('StarGrade')} sao",
        ]
        released = item.get("IsReleased") or []
        if len(released) > 1 and not released[1]:
            parts.append("chưa ra bản Global")
        skill = (item.get("Skills") or {}).get("Ex") or {}
        text = f"{name}: {', '.join(parts)}."
        if skill.get("Desc"):
            cost = f" ({skill['Cost'][-1]} cost)" if skill.get("Cost") else ""
            text += f" Skill EX{cost}, số ở cấp tối đa: {_skill_text(skill)}"
        students.append({"name": name, "text": text})
    if len(students) < MIN_STUDENTS:
        raise ValueError("dữ liệu thiếu học sinh")
    return students


class StudentBook:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or os.getenv("BLUE_ARCHIVE_DATA", "").strip() or "blue_archive_students.json")
        self._by_name: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._by_name)

    def _use(self, students: list[dict]) -> None:
        by_name: dict[str, str] = {}
        for student in students:
            name, text = student["name"], student["text"]
            # Vài học sinh có hai dạng cùng tên, ví dụ Hoshino (Armed).
            by_name[name] = f"{by_name[name]}\n- Dạng khác của {text}" if name in by_name else text
        self._by_name = by_name

    def load(self) -> float:
        """Đọc bản đã lưu; trả về tuổi của nó tính bằng giây."""
        try:
            self._use(json.loads(self.path.read_text(encoding="utf-8")))
            return max(0.0, time.time() - self.path.stat().st_mtime)
        except FileNotFoundError:
            return float("inf")
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.warning("Bản lưu dữ liệu Blue Archive bị hỏng: %s", type(error).__name__)
            return float("inf")

    def _save(self, body: bytes) -> list[dict]:
        students = summarize(json.loads(body))
        partial = self.path.with_name(self.path.name + ".part")
        partial.write_text(json.dumps(students, ensure_ascii=False), encoding="utf-8")
        partial.replace(self.path)
        return students

    async def refresh(self) -> bool:
        """Tải bản mới. Lỗi thì vẫn giữ bản đang dùng."""
        try:
            timeout = aiohttp.ClientTimeout(total=60)
            headers = {"User-Agent": "DiscordBot/1.0"}
            async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
                async with session.get(DATA_URL) as response:
                    response.raise_for_status()
                    body = await response.read()
            self._use(await asyncio.to_thread(self._save, body))
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError, KeyError,
                TypeError, AttributeError, IndexError) as error:
            logger.warning("Chưa cập nhật được dữ liệu Blue Archive: %s", type(error).__name__)
            return False
        logger.info("Đã cập nhật %s học sinh Blue Archive", len(self))
        return True

    async def keep_fresh(self) -> None:
        age = await asyncio.to_thread(self.load)
        await asyncio.sleep(max(0.0, REFRESH_SECONDS - age) if len(self) else 0)
        while True:
            await asyncio.sleep(REFRESH_SECONDS if await self.refresh() else RETRY_SECONDS)

    def _find(self, text: str) -> list[str]:
        text = _fold(text)
        about_game = _GAME_TALK.search(text) is not None
        found: dict[int, str] = {}
        names = {_fold(name): name for name in self._by_name if "(" not in name}
        # Tên dài xét trước rồi che đi, để "shiroko terror" không bị tính là Shiroko.
        for phrase, name in sorted({**names, **_ALIASES}.items(), key=lambda pair: -len(pair[0])):
            pattern = rf"(?<!\w){re.escape(phrase)}(?!\w)"
            if name not in self._by_name or not (match := re.search(pattern, text)):
                continue
            if not about_game and (len(phrase) <= 3 or phrase in _AMBIGUOUS):
                continue
            found[match.start()] = self._variant(name, text)
            text = re.sub(pattern, " " * len(phrase), text)
        return list(dict.fromkeys(found[start] for start in sorted(found)))

    def _variant(self, name: str, text: str) -> str:
        for full in self._by_name:
            if full.startswith(f"{name} ("):
                kind = full[len(name) + 2:-1]
                if any(_has(text, word) for word in (_fold(kind), *_VARIANTS.get(kind, ()))):
                    return full
        return name

    def facts(self, lines: list[str]) -> str:
        """``lines`` từ cũ tới mới. Câu cuối không nhắc tên thì nhìn lại vài câu trước."""
        if not lines or not self._by_name:
            return ""
        names = self._find(lines[-1])
        if not names and _GAME_TALK.search(_fold(lines[-1])):
            for line in reversed(lines[-5:-1]):
                if names := self._find(line):
                    break
        return "\n".join(f"- {self._by_name[name]}" for name in names[:MAX_FACTS])
