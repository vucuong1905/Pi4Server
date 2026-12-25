"""Spender domain definitions for shared VPBank credit card tracking (Ốc, Ếch, Dùng chung)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

DEFAULT_SPENDER = "shared"
SPENDER_ORDER: tuple[str, ...] = ("oc", "ech", "shared")
VALID_SPENDER_KEYS: frozenset[str] = frozenset(SPENDER_ORDER)


@dataclass(frozen=True)
class SpenderInfo:
    """Display metadata for a card spender bucket."""

    key: str
    emoji: str
    label: str
    short_label: str

    @property
    def display(self) -> str:
        return f"{self.emoji} {self.label}"

    @property
    def short_display(self) -> str:
        return f"{self.emoji} {self.short_label}"


def build_spenders(primary_name: str = "Ốc", partner_name: str = "Ếch") -> dict[str, SpenderInfo]:
    """Build spender metadata map using configured display nicknames."""
    p_name = primary_name.strip() or "Ốc"
    g_name = partner_name.strip() or "Ếch"
    return {
        "oc": SpenderInfo("oc", "🐚", p_name, p_name),
        "ech": SpenderInfo("ech", "🐸", g_name, g_name),
        "shared": SpenderInfo("shared", "💑", "Dùng chung", "Chung"),
    }


DEFAULT_SPENDERS: dict[str, SpenderInfo] = build_spenders()


def get_spender(key: str, spenders: dict[str, SpenderInfo] | None = None) -> SpenderInfo:
    """Return SpenderInfo for key, falling back to 'shared'."""
    table = spenders or DEFAULT_SPENDERS
    return table.get(key, table[DEFAULT_SPENDER])


def format_spender(key: str, spenders: dict[str, SpenderInfo] | None = None) -> str:
    """Return formatted '<emoji> <label>' string."""
    return get_spender(key, spenders).display


def _norm_alias(text: str) -> str:
    replaced = text.replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", replaced)
    ascii_text = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return " ".join(ascii_text.lower().split())


def parse_spender_alias(
    raw: str,
    primary_name: str = "Ốc",
    partner_name: str = "Ếch",
) -> str | None:
    """Parse user-typed spender alias (accent-insensitive) into 'oc', 'ech', or 'shared'."""
    norm = _norm_alias(raw or "")
    if not norm:
        return None
    primary_aliases = {"oc", "primary", "me", "toi", _norm_alias(primary_name)}
    partner_aliases = {"ech", "partner", "gf", "ban gai", _norm_alias(partner_name)}
    shared_aliases = {"chung", "dung chung", "shared", "both", "ca hai", "2 nguoi"}

    if norm in primary_aliases:
        return "oc"
    if norm in partner_aliases:
        return "ech"
    if norm in shared_aliases:
        return "shared"
    return None
