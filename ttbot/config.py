"""設定の読み込み。TOML → 環境変数 → CLI 引数の順で上書きする。"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

ENV_PREFIX = "TTBOT_"

# (セクション, フィールド, 環境変数名, 型)
_ENV_MAP: tuple[tuple[str, str, str, type], ...] = (
    ("matrix", "homeserver", "TTBOT_MATRIX_HOMESERVER", str),
    ("matrix", "user_id", "TTBOT_MATRIX_USER_ID", str),
    ("matrix", "device_id", "TTBOT_MATRIX_DEVICE_ID", str),
    ("matrix", "command_prefix", "TTBOT_MATRIX_COMMAND_PREFIX", str),
    ("matrix", "access_token", "TTBOT_MATRIX_ACCESS_TOKEN", str),
    ("matrix", "password", "TTBOT_MATRIX_PASSWORD", str),
    ("voicevox", "mode", "TTBOT_VOICEVOX_MODE", str),
    ("voicevox", "url", "TTBOT_VOICEVOX_URL", str),
    ("voicevox", "docker_image", "TTBOT_VOICEVOX_DOCKER_IMAGE", str),
    ("voicevox", "docker_name", "TTBOT_VOICEVOX_DOCKER_NAME", str),
    ("voicevox", "docker_port", "TTBOT_VOICEVOX_DOCKER_PORT", int),
    ("voicevox", "timeout", "TTBOT_VOICEVOX_TIMEOUT", float),
    ("tts", "max_chars", "TTBOT_TTS_MAX_CHARS", int),
    ("tts", "default_speaker", "TTBOT_TTS_DEFAULT_SPEAKER", int),
    ("tts", "read_history", "TTBOT_TTS_READ_HISTORY", bool),
    ("tts", "data_dir", "TTBOT_DATA_DIR", str),
)

VOICEVOX_MODES = ("http", "docker")


def _as_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _coerce(raw: str, kind: type) -> Any:
    if kind is str:
        return raw
    if kind is bool:
        return _as_bool(raw)
    if kind is int:
        return int(raw)
    if kind is float:
        return float(raw)
    raise TypeError(kind)


@dataclass
class MatrixConfig:
    homeserver: str = "https://matrix.org"
    user_id: str = ""
    device_id: str = ""
    command_prefix: str = "!tts"
    access_token: str = field(default="", repr=False)
    password: str = field(default="", repr=False)

    def validate(self) -> list[str]:
        problems: list[str] = []
        if not self.homeserver.startswith(("http://", "https://")):
            problems.append("matrix.homeserver は http(s):// で始まる URL にして")
        if not self.user_id.startswith("@"):
            problems.append("matrix.user_id は @user:server の形にして")
        if not self.device_id:
            problems.append("matrix.device_id を決めて（membershipID に使う）")
        if not self.access_token and not self.password:
            problems.append("access token か password のどちらかが必要")
        if not self.command_prefix:
            problems.append("matrix.command_prefix が空")
        return problems


@dataclass
class VoicevoxConfig:
    mode: str = "http"
    url: str = "http://127.0.0.1:50021"
    docker_image: str = "voicevox/voicevox_engine:cpu-latest"
    docker_name: str = "voicevox-engine"
    docker_port: int = 50021
    timeout: float = 120.0

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.mode not in VOICEVOX_MODES:
            problems.append(f"voicevox.mode は {VOICEVOX_MODES} のどれか")
        if not self.url.startswith(("http://", "https://")):
            problems.append("voicevox.url は http(s):// で始まる URL にして")
        return problems


@dataclass
class TtsConfig:
    max_chars: int = 200
    default_speaker: int = 3
    read_history: bool = False
    data_dir: str = "data"

    def validate(self) -> list[str]:
        problems: list[str] = []
        if self.max_chars < 10:
            problems.append("tts.max_chars は 10 以上")
        if self.default_speaker < 0:
            problems.append("tts.default_speaker は 0 以上")
        return problems


@dataclass
class Config:
    matrix: MatrixConfig = field(default_factory=MatrixConfig)
    voicevox: VoicevoxConfig = field(default_factory=VoicevoxConfig)
    tts: TtsConfig = field(default_factory=TtsConfig)

    @property
    def db_path(self) -> Path:
        return Path(self.tts.data_dir) / "ttbot.db"

    def validate(self) -> list[str]:
        return self.matrix.validate() + self.voicevox.validate() + self.tts.validate()

    def redacted(self) -> dict[str, Any]:
        """秘密を伏せた表示用の dict。"""
        return {
            "matrix": {
                "homeserver": self.matrix.homeserver,
                "user_id": self.matrix.user_id,
                "device_id": self.matrix.device_id,
                "command_prefix": self.matrix.command_prefix,
                "access_token": "***" if self.matrix.access_token else "",
                "password": "***" if self.matrix.password else "",
            },
            "voicevox": {
                "mode": self.voicevox.mode,
                "url": self.voicevox.url,
                "docker_image": self.voicevox.docker_image,
                "docker_name": self.voicevox.docker_name,
                "docker_port": self.voicevox.docker_port,
                "timeout": self.voicevox.timeout,
            },
            "tts": {
                "max_chars": self.tts.max_chars,
                "default_speaker": self.tts.default_speaker,
                "read_history": self.tts.read_history,
                "data_dir": self.tts.data_dir,
            },
        }


def _section_class(name: str) -> Any:
    return {"matrix": MatrixConfig, "voicevox": VoicevoxConfig, "tts": TtsConfig}[name]


def load(
    path: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
    overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> Config:
    """設定を組み立てる。

    path があれば TOML を読み、environ の TTBOT_* を重ね、最後に overrides
    （``{"matrix": {"homeserver": ...}}``）を重ねる。
    """
    raw: dict[str, dict[str, Any]] = {"matrix": {}, "voicevox": {}, "tts": {}}

    if path is not None:
        p = Path(path)
        if p.exists():
            with p.open("rb") as fh:
                data = tomllib.load(fh)
            for section in raw:
                for key, value in (data.get(section) or {}).items():
                    if key in _section_class(section).__dataclass_fields__:
                        raw[section][key] = value

    env = os_environ(environ)
    for section, fld, env_name, kind in _ENV_MAP:
        if env_name in env and env[env_name] != "":
            raw[section][fld] = _coerce(env[env_name], kind)

    for section, values in (overrides or {}).items():
        for key, value in values.items():
            if value is None:
                continue
            if key in _section_class(section).__dataclass_fields__:
                raw[section][key] = value

    return Config(
        matrix=MatrixConfig(**raw["matrix"]),
        voicevox=VoicevoxConfig(**raw["voicevox"]),
        tts=TtsConfig(**raw["tts"]),
    )


def os_environ(environ: Mapping[str, str] | None) -> Mapping[str, str]:
    if environ is not None:
        return environ
    import os

    return os.environ
