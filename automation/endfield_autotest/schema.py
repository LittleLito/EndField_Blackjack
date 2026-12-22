"""Canonical observation / decision schema for the 巫数乱斗 autotest harness.

The wire representation intentionally mirrors ``round_dp.PlayerState`` and
``tools/dump_cases.py`` so there is exactly one source of truth:

    card  = [rank_index, suit_index, enchant_index, bonus]
    rank  = A,2,...,10,J,Q,K -> 0..12
    suit  = S,H,C,D -> 0..3
    enchant = none,多彩,黄金,回溯,王国 -> -1..3

Human-friendly card strings (``H10/多彩+1`` / ``红桃10·多彩+1``) are accepted
when loading observations, and all wire data is strictly validated before a
request is sent to the solver.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

SCHEMA_VERSION = 1
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
SUITS = ("S", "H", "C", "D")
SUIT_NAMES = {"S": "黑桃", "H": "红桃", "C": "梅花", "D": "方片"}
SUIT_ALIASES = {
    "S": "S", "H": "H", "C": "C", "D": "D",
    "黑桃": "S", "红桃": "H", "梅花": "C", "方片": "D",
    "♠": "S", "♥": "H", "♣": "C", "♦": "D",
    "spade": "S", "heart": "H", "club": "C", "diamond": "D",
}
ENCHANTS = ("多彩", "黄金", "回溯", "王国")
ENCHANT_INDEX = {-1: "", 0: "多彩", 1: "黄金", 2: "回溯", 3: "王国"}
ENCHANT_TO_INDEX = {v: k for k, v in ENCHANT_INDEX.items()}
STATUSES = ("active", "stand", "bust")
RANK_INDEX = {rank: index for index, rank in enumerate(RANKS)}
SUIT_INDEX = {suit: index for index, suit in enumerate(SUITS)}
RANK_VALUE = {rank: (11 if rank == "A" else 10 if rank in ("J", "Q", "K") else int(rank)) for rank in RANKS}

_CATALOG_PATH = Path(__file__).resolve().parent.parent / "resources" / "blessings.json"


class ValidationError(ValueError):
    """Raised when an observation is structurally invalid or ambiguous."""


def _load_catalog() -> dict[str, Any]:
    try:
        return json.loads(_CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"all": [], "suit_choice": [], "regular": [], "additional": []}


_BLESSING_CATALOG = _load_catalog()
BLESSING_NAMES: tuple[str, ...] = tuple(_BLESSING_CATALOG.get("all", []))
SUIT_CHOICE_BLESSINGS: frozenset[str] = frozenset(_BLESSING_CATALOG.get("suit_choice", []))


def _name_key(value: str) -> str:
    """Normalize UI spacing / quotation marks without changing the kanji."""
    return re.sub(r"[\s“”\"'「」『』]", "", value).casefold()


_NAME_ALIASES = {_name_key(name): name for name in BLESSING_NAMES}


def canonical_blessing_name(value: str) -> str:
    """Map UI text such as ``变彩`` / ``“变彩”`` to the model's canonical name."""
    text = value.strip()
    if text in BLESSING_NAMES:
        return text
    return _NAME_ALIASES.get(_name_key(text), text)


class Status(StrEnum):
    ACTIVE = "active"
    STAND = "stand"
    BUST = "bust"


def normalize_suit(value: str | int) -> str:
    if isinstance(value, int):
        if 0 <= value < len(SUITS):
            return SUITS[value]
        raise ValidationError(f"花色索引越界: {value}")
    key = str(value).strip()
    if key in SUIT_ALIASES:
        return SUIT_ALIASES[key]
    low = key.casefold()
    if low in SUIT_ALIASES:
        return SUIT_ALIASES[low]
    if low in SUIT_NAMES.values():
        for code, name in SUIT_NAMES.items():
            if name == key:
                return code
    raise ValidationError(f"无法识别花色: {value!r}（应为 S/H/C/D 或黑桃/红桃/梅花/方片）")


