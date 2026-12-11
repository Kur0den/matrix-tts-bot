"""config の読み込みと上書きのテスト。"""

from __future__ import annotations

from pathlib import Path

from ttbot.config import load


def test_defaults_are_matrix_org_and_http():
    cfg = load(None, environ={})
    assert cfg.matrix.homeserver == "https://matrix.org"
    assert cfg.voicevox.mode == "http"
    assert cfg.tts.max_chars == 200


def test_toml_then_env_then_cli(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text(
        "[matrix]\n"
        'homeserver = "https://toml.example"\n'
        'user_id = "@bot:toml.example"\n'
        "[voicevox]\n"
        'mode = "docker"\n'
        'url = "http://toml:50021"\n'
        "[tts]\n"
        "max_chars = 120\n",
        encoding="utf-8",
    )
    env = {
        "TTBOT_MATRIX_HOMESERVER": "https://env.example",
        "TTBOT_TTS_MAX_CHARS": "80",
    }
    cfg = load(path, environ=env, overrides={"voicevox": {"mode": "http"}})
    assert cfg.matrix.homeserver == "https://env.example"      # env が TOML に勝つ
    assert cfg.matrix.user_id == "@bot:toml.example"            # 触ってない値は残る
    assert cfg.tts.max_chars == 80
    assert cfg.voicevox.url == "http://toml:50021"
    assert cfg.voicevox.mode == "http"                          # CLI が env に勝つ


def test_unknown_keys_are_ignored(tmp_path: Path):
    path = tmp_path / "config.toml"
    path.write_text("[matrix]\nhomeserver = \"https://x\"\nnope = 1\n", encoding="utf-8")
    cfg = load(path, environ={})
    assert cfg.matrix.homeserver == "https://x"


def test_validate_reports_missing_credentials():
    cfg = load(None, environ={"TTBOT_MATRIX_USER_ID": "@bot:example.org"})
    problems = cfg.validate()
    assert any("access token" in p for p in problems)
    assert any("device_id" in p for p in problems)


def test_redacted_hides_secrets():
    cfg = load(None, environ={
        "TTBOT_MATRIX_USER_ID": "@bot:example.org",
        "TTBOT_MATRIX_DEVICE_ID": "DEV",
        "TTBOT_MATRIX_ACCESS_TOKEN": "syt_secret",
    })
    shown = cfg.redacted()
    assert shown["matrix"]["access_token"] == "***"
    assert "syt_secret" not in str(shown)
