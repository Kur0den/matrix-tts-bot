"""`!tts` コマンドの解釈。"""

from __future__ import annotations

from dataclasses import dataclass

SUBCOMMANDS = (
    "join", "leave", "on", "off", "voice", "param", "show", "say", "status", "help",
)

# VOICEVOX のパラメータ名 → 範囲
PARAM_RANGES: dict[str, tuple[float, float]] = {
    "speed": (0.5, 2.0),
    "pitch": (-0.15, 0.15),
    "intonation": (0.0, 2.0),
    "volume": (0.0, 2.0),
}


@dataclass(frozen=True)
class Command:
    name: str
    args: tuple[str, ...]
    raw: str


class CommandError(ValueError):
    """コマンドの引数がおかしい。"""


def is_command(body: str, prefix: str = "!tts") -> bool:
    return body.strip().startswith(prefix)


def parse(body: str, prefix: str = "!tts") -> Command | None:
    text = body.strip()
    if not text.startswith(prefix):
        return None
    rest = text[len(prefix):].strip()
    if not rest:
        return Command("help", (), text)
    parts = rest.split()
    name = parts[0].lower()
    if name not in SUBCOMMANDS:
        raise CommandError(f"知らないコマンド: {name}")
    return Command(name, tuple(parts[1:]), text)


def parse_assignments(args: tuple[str, ...]) -> dict[str, float]:
    """``speed=1.2 pitch=-0.05`` を dict にする。"""
    out: dict[str, float] = {}
    for item in args:
        if "=" not in item:
            raise CommandError(f"name=value の形で書いて: {item}")
        key, _, raw = item.partition("=")
        key = key.strip().lower()
        if key not in PARAM_RANGES:
            raise CommandError(f"知らないパラメータ: {key}")
        try:
            value = float(raw)
        except ValueError as exc:
            raise CommandError(f"数値じゃない: {raw}") from exc
        low, high = PARAM_RANGES[key]
        if not low <= value <= high:
            raise CommandError(f"{key} は {low} 〜 {high} の範囲で")
        out[key] = value
    if not out:
        raise CommandError("パラメータを1つ以上指定して")
    return out


def parse_speaker(text: str) -> int | str:
    """`3` なら int、`ずんだもん` なら str として返す。"""
    text = text.strip()
    if not text:
        raise CommandError("話者を指定して")
    try:
        return int(text)
    except ValueError:
        return text