@dataclass(frozen=True, slots=True)
class Card:
    rank: str
    suit: str
    enchant: str = ""
    bonus: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "rank", self.rank.strip().upper())
        object.__setattr__(self, "suit", normalize_suit(self.suit))
        enchant = (self.enchant or "").strip()
        if enchant in ("-", "无", "none", "None"):
            enchant = ""
        object.__setattr__(self, "enchant", enchant)
        if self.rank not in RANK_INDEX:
            raise ValidationError(f"无法识别点数: {self.rank!r}")
        if self.enchant and self.enchant not in ENCHANT_TO_INDEX:
            raise ValidationError(f"无法识别附术: {self.enchant!r}")
        if not isinstance(self.bonus, int) or isinstance(self.bonus, bool):
            raise ValidationError("bonus 必须是整数")
        if not -20 <= self.bonus <= 20:
            raise ValidationError(f"bonus 超出合理范围: {self.bonus}")

    @property
    def value(self) -> int:
        return RANK_VALUE[self.rank]

    @property
    def points(self) -> int:
        return max(1, self.value + self.bonus)

    @property
    def is_number(self) -> bool:
        return self.rank not in ("A", "J", "Q", "K")

    @property
    def is_face(self) -> bool:
        return self.rank in ("J", "Q", "K")

    def to_wire(self) -> list[int]:
        return [RANK_INDEX[self.rank], SUIT_INDEX[self.suit], ENCHANT_TO_INDEX[self.enchant], self.bonus]

    @classmethod
    def from_wire(cls, value: Sequence[int]) -> "Card":
        if not isinstance(value, (list, tuple)) or len(value) not in (2, 3, 4):
            raise ValidationError(f"卡牌编码应为长度 2~4 的数组，实际: {value!r}")
        rank, suit = int(value[0]), int(value[1])
        enchant_index = int(value[2]) if len(value) >= 3 else -1
        bonus = int(value[3]) if len(value) >= 4 else 0
        if not 0 <= rank < len(RANKS):
            raise ValidationError(f"点数索引越界: {rank}")
        if not 0 <= suit < len(SUITS):
            raise ValidationError(f"花色索引越界: {suit}")
        if enchant_index not in ENCHANT_INDEX:
            raise ValidationError(f"附术索引越界: {enchant_index}")
        return cls(RANKS[rank], SUITS[suit], ENCHANT_INDEX[enchant_index], bonus)

    @classmethod
    def from_compact(cls, text: str) -> "Card":
        """Parse ``H10``, ``H10/多彩``, ``H10/多彩+1`` or ``红桃10·多彩+1``."""
        raw = text.strip()
        bonus = 0
        match = re.search(r"([+-])\s*(\d+)\s*$", raw)
        if match:
            bonus = int(match.group(2)) * (1 if match.group(1) == "+" else -1)
            raw = raw[: match.start()].strip()
        raw = raw.replace("·", "/").replace("／", "/")
        enchant = ""
        if "/" in raw:
            raw, enchant = raw.split("/", 1)
            enchant = enchant.strip()
        pattern = re.compile(r"^\s*(黑桃|红桃|梅花|方片|[SHCDshcd]|♠|♥|♣|♦)\s*(A|10|[2-9JQK])\s*$", re.I)
        card_match = pattern.match(raw)
        if not card_match:
            raise ValidationError(f"无法解析卡牌文本: {text!r}（例：H10/多彩+1 或 红桃10）")
        return cls(card_match.group(2).upper(), normalize_suit(card_match.group(1)), enchant, bonus)

    @classmethod
    def from_any(cls, value: Any) -> "Card":
        if isinstance(value, Card):
            return value
        if isinstance(value, str):
            return cls.from_compact(value)
        if isinstance(value, Mapping):
            return cls(
                str(value["rank"]), normalize_suit(value["suit"]),
                str(value.get("enchant", "") or ""), int(value.get("bonus", 0)),
            )
        if isinstance(value, (list, tuple)):
            return cls.from_wire(value)
        raise ValidationError(f"无法从 {type(value).__name__} 构造 Card")

    def to_compact(self) -> str:
        text = f"{self.suit}{self.rank}"
        if self.enchant:
            text += f"/{self.enchant}"
        if self.bonus:
            text += f"{self.bonus:+d}"
        return text

    def to_human(self) -> str:
        text = f"{SUIT_NAMES[self.suit]}{self.rank}"
        if self.enchant:
            text += f"·{self.enchant}"
        if self.bonus:
            text += f"({self.points})"
        return text

    def __str__(self) -> str:
        return self.to_compact()


