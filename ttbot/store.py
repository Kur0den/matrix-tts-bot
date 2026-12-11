"""SQLite に join 状態とユーザーごとの声を保存する。"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS joined_rooms (
    room_id   TEXT PRIMARY KEY,
    paused    INTEGER NOT NULL DEFAULT 0,
    joined_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_voices (
    user_id     TEXT PRIMARY KEY,
    speaker     INTEGER,
    style       TEXT,
    params_json TEXT NOT NULL DEFAULT '{}',
    enabled     INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

PARAMS = ("speed", "pitch", "intonation", "volume")


@dataclass
class Voice:
    speaker: int
    style: str | None = None
    params: dict[str, float] = field(default_factory=dict)

    def merged(self, *, speaker: int | None = None, style: str | None = None,
               params: dict[str, float] | None = None) -> "Voice":
        return Voice(
            speaker=self.speaker if speaker is None else speaker,
            style=self.style if style is None else style,
            params={**self.params, **(params or {})},
        )


class Store:
    def __init__(self, path: str | Path, default_speaker: int = 3):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.default_speaker = default_speaker
        self._conn = sqlite3.connect(str(self.path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # --- 部屋 ---
    def join_room(self, room_id: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO joined_rooms(room_id, paused, joined_at) VALUES(?, ?, ?)",
            (room_id, 0, _now()),
        )
        self._conn.commit()

    def leave_room(self, room_id: str) -> None:
        self._conn.execute("DELETE FROM joined_rooms WHERE room_id = ?", (room_id,))
        self._conn.commit()

    def list_rooms(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT room_id, paused, joined_at FROM joined_rooms ORDER BY joined_at"
        ).fetchall()
        return [dict(r) for r in rows]

    def is_joined(self, room_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM joined_rooms WHERE room_id = ?", (room_id,)
        ).fetchone()
        return row is not None

    def set_room_paused(self, room_id: str, paused: bool) -> None:
        self._conn.execute(
            "UPDATE joined_rooms SET paused = ? WHERE room_id = ?",
            (1 if paused else 0, room_id),
        )
        self._conn.commit()

    def room_paused(self, room_id: str) -> bool:
        row = self._conn.execute(
            "SELECT paused FROM joined_rooms WHERE room_id = ?", (room_id,)
        ).fetchone()
        return bool(row["paused"]) if row else False

    # --- ユーザーごとの声 ---
    def get_voice(self, user_id: str) -> Voice:
        row = self._conn.execute(
            "SELECT speaker, style, params_json FROM user_voices WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return Voice(speaker=self.default_speaker)
        return Voice(
            speaker=row["speaker"] if row["speaker"] is not None else self.default_speaker,
            style=row["style"],
            params=json.loads(row["params_json"] or "{}"),
        )

    def set_voice(self, user_id: str, *, speaker: int | None = None,
                  style: str | None = None,
                  params: dict[str, float] | None = None) -> Voice:
        voice = self.get_voice(user_id).merged(speaker=speaker, style=style, params=params)
        self._conn.execute(
            "INSERT INTO user_voices(user_id, speaker, style, params_json, enabled) "
            "VALUES(?, ?, ?, ?, COALESCE((SELECT enabled FROM user_voices WHERE user_id = ?), 1)) "
            "ON CONFLICT(user_id) DO UPDATE SET speaker = excluded.speaker, "
            "style = excluded.style, params_json = excluded.params_json",
            (user_id, voice.speaker, voice.style, json.dumps(voice.params), user_id),
        )
        self._conn.commit()
        return voice

    def user_enabled(self, user_id: str) -> bool:
        row = self._conn.execute(
            "SELECT enabled FROM user_voices WHERE user_id = ?", (user_id,)
        ).fetchone()
        return True if row is None else bool(row["enabled"])

    def set_user_enabled(self, user_id: str, enabled: bool) -> None:
        self._conn.execute(
            "INSERT INTO user_voices(user_id, enabled) VALUES(?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET enabled = excluded.enabled",
            (user_id, 1 if enabled else 0),
        )
        self._conn.commit()

    # --- 汎用 ---
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        row = self._conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return default if row is None else row["value"]

    def set_kv(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO kv(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        self._conn.commit()


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
