"""メッセージ処理と読み上げキューのテスト（ネットワークは使わない）。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from ttbot.app import BotApp, RoomSession
from ttbot.config import load
from ttbot.store import Store


class FakeTTS:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def start(self) -> None: ...
    async def close(self) -> None: ...

    async def synthesize(self, text, voice):
        self.calls.append((text, voice.speaker))
        return np.zeros(960, dtype=np.int16), 48000

    async def resolve_speaker(self, spec):
        return 1 if isinstance(spec, str) else spec


class FakeCall:
    def __init__(self) -> None:
        self.spoken: list[int] = []
        self.sfu = SimpleNamespace(service_url="", url="wss://lk")
        self.closed = False

    async def speak(self, pcm) -> None:
        self.spoken.append(int(pcm.size))

    async def close(self) -> None:
        self.closed = True


class FakeClient:
    def __init__(self) -> None:
        self.sent: list[str] = []

    async def room_send(self, room_id, event_type, content, **kwargs) -> None:
        self.sent.append(content["body"])

    async def joined_members(self, room_id):
        return []


def _app(tmp_path: Path) -> tuple[BotApp, FakeTTS]:
    cfg = load(None, environ={
        "TTBOT_MATRIX_USER_ID": "@bot:example.org",
        "TTBOT_MATRIX_DEVICE_ID": "DEV",
        "TTBOT_DATA_DIR": str(tmp_path),
    })
    tts = FakeTTS()
    app = BotApp(cfg, voicevox=tts, store=Store(tmp_path / "ttbot.db"))
    app.client = FakeClient()
    return app, tts


def _attach_session(app: BotApp, room_id: str = "!r:example.org") -> RoomSession:
    session = RoomSession(room_id, FakeCall())
    app.sessions[room_id] = session
    return session


async def test_message_is_queued_with_cleaned_text(tmp_path: Path):
    app, _ = _app(tmp_path)
    session = _attach_session(app)
    await app.handle_message("!r:example.org", "@u:example.org",
                             "見て https://example.com ```py\nx=1\n```")
    sender, body = session.queue.get_nowait()
    assert sender == "@u:example.org"
    assert body == "見て"


async def test_messages_ignored_without_join_or_when_disabled(tmp_path: Path):
    app, _ = _app(tmp_path)
    await app.handle_message("!r:example.org", "@u:example.org", "こんにちは")
    assert not app.sessions

    session = _attach_session(app)
    app.store.set_user_enabled("@u:example.org", False)
    await app.handle_message("!r:example.org", "@u:example.org", "こんにちは")
    assert session.queue.qsize() == 0


async def test_commands_do_not_get_read(tmp_path: Path):
    app, _ = _app(tmp_path)
    session = _attach_session(app)
    await app.handle_message("!r:example.org", "@u:example.org", "!tts join")
    assert session.queue.qsize() == 0


async def test_dry_run_logs_commands_instead_of_joining(tmp_path: Path):
    cfg = load(None, environ={
        "TTBOT_MATRIX_USER_ID": "@bot:example.org",
        "TTBOT_MATRIX_DEVICE_ID": "DEV",
        "TTBOT_DATA_DIR": str(tmp_path),
    })
    events: list[tuple[str, dict]] = []

    class Log:
        def info(self, name, **kw): events.append((name, kw))
        def warning(self, name, **kw): events.append((name, kw))

    app = BotApp(cfg, log=Log(), voicevox=FakeTTS(),
                 store=Store(tmp_path / "ttbot.db"), dry_run=True)
    await app.handle_message("!r:example.org", "@u:example.org", "!tts join")
    assert events and events[0][0] == "command.dry_run"
    assert app.sessions == {}


async def test_speak_worker_uses_sender_voice(tmp_path: Path):
    app, tts = _app(tmp_path)
    session = _attach_session(app)
    app.store.set_voice("@u:example.org", speaker=42)
    session.worker = asyncio.create_task(app._speak_worker(session))
    session.queue.put_nowait(("@u:example.org", "こんばんは"))
    await asyncio.wait_for(session.queue.join(), timeout=2)
    session.worker.cancel()
    assert tts.calls == [("こんばんは", 42)]
    assert session.call.spoken and session.call.spoken[0] == 960


async def test_status_text_mentions_joined_rooms(tmp_path: Path):
    app, _ = _app(tmp_path)
    assert "入ってない" in app._status()
    _attach_session(app)
    assert "!r:example.org" in app._status()


async def test_help_command_replies_with_list(tmp_path: Path):
    app, _ = _app(tmp_path)
    await app.handle_message("!r:example.org", "@u:example.org", "!tts help")
    reply = app.client.sent[-1]
    assert "!tts join" in reply
    assert "!tts voice" in reply


async def test_help_topic_and_unknown_topic(tmp_path: Path):
    app, _ = _app(tmp_path)
    await app.handle_message("!r:example.org", "@u:example.org", "!tts help voice")
    assert app.client.sent[-1].startswith("!tts voice <話者ID|名前>")

    await app.handle_message("!r:example.org", "@u:example.org", "!tts help うたう")
    assert "できなかった" in app.client.sent[-1]
    assert "知らないコマンド" in app.client.sent[-1]


async def test_bare_prefix_shows_help(tmp_path: Path):
    app, _ = _app(tmp_path)
    await app.handle_message("!r:example.org", "@u:example.org", "!tts")
    assert "!tts status" in app.client.sent[-1]