def cards_from_any(values: Iterable[Any] | None) -> tuple[Card, ...]:
    return tuple(Card.from_any(value) for value in (values or ()))


@dataclass(frozen=True, slots=True)
class PlayerState:
    """One player's public per-round state (same fields as round_dp.PlayerState)."""

    pid: int
    known_deck: tuple[Card, ...] = ()
    deck_count: int | None = None
    hand: tuple[Card, ...] = ()
    points: int = 0
    limit: int = 21
    extra: int = 0
    status: str = "active"
    soft_aces: int = 0
    guard_used: bool = False
    limit_used: bool = False
    limit_triggers: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.pid, int) or self.pid < 0:
            raise ValidationError(f"pid 必须是非负整数: {self.pid!r}")
        status = str(self.status).lower()
        if status not in STATUSES:
            raise ValidationError(f"未知状态: {self.status!r}")
        object.__setattr__(self, "status", status)
        deck = tuple(self.known_deck)
        hand = tuple(self.hand)
        object.__setattr__(self, "known_deck", deck)
        object.__setattr__(self, "hand", hand)
        if self.deck_count is None:
            object.__setattr__(self, "deck_count", len(deck))
        count = int(self.deck_count)
        if count < 0:
            raise ValidationError(f"pid {self.pid}: deck_count 不能为负")
        if len(deck) > count:
            raise ValidationError(
                f"pid {self.pid}: 已知牌库 {len(deck)} 张超过牌库总数 {count}；"
                "若牌被删改无法逐张确知，请把 known_deck 置空并只填 deck_count。"
            )
        for field_name in ("points", "limit", "extra", "soft_aces", "limit_triggers"):
            value = getattr(self, field_name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValidationError(f"pid {self.pid}: {field_name} 必须是整数")
        if not 0 <= self.soft_aces <= len(hand):
            raise ValidationError(f"pid {self.pid}: soft_aces 必须在 0..手牌数 之间")
        if self.limit <= 0:
            raise ValidationError(f"pid {self.pid}: limit 必须为正数，实际 {self.limit}")
        if self.soft_aces > 0 and self.status == "bust":
            raise ValidationError(f"pid {self.pid}: 已爆牌时 soft_aces 应为 0")

    @property
    def unknown_count(self) -> int:
        return max(0, int(self.deck_count or 0) - len(self.known_deck))

    def to_wire(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "known_deck": [card.to_wire() for card in self.known_deck],
            "deck_count": self.deck_count,
            "hand": [card.to_wire() for card in self.hand],
            "points": self.points,
            "limit": self.limit,
            "extra": self.extra,
            "status": self.status,
            "soft_aces": self.soft_aces,
            "guard_used": self.guard_used,
            "limit_used": self.limit_used,
            "limit_triggers": self.limit_triggers,
        }

    @classmethod
    def from_wire(cls, data: Mapping[str, Any]) -> "PlayerState":
        deck = data.get("known_deck", data.get("deck", []))
        hand = data.get("hand", [])
        return cls(
            pid=int(data["pid"]),
            known_deck=cards_from_any(deck),
            deck_count=int(data["deck_count"]) if data.get("deck_count") is not None else None,
            hand=cards_from_any(hand),
            points=int(data.get("points", 0)),
            limit=int(data.get("limit", 21)),
            extra=int(data.get("extra", 0)),
            status=str(data.get("status", "active")),
            soft_aces=int(data.get("soft_aces", 0)),
            guard_used=bool(data.get("guard_used", False)),
            limit_used=bool(data.get("limit_used", False)),
            limit_triggers=int(data.get("limit_triggers", 0)),
        )


@dataclass(frozen=True, slots=True)
class EffectSpec:
    """One owned blessing; ``suits`` is the resolved choice for suit-picking blessings."""

    name: str
    suits: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "name", canonical_blessing_name(self.name))
        suits = tuple(normalize_suit(suit) for suit in self.suits)
        object.__setattr__(self, "suits", suits)
        if len(set(suits)) != len(suits):
            raise ValidationError(f"祝福 {self.name}: suits 含重复花色")
        if self.name in SUIT_CHOICE_BLESSINGS and len(suits) > 1:
            raise ValidationError(f"祝福 {self.name}: 花色选择只能有一个，实际 {suits}")
        if len(suits) > 4:
            raise ValidationError(f"祝福 {self.name}: suits 过多")

    def to_wire(self) -> dict[str, Any]:
        return {"name": self.name, "suits": [SUIT_INDEX[suit] for suit in self.suits]}

    @classmethod
    def from_wire(cls, value: Any) -> "EffectSpec":
        if isinstance(value, EffectSpec):
            return value
        if isinstance(value, str):
            return cls(value)
        if isinstance(value, Mapping):
            return cls(str(value["name"]), tuple(value.get("suits", ()) or ()))
        raise ValidationError(f"无法解析祝福: {value!r}")


