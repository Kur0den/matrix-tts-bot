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

    async def stream(self, text, voice):
        self.calls.append((text, voice.speaker))
        yield np.zeros(960, dtype=np.int16)

    async def resolve_speaker(self, spec):
        return 1 if isinstance(spec, str) else spec

class FakeCall:
    def __init__(self) -> None:
        self.spoken: list[int] = []
        self.sfu = SimpleNamespace(service_url="", url="wss://lk")
        self.closed = False
        self.connected = True

    async def speak(self, pcm) -> None:
        self.spoken.append(int(pcm.size))

    async def speak_stream(self, chunks) -> None:
        async for pcm in chunks:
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
    names = [name for name, _ in events]
    assert "command.dry_run" in names
    assert "command.received" in names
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


def _text_event(body: str, sender: str = "@u:example.org"):
    """（テスト用）m.room.message を nio のイベントに変換する。"""
    from nio.events import Event

    return Event.parse_event({
        "type": "m.room.message",
        "event_id": "$e1",
        "sender": sender,
        "origin_server_ts": 1,
        "content": {"msgtype": "m.text", "body": body},
    })


async def test_own_messages_are_ignored_entirely(tmp_path: Path):
    """自分の返事（!tts で始まる）を自分のコマンドとして拾わないこと。"""
    app, _ = _app(tmp_path)
    session = _attach_session(app)
    own = app.cfg.matrix.user_id
    await app.handle_message("!r:example.org", own, "!tts <コマンド> で操作するの")
    assert app.client.sent == []
    await app.handle_message("!r:example.org", own, "ふつうの文")
    assert session.queue.qsize() == 0


async def test_other_users_commands_still_work(tmp_path: Path):
    app, _ = _app(tmp_path)
    await app.handle_message("!r:example.org", "@u:example.org", "!tts help")
    assert app.client.sent and app.client.sent[-1].startswith("!tts ")


async def test_handle_event_reads_parsed_text_event(tmp_path: Path):
    app, _ = _app(tmp_path)
    session = _attach_session(app)
    event = _text_event("やあ")
    assert type(event).__name__ == "RoomMessageText"
    await app.handle_event("!r:example.org", event)
    assert session.queue.get_nowait() == ("@u:example.org", "やあ")


def test_sync_response_field_name_is_what_we_read():
    """nio が to_device_events を改名したらテストで気づけるようにする。"""
    import dataclasses

    from nio.responses import SyncResponse

    names = {f.name for f in dataclasses.fields(SyncResponse)}
    assert "to_device_events" in names
    assert "to_device" not in names


async def test_handle_sync_tolerates_missing_to_device(tmp_path: Path):
    app, _ = _app(tmp_path)
    await app.handle_sync(SimpleNamespace(rooms=None))


async def test_handle_sync_reads_key_events_and_room_messages(tmp_path: Path):
    """本物の SyncResponse で、鍵イベントと部屋メッセージが両方拾えること。"""
    from nio.responses import SyncResponse

    app, _ = _app(tmp_path)
    session = _attach_session(app)
    resp = SyncResponse.from_dict({
        "next_batch": "s1",
        "rooms": {"join": {"!r:example.org": {
            "timeline": {"events": [{
                "type": "m.room.message", "event_id": "$1",
                "sender": "@u:example.org", "origin_server_ts": 1,
                "content": {"msgtype": "m.text", "body": "よろしく"},
            }], "limited": False, "prev_batch": "s0"},
            "state": {"events": []}, "ephemeral": {"events": []},
            "account_data": {"events": []}, "summary": {},
        }}, "invite": {}, "leave": {}, "knock": {}},
        "to_device": {"events": [{
            "type": "m.call.encryption_keys", "sender": "@u:example.org",
            "content": {"device_id": "D2", "keys": [{"key": "AAEC", "index": 0}]},
        }]},
        "device_lists": {"changed": [], "left": []},
        "device_one_time_keys_count": {},
        "presence": {"events": []},
        "account_data": {"events": []},
    })
    await app.handle_sync(resp)
    sender, body = session.queue.get_nowait()
    assert (sender, body) == ("@u:example.org", "よろしく")


def test_crypto_available_matches_import():
    from ttbot.app import crypto_available

    try:
        import vodozemac  # noqa: F401
    except ImportError:
        expected = False
    else:
        expected = True
    assert crypto_available() is expected


async def test_encrypted_event_warns_instead_of_silence(tmp_path: Path):
    cfg = load(None, environ={
        "TTBOT_MATRIX_USER_ID": "@bot:example.org",
        "TTBOT_MATRIX_DEVICE_ID": "DEV",
        "TTBOT_DATA_DIR": str(tmp_path),
    })
    warnings: list[tuple[str, dict]] = []

    class Log:
        def info(self, name, **kw): ...
        def warning(self, name, **kw): warnings.append((name, kw))

    app = BotApp(cfg, log=Log(), voicevox=FakeTTS(),
                 store=Store(tmp_path / "ttbot.db"))
    await app.handle_event("!r:example.org", SimpleNamespace(
        type="m.room.encrypted", content={"ciphertext": "x"}))
    assert warnings and warnings[0][0] == "room.encrypted_event"
