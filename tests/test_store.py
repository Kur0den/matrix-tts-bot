"""store（SQLite）のテスト。"""

from __future__ import annotations

from pathlib import Path

from ttbot.store import Store


def _store(tmp_path: Path) -> Store:
    return Store(tmp_path / "db" / "ttbot.db", default_speaker=3)


def test_join_and_leave_rooms_persist(tmp_path: Path):
    store = _store(tmp_path)
    store.join_room("!a:example.org")
    store.join_room("!b:other.net")
    assert store.is_joined("!a:example.org")
    assert [r["room_id"] for r in store.list_rooms()] == ["!a:example.org", "!b:other.net"]
    store.leave_room("!a:example.org")
    assert not store.is_joined("!a:example.org")
    store.close()

    reopened = _store(tmp_path)
    assert reopened.is_joined("!b:other.net")   # 再起動しても残る
    reopened.close()


def test_room_pause_flag(tmp_path: Path):
    store = _store(tmp_path)
    store.join_room("!a:example.org")
    assert store.room_paused("!a:example.org") is False
    store.set_room_paused("!a:example.org", True)
    assert store.room_paused("!a:example.org") is True
    store.close()


def test_voice_defaults_to_configured_speaker(tmp_path: Path):
    store = _store(tmp_path)
    assert store.get_voice("@u:example.org").speaker == 3
    store.close()


def test_voice_merges_speaker_and_params(tmp_path: Path):
    store = _store(tmp_path)
    store.set_voice("@u:example.org", speaker=8)
    voice = store.set_voice("@u:example.org", params={"speed": 1.3})
    assert voice.speaker == 8
    assert voice.params == {"speed": 1.3}
    store.close()


def test_user_enabled_default_and_toggle(tmp_path: Path):
    store = _store(tmp_path)
    assert store.user_enabled("@u:example.org") is True
    store.set_user_enabled("@u:example.org", False)
    assert store.user_enabled("@u:example.org") is False
    store.set_user_enabled("@u:example.org", True)
    assert store.user_enabled("@u:example.org") is True
    store.close()


def test_kv_roundtrip(tmp_path: Path):
    store = _store(tmp_path)
    assert store.get_kv("since") is None
    store.set_kv("since", "s123")
    assert store.get_kv("since") == "s123"
    store.close()