def normalize_effects(effects: Mapping[int | str, Sequence[Any] | Any] | None) -> dict[int, tuple[EffectSpec, ...]]:
    result: dict[int, tuple[EffectSpec, ...]] = {}
    for key, values in (effects or {}).items():
        pid = int(key)
        if isinstance(values, (str, Mapping, EffectSpec)):
            values = [values]
        result[pid] = tuple(EffectSpec.from_wire(item) for item in (values or ()))
    return result


@dataclass(frozen=True, slots=True)
class RoundView:
    """All four players' states plus their public blessing lists."""

    players: tuple[PlayerState, ...]
    effects: dict[int, tuple[EffectSpec, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        players = tuple(self.players)
        object.__setattr__(self, "players", players)
        if len(players) != 4:
            raise ValidationError(f"巫数乱斗应有 4 名玩家，实际 {len(players)} 名")
        pids = [player.pid for player in players]
        if len(set(pids)) != len(pids):
            raise ValidationError(f"玩家 pid 重复: {pids}")
        effects = normalize_effects(self.effects)
        object.__setattr__(self, "effects", effects)
        missing = [pid for pid in pids if pid not in effects]
        if missing:
            # An empty effect list is meaningful and must be explicit, not guessed.
            raise ValidationError(f"effects 缺少玩家: {missing}（没有祝福请显式写 []）")
        extra = [pid for pid in effects if pid not in pids]
        if extra:
            raise ValidationError(f"effects 含未知玩家 pid: {extra}")

    def player(self, pid: int) -> PlayerState:
        try:
            return next(player for player in self.players if player.pid == pid)
        except StopIteration as exc:
            raise ValidationError(f"没有 pid={pid} 的玩家") from exc

    def to_wire(self) -> dict[str, Any]:
        return {
            "view": [player.to_wire() for player in self.players],
            "effects": {
                str(pid): [effect.to_wire() for effect in items]
                for pid, items in sorted(self.effects.items())
            },
        }

    @classmethod
    def from_wire(cls, data: Mapping[str, Any]) -> "RoundView":
        view = data.get("view", data.get("players"))
        if view is None:
            raise ValidationError("缺少 view")
        effects = data.get("effects")
        if effects is None:
            raise ValidationError("缺少 effects（请给每位玩家显式列出祝福，没有则 []）")
        return cls(tuple(PlayerState.from_wire(item) for item in view), normalize_effects(effects))

    def validate_for_decision(self, observer_pid: int, *, warnings: list[str] | None = None) -> None:
        me = self.player(observer_pid)
        if me.status != "active":
            raise ValidationError(f"pid {observer_pid} 当前状态为 {me.status}，不能决策")
        for pid, items in self.effects.items():
            for effect in items:
                if effect.name in SUIT_CHOICE_BLESSINGS and not effect.suits:
                    message = f"pid {pid} 的 {effect.name} 未提供已选花色，求解器将回退到牌库多数花色"
                    if warnings is not None:
                        warnings.append(message)
        if len(BLESSING_NAMES) and any(
            effect.name not in BLESSING_NAMES for items in self.effects.values() for effect in items
        ):
            unknown = sorted(
                {effect.name for items in self.effects.values() for effect in items}
                - set(BLESSING_NAMES)
            )
            raise ValidationError(f"未知祝福名: {unknown}。可用名称见 resources/blessings.json")

    def summary(self) -> str:
        lines = []
        for player in self.players:
            label = f"P{player.pid}"
            status = "" if player.status == "active" else f" [{player.status}]"
            lines.append(
                f"{label}{status} 点数={player.points} 上限={player.limit} 额外={player.extra} "
                f"手牌={len(player.hand)} 牌库={player.deck_count} 祝福="
                + ("、".join(effect.name for effect in self.effects[player.pid]) or "无")
            )
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class Utility:
    first: float = 1.0
    second: float = 0.0
    third: float = 0.0
    fourth: float = 0.0
    bust: float = 0.0

    def to_wire(self) -> dict[str, float]:
        return {
            "first": self.first, "second": self.second, "third": self.third,
            "fourth": self.fourth, "bust": self.bust,
        }


DEFAULT_UTILITY = Utility()
WIN_SHARE = DEFAULT_UTILITY


@dataclass(frozen=True, slots=True)
class DecisionRequest:
    view: RoundView
    observer_pid: int = 0
    mode: str = "equilibrium"  # equilibrium | mixture | blend | baseline
    request_id: str = ""
    utility: Utility | None = None
    beliefs: dict[int, dict[str, float]] | None = None
    actions: dict[int, str] | None = None
    courage: float = 0.4
    patience: int | None = None
    op: str = "decide"

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", self.mode.lower())
        if self.mode not in ("equilibrium", "mixture", "blend", "baseline"):
            raise ValidationError(f"未知 mode: {self.mode}")
        if self.op not in ("decide", "update_beliefs"):
            raise ValidationError(f"未知 op: {self.op}")
        if self.op == "decide":
            self.view.validate_for_decision(self.observer_pid)
        if self.op == "update_beliefs" and self.actions is None:
            raise ValidationError("update_beliefs 需要 actions")

    def to_wire(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "op": self.op,
            "request_id": self.request_id,
            "observer_pid": self.observer_pid,
            "mode": self.mode,
            "courage": self.courage,
            **self.view.to_wire(),
        }
        if self.utility is not None:
            data["utility"] = self.utility.to_wire()
        if self.beliefs is not None:
            data["beliefs"] = {
                str(pid): {key: float(value) for key, value in weights.items()}
                for pid, weights in self.beliefs.items()
            }
        if self.actions is not None:
            data["actions"] = {str(pid): action for pid, action in self.actions.items()}
        if self.patience is not None:
            data["patience"] = self.patience
        return data


@dataclass(frozen=True, slots=True)
class DecisionResponse:
    ok: bool
    action: str | None = None
    value_if_stand: float | None = None
    value_if_draw: float | None = None
    value: float | None = None
    draw_prob: float | None = None
    mode: str | None = None
    iterations: int | None = None
    converged: bool | None = None
    elapsed_ms: float | None = None
    beliefs: dict[int, dict[str, float]] | None = None
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_wire(cls, data: Mapping[str, Any]) -> "DecisionResponse":
        beliefs = None
        if isinstance(data.get("beliefs"), Mapping):
            beliefs = {
                int(pid): {str(key): float(value) for key, value in weights.items()}
                for pid, weights in data["beliefs"].items()
            }
        return cls(
            ok=bool(data.get("ok", False)),
            action=data.get("action"),
            value_if_stand=data.get("value_if_stand"),
            value_if_draw=data.get("value_if_draw"),
            value=data.get("value"),
            draw_prob=data.get("draw_prob"),
            mode=data.get("mode"),
            iterations=data.get("iterations"),
            converged=data.get("converged"),
            elapsed_ms=data.get("elapsed_ms"),
            beliefs=beliefs,
            error=data.get("error"),
            raw=dict(data),
        )


def initial_beliefs(observer_pid: int = 0) -> dict[int, dict[str, float]]:
    """Uniform prior over the equilibrium + 3 baseline candidates."""
    keys = ("equilibrium", "baseline:0.2", "baseline:0.4", "baseline:0.6")
    return {pid: {key: 1.0 / len(keys) for key in keys} for pid in range(4) if pid != observer_pid}


def formatter_view(view: RoundView) -> str:
    """Compact human-readable snapshot used in logs and confirmation prompts."""
    chunks = []
    for player in view.players:
        effects = "、".join(
            effect.name + (f"[{''.join(effect.suits)}]" if effect.suits else "")
            for effect in view.effects[player.pid]
        ) or "无"
        chunks.append(
            f"P{player.pid} {player.status} 点{player.points}/限{player.limit}+{player.extra} "
            f"手[{ ' '.join(c.to_compact() for c in player.hand) or '-' }] "
            f"库{player.deck_count} 祝福:{effects}"
        )
    return " | ".join(chunks)
