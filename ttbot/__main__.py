"""CLI 入口。"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys

import structlog

from . import e2ee, matrixrtc, sfu
from .app import BotApp
from .config import Config, load
from .tts import VoicevoxClient


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ttbot",
        description="Matrix 通話で読み上げる TTS ボット",
    )
    p.add_argument("--config", default=None, help="config.toml の場所")
    p.add_argument("--homeserver", default=None, help="matrix.homeserver を上書き")
    p.add_argument("--voicevox-mode", default=None, choices=("http", "docker"))
    p.add_argument("--voicevox-url", default=None)
    p.add_argument("--print-config", action="store_true", help="解決後の設定を出して終わる")
    p.add_argument("--print-join", action="store_true",
                   help="出す予定の call.member と JWT の中身を出して終わる")
    p.add_argument("--voicevox-check", action="store_true",
                   help="VOICEVOX に繋がるかだけ確かめる")
    p.add_argument("--dry-run", action="store_true",
                   help="sync してコマンド解釈だけログに出す（通話には入らない）")
    p.add_argument("--room", default=None, help="対象の部屋 ID")
    p.add_argument("--say", default=None, help="1回だけ読む文（--room と一緒に）")
    p.add_argument("--log-level", default=os.environ.get("TTBOT_LOG_LEVEL", "info"),
                   choices=("debug", "info", "warning", "error"))
    return p


def _config(args: argparse.Namespace) -> Config:
    overrides = {
        "matrix": {"homeserver": args.homeserver},
        "voicevox": {"mode": args.voicevox_mode, "url": args.voicevox_url},
    }
    return load(args.config, overrides=overrides)


def _log(level: str):
    levels = {
        "debug": logging.DEBUG, "info": logging.INFO,
        "warning": logging.WARNING, "error": logging.ERROR,
    }
    structlog.configure(
        wrapper_class=structlog.make_filtering_bound_logger(
            levels.get(level.lower(), logging.INFO)
        ),
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.dev.ConsoleRenderer(colors=False),
        ],
    )
    return structlog.get_logger()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    log = _log(args.log_level)
    cfg = _config(args)

    if args.print_config:
        print(json.dumps({"config": cfg.redacted(), "db": str(cfg.db_path),
                          "problems": cfg.validate()},
                         ensure_ascii=False, indent=2))
        return 0

    if args.print_join:
        print(json.dumps(_join_preview(cfg), ensure_ascii=False, indent=2))
        return 0

    if args.voicevox_check:
        problems = cfg.voicevox.validate()
        if problems:
            for problem in problems:
                print(f"設定: {problem}", file=sys.stderr)
            return 2
        return asyncio.run(_voicevox_check(cfg, log))

    problems = cfg.validate()
    if problems:
        for problem in problems:
            print(f"設定: {problem}", file=sys.stderr)
        return 2

    return asyncio.run(_run(args, cfg, log))


def _join_preview(cfg: Config) -> dict:
    service = sfu.self_hosted_config(cfg, "<room_id>")
    service_url = service.service_url if service else "https://livekit.example.invalid"
    content = matrixrtc.build_call_member(
        user_id=cfg.matrix.user_id or "@bot:example.org",
        device_id=cfg.matrix.device_id or "DEVICE",
        session_id="ttbot-preview",
        livekit_service_url=service_url,
        livekit_alias="<room_id>",
    )
    preview = {
        "state_event_type": matrixrtc.CALL_MEMBER_TYPE,
        "state_key": matrixrtc.member_state_key(cfg.matrix.user_id or "@bot:example.org",
                                                cfg.matrix.device_id or "DEVICE"),
        "content": content,
        "key_event_type": e2ee.EVENT_PREFIX,
        "key_content_example": e2ee.build_content(
            "<room_id>",
            content["membershipID"],
            cfg.matrix.device_id or "DEVICE",
            b"\x00" * 32,
        ),
        "self_hosted_livekit": bool(service),
        "identity": sfu.jwt_identity(service.token) if service else None,
    }
    return preview


async def _voicevox_check(cfg: Config, log) -> int:
    client = VoicevoxClient(cfg.voicevox, log=log)
    try:
        await client.start()
        version = await client.version()
        speakers = await client.speakers()
        names = [s.get("name") for s in speakers][:5]
        print(f"VOICEVOX {version} ({client.url})")
        print(f"話者 {len(speakers)} 件: {', '.join(str(n) for n in names)}")
        return 0
    except Exception as exc:
        print(f"VOICEVOX に繋がらない: {exc}", file=sys.stderr)
        return 1
    finally:
        await client.close()


async def _run(args: argparse.Namespace, cfg: Config, log) -> int:
    app = BotApp(cfg, log=log, dry_run=args.dry_run)
    await app.start()
    try:
        if args.say:
            if not args.room:
                print("--say には --room が要る", file=sys.stderr)
                return 2
            await app.join_room(args.room)
            app.sessions[args.room].queue.put_nowait((cfg.matrix.user_id, args.say))
            await app.sessions[args.room].queue.join()
            await app.leave_room(args.room)
            return 0
        await app.run_forever()
        return 0
    finally:
        await app.stop()


if __name__ == "__main__":
    sys.exit(main())
