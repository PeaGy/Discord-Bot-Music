"""Luật Buckshot Roulette và nước đi của nhà cái. Không biết gì về Discord hay án tù."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, field


PLAYER, DEALER = 0, 1
MAX_LIVES = 5
MAX_ITEMS = 8
MIN_SHELLS, MAX_SHELLS = 2, 8
MEDICINE_CHANCE = 0.5
LOG_LINES = 25
LIVE, BLANK = "🔴", "⚪"


@dataclass(frozen=True, slots=True)
class Item:
    emoji: str
    name: str
    effect: str


ITEMS = {
    "glass": Item("🔍", "Kính lúp", "Xem viên đang lên nòng"),
    "phone": Item("📱", "Điện thoại", "Báo loại của một viên phía sau"),
    "beer": Item("🍺", "Bia", "Bỏ viên đang lên nòng"),
    "inverter": Item("🔄", "Bộ đảo", "Viên trên nòng: thật thành giả, giả thành thật"),
    "saw": Item("🪚", "Cưa", "Phát kế tiếp trừ 2 máu"),
    "cuffs": Item("⛓️", "Còng", "Đối thủ mất 1 lượt"),
    "smoke": Item("🚬", "Thuốc lá", "Hồi 1 máu"),
    "medicine": Item("💊", "Thuốc quá hạn", "50% hồi 2 máu, 50% mất 1 máu"),
    "adrenaline": Item("💉", "Adrenaline", "Lấy 1 món của đối thủ, dùng ngay"),
}
HEALING = {"smoke", "medicine"}

RULES = "\n".join((
    f"- Mỗi bên {MAX_LIVES} máu. Ai về 0 trước thì thua.",
    f"- Súng nạp {MIN_SHELLS}–{MAX_SHELLS} viên, báo số {LIVE} thật và {BLANK} giả, không ai biết thứ tự.",
    "- Số đạn chỉ đọc một lần lúc nạp. Đã ra viên gì, đã soi được gì thì tự nhớ.",
    "- Bắn đối thủ: trúng đạn thật thì họ mất 1 máu. Thật hay giả đều hết lượt.",
    "- Tự bắn mình: đạn giả thì được đi tiếp, đạn thật thì mất máu và hết lượt.",
    "- Hết đạn thì nạp lại, người chơi đi trước. Máu giữ nguyên.",
    f"- Lần nạp 1 không có đồ, lần 2 phát 2 món, từ lần 3 phát 4 món. Giữ tối đa {MAX_ITEMS} món.",
    "- Còn 1 máu là khóa hồi máu.",
    "- Không còng liên tiếp: đối thủ phải được đi một lượt rồi mới còng lại được.",
))
ITEM_RULES = "\n".join(f"{item.emoji} **{item.name}**: {item.effect}" for item in ITEMS.values())

_NUMBERS = ("Không", "Một", "Hai", "Ba", "Bốn", "Năm", "Sáu", "Bảy", "Tám")


@dataclass(slots=True)
class Side:
    lives: int = MAX_LIVES
    items: Counter = field(default_factory=Counter)
    # Vị trí viên đạn -> loại lúc nạp, chỉ gồm những viên bên này đã soi hoặc được báo.
    known: dict[int, bool] = field(default_factory=dict)
    # 0: không bị còng, 2: sắp mất lượt, 1: vừa mất lượt và chưa được đi lại.
    cuff: int = 0


class Game:
    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.SystemRandom()
        self.sides = (Side(), Side())
        self.turn = PLAYER
        self.winner: int | None = None
        # Chỉ giữ chuyện từ nước gần nhất của người chơi: nhớ đạn là một phần của trò này.
        self.log: list[str] = []
        self.load = 0
        self.shells: list[bool] = []
        self.position = 0
        self.inverted = False
        self.sawed = False
        self._reload()

    # --- Đọc trạng thái ----------------------------------------------------

    @property
    def shells_left(self) -> int:
        return len(self.shells) - self.position

    def live_chance(self, who: int) -> float:
        """Xác suất viên trên nòng là đạn thật, chỉ dựa trên những gì bên đó được biết.

        Số đạn mỗi loại còn lại là thông tin chung: ai cũng thấy lúc nạp và mỗi viên đã ra.
        """
        known = {index: live for index, live in self.sides[who].known.items() if index >= self.position}
        if self.position in known:
            chance = float(known[self.position])
        else:
            live = sum(self.shells[self.position:]) - sum(known.values())
            chance = live / (self.shells_left - len(known))
        return 1 - chance if self.inverted else chance

    def blocked(self, who: int, key: str, *, stolen: bool = False) -> str | None:
        """Lý do chưa dùng được món này, hoặc None. ``stolen``: món nằm bên đối thủ."""
        me, foe = self.sides[who], self.sides[1 - who]
        if not (foe if stolen else me).items[key]:
            return "Không có món này."
        if key in HEALING:
            if me.lives == 1:
                return "Còn một máu, không hồi được nữa."
            if me.lives == MAX_LIVES:
                return "Máu đang đầy."
        if key == "phone" and self.shells_left < 2:
            return "Chỉ còn một viên, không có gì để báo."
        if key == "saw" and self.sawed:
            return "Súng đã cưa rồi."
        if key == "cuffs" and foe.cuff:
            return "Đối thủ phải được đi một lượt rồi mới còng lại được."
        if key == "adrenaline":
            if stolen:
                return "Không lấy được adrenaline."
            if not self.stealable(who):
                return "Đối thủ không có món nào dùng được."
        return None

    def usable(self, who: int) -> list[str]:
        return [key for key in ITEMS if self.blocked(who, key) is None]

    def stealable(self, who: int) -> list[str]:
        return [
            key for key in ITEMS if key != "adrenaline" and self.blocked(who, key, stolen=True) is None
        ]

    # --- Nước đi -----------------------------------------------------------

    def shoot(self, who: int, target: int) -> None:
        self._check_turn(who)
        self._new_page(who)
        live = self._eject()
        damage = 2 if self.sawed else 1
        self.sawed = False
        aim = {
            (PLAYER, DEALER): "Ngươi bắn ta.", (PLAYER, PLAYER): "Ngươi tự bắn mình.",
            (DEALER, PLAYER): "Ta bắn ngươi.", (DEALER, DEALER): "Ta tự bắn mình.",
        }[who, target]
        victim = self.sides[target]
        if live:
            victim.lives = max(0, victim.lives - damage)
            name = "Ngươi" if target == PLAYER else "Ta"
            self._say(f"💥 {aim} Đạn thật. {name} mất {_NUMBERS[damage].lower()} máu.")
            if not victim.lives:
                self.winner = 1 - target
                return
        else:
            self._say(f"💨 {aim} Đạn giả.")
        if not self.shells_left:
            self._reload()
        elif live or target != who:
            self._pass_turn()

    def use(self, who: int, key: str) -> None:
        self._check_turn(who)
        if key == "adrenaline":
            raise ValueError("adrenaline cần chọn món, dùng steal()")
        self._check_item(who, key)
        self._new_page(who)
        self._take(self.sides[who], key)
        self._apply(who, key, "Ngươi" if who == PLAYER else "Ta")

    def steal(self, who: int, key: str) -> None:
        self._check_turn(who)
        self._check_item(who, "adrenaline")
        self._check_item(who, key, stolen=True)
        self._new_page(who)
        self._take(self.sides[who], "adrenaline")
        self._take(self.sides[1 - who], key)
        self._apply(who, key, "Ngươi tiêm adrenaline, lấy đồ của ta và" if who == PLAYER
                    else "Ta tiêm adrenaline, lấy đồ của ngươi và")

    def _apply(self, who: int, key: str, name: str) -> None:
        me, foe = self.sides[who], self.sides[1 - who]
        emoji = ITEMS[key].emoji
        if key == "glass":
            me.known[self.position] = self.shells[self.position]
            seen = f": **{_shell(self.shells[self.position] ^ self.inverted)}**" if who == PLAYER else ""
            self._say(f"{emoji} {name} soi nòng{seen}.")
        elif key == "phone":
            index = self.rng.randrange(self.position + 1, len(self.shells))
            me.known[index] = self.shells[index]
            heard = (
                f": viên thứ {index - self.position + 1} tính từ nòng là **{_shell(self.shells[index])}**"
                if who == PLAYER else ""
            )
            self._say(f"{emoji} {name} nghe điện thoại{heard}.")
        elif key == "beer":
            live = self._eject()
            self._say(f"{emoji} {name} uống bia, bỏ một viên: {_shell(live)}.")
            if not self.shells_left:
                self._reload()
        elif key == "inverter":
            self.inverted = not self.inverted
            self._say(f"{emoji} {name} đảo viên trên nòng.")
        elif key == "saw":
            self.sawed = True
            self._say(f"{emoji} {name} cưa nòng. Phát tới trừ hai máu.")
        elif key == "cuffs":
            foe.cuff = 2
            self._say(f"{emoji} {name} còng tay {'ta' if who == PLAYER else 'ngươi'}.")
        elif key == "smoke":
            me.lives = min(MAX_LIVES, me.lives + 1)
            self._say(f"{emoji} {name} hút thuốc, hồi một máu.")
        elif key == "medicine":
            if self.rng.random() < MEDICINE_CHANCE:
                gained = min(MAX_LIVES, me.lives + 2) - me.lives
                me.lives += gained
                self._say(f"{emoji} {name} uống thuốc quá hạn, hồi {_NUMBERS[gained].lower()} máu.")
            else:
                me.lives -= 1  # Còn 1 máu thì đã bị khóa nên không chết vì thuốc.
                self._say(f"{emoji} {name} uống thuốc quá hạn, mất một máu.")

    # --- Nhà cái -----------------------------------------------------------

    def dealer_move(self) -> None:
        """Nhà cái đi đúng một nước."""
        self.play(DEALER)

    def play(self, who: int) -> None:
        """Một nước đi hợp lý cho ``who``, chỉ dùng những gì bên đó được biết."""
        me, foe = self.sides[who], self.sides[1 - who]
        chance = self.live_chance(who)
        sure = chance in (0.0, 1.0)

        def reach(key: str) -> bool:
            """Dùng món này nếu có, của mình trước rồi mới lấy của đối thủ."""
            if self.blocked(who, key) is None:
                self.use(who, key)
            elif self.blocked(who, "adrenaline") is None and key in self.stealable(who):
                self.steal(who, key)
            else:
                return False
            return True

        if me.lives < MAX_LIVES and reach("smoke"):
            return
        if me.lives <= 3 and reach("medicine"):
            return
        if not sure and (reach("glass") or (self.shells_left > 2 and reach("phone"))):
            return
        if 0.4 <= chance <= 0.6 and self.shells_left > 1 and reach("beer"):
            return
        if chance <= 0.34 and reach("inverter"):
            return
        if chance > 0.5:
            if self.shells_left > 1 and reach("cuffs"):
                return
            if chance >= 0.65 and foe.lives > 1 and reach("saw"):
                return
        # Như nhà cái ở chế độ Double or Nothing: loại nào còn nhiều hơn thì tin loại đó.
        at_foe = self.rng.random() < 0.5 if chance == 0.5 else chance > 0.5
        self.shoot(who, 1 - who if at_foe else who)

    # --- Nội bộ ------------------------------------------------------------

    def _new_page(self, who: int) -> None:
        if who == PLAYER:
            self.log = []

    def _say(self, text: str) -> None:
        self.log = [*self.log, text][-LOG_LINES:]

    def _check_turn(self, who: int) -> None:
        if self.winner is not None or self.turn != who:
            raise ValueError("chưa tới lượt")

    def _check_item(self, who: int, key: str, *, stolen: bool = False) -> None:
        reason = self.blocked(who, key, stolen=stolen)
        if reason:
            raise ValueError(reason)

    @staticmethod
    def _take(side: Side, key: str) -> None:
        side.items[key] -= 1
        if not side.items[key]:
            del side.items[key]

    def _eject(self) -> bool:
        live = self.shells[self.position] ^ self.inverted
        self.position += 1
        self.inverted = False
        return live

    def _pass_turn(self) -> None:
        other = self.sides[1 - self.turn]
        if other.cuff == 2:
            other.cuff = 1
            self._say("⛓️ Ta bị còng, mất lượt." if self.turn == PLAYER else "⛓️ Ngươi bị còng, mất lượt.")
            return
        self.turn = 1 - self.turn
        other.cuff = 0

    def _reload(self) -> None:
        self.load += 1
        total = self.rng.randint(MIN_SHELLS, MAX_SHELLS)
        # Quanh một nửa, và luôn có ít nhất một viên mỗi loại.
        live = min(total - 1, max(1, total // 2 + self.rng.choice((-1, 0, 1))))
        self.shells = [True] * live + [False] * (total - live)
        self.rng.shuffle(self.shells)
        self.position, self.inverted, self.sawed = 0, False, False
        for side in self.sides:
            side.known.clear()
            side.cuff = 0
        self.turn = PLAYER
        self._say(f"🔫 {_NUMBERS[live]} thật. {_NUMBERS[total - live]} giả. Thứ tự không ai biết.")
        count = 0 if self.load == 1 else 2 if self.load == 2 else 4
        if count:
            for side in self.sides:
                for _ in range(min(count, MAX_ITEMS - side.items.total())):
                    side.items[self.rng.choice(tuple(ITEMS))] += 1
            self._say(f"📦 Mỗi bên nhận {_NUMBERS[count].lower()} món.")


def _shell(live: bool) -> str:
    return "đạn thật" if live else "đạn giả"
