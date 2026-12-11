"""読み上げ用に本文を整える。"""

from __future__ import annotations

import re

_CODE_FENCE = re.compile(r"```.*?```", re.S)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"https?://\S+")
_MATRIX_TO = re.compile(r"<https?://matrix\.to/#/[^>\s]+>")
_MENTION = re.compile(r"@\S+:\S+")
_SPACES = re.compile(r"[ \t]+")
_BLANKS = re.compile(r"\n{2,}")

READABLE_MSGTYPES = ("m.text", "m.notice", "m.emote")


def clean(body: str, max_chars: int = 200) -> str:
    """コード・URL・メンションを落として読み上げ用の文にする。"""
    text = _CODE_FENCE.sub(" ", body)
    text = _MATRIX_TO.sub(" ", text)
    text = _INLINE_CODE.sub(" ", text)
    text = _URL.sub(" ", text)
    text = _MENTION.sub(" ", text)
    text = _SPACES.sub(" ", text)
    text = _BLANKS.sub("\n", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "…"
    return text


def should_read(body: str, *, own_user_id: str, prefix: str, sender: str,
                msgtype: str = "m.text", max_chars: int = 200) -> bool:
    """この本文を読み上げるべきか。"""
    if sender == own_user_id:
        return False
    if msgtype not in READABLE_MSGTYPES:
        return False
    if body.strip().startswith(prefix):
        return False
    return bool(clean(body, max_chars))
