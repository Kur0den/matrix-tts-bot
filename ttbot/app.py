"""sync ループ・コマンド・部屋ごとの通話セッションをつなぐ本体。"""

from __future__ import annotations

import asyncio
import time
from typing import Any
import httpx
import nio
from nio.events.room_events import RoomMessageEmote, RoomMessageNotice, RoomMessageText

from . import commands, e2ee, matrixrtc, sfu, text
from .config import Config
from .livekit import CallError, CallSession
from .store import Store
from .tts import Voice, VoicevoxClient, VoicevoxError

MEMBER_REFRESH_SEC = 3 * 60 * 60

# 読み上げ対象のメッセージ型（nio のクラス → m.room.message の msgtype）
MESSAGE_TYPES = {
    RoomMessageText: "m.text",
    RoomMessageNotice: "m.notice",
    RoomMessageEmote: "m.emote",
}


class RoomSession:
    def __init__(self, room_id: str, call: CallSession,
                 created_ts: int | None = None):
        self.room_id = room_id
        self.call = call
        self.queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.worker: asyncio.Task | None = None
        self.created_ts = created_ts or int(time.time() * 1000)
        self.refresh_count = 1


class BotApp:
    def __init__(self, cfg: Config, log: Any = None, store: Store | None = None,
                 voicevox: VoicevoxClient | None = None, dry_run: bool = False,
                 http: httpx.AsyncClient | None = None):
        self.cfg = cfg
        self.log = log
        self.dry_run = dry_run
        self.store = store or Store(cfg.db_path, default_speaker=cfg.tts.default_speaker)
        self.tts = voicevox or VoicevoxClient(cfg.voicevox, log=log)
        self.http = http
        self.client: nio.AsyncClient | None = None
        self.sessions: dict[str, RoomSession] = {}
        self.since: str | None = None
        self.call_id = ""
        self.session_id = f"ttbot-{int(time.time())}"
        self._refresh_task: asyncio.Task | None = None
        self._stopping = asyncio.Event()

    # --- 起動・停止 ---
    async def start(self) -> None:
        await self.tts.start(wait_seconds=min(self.cfg.voicevox.timeout, 60.0))
        if self.http is None:
            self.http = httpx.AsyncClient(timeout=30.0)
        self.client = await self._login()
        first = await self.client.sync(timeout=10000)
        if isinstance(first, nio.SyncError):
            raise RuntimeError(f"sync できない: {first.message}")
        if not self.dry_run:
            await self._rejoin_stored_rooms()
            self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def _login(self) -> nio.AsyncClient:
        cfg = self.cfg.matrix
        store_path = self.cfg.db_path.parent / "nio"
        store_path.mkdir(parents=True, exist_ok=True)
        crypto = crypto_available()
        client = nio.AsyncClient(
            cfg.homeserver,
            cfg.user_id,
            device_id=cfg.device_id,
            store_path=str(store_path),
            config=nio.AsyncClientConfig(
                encryption_enabled=crypto, store_sync_tokens=True
            ),
        )
        client.user_id = cfg.user_id
        if cfg.access_token:
            client.access_token = cfg.access_token
        else:
            resp = await client.login(cfg.password, device_name="ttbot")
            if isinstance(resp, nio.LoginError):
                raise RuntimeError(f"ログインできない: {resp.message}")
            client.user_id = cfg.user_id
        if crypto:
            try:
                client.load_store()
            except Exception as exc:  # pragma: no cover - 壊れた store は作り直せない
                if self.log:
                    self.log.warning("crypto.store_failed", error=str(exc))
        if self.log:
            self.log.info("matrix.login", user_id=cfg.user_id, device_id=cfg.device_id,
                          encryption=bool(client.olm))
            if not client.olm:
                self.log.warning("crypto.disabled", hint="暗号化された部屋では本文を読めない")
        return client

    async def stop(self) -> None:
        self._stopping.set()
        if self._refresh_task:
            self._refresh_task.cancel()
        for session in list(self.sessions.values()):
            await self._shutdown_session(session)
        if self.client is not None:
            await self.client.close()
        if self.http is not None:
            await self.http.aclose()
        await self.tts.close()
        self.store.close()

    async def run_forever(self) -> None:
        backoff = 1.0
        while not self._stopping.is_set():
            try:
                resp = await self.client.sync(timeout=30000, since=self.since)
                backoff = 1.0
            except (nio.SyncError, httpx.HTTPError, OSError) as exc:
                if self.log:
                    self.log.warning("matrix.sync_failed", error=str(exc))
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            if isinstance(resp, nio.SyncError):
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            self.since = resp.next_batch
            await self.handle_sync(resp)

    # --- sync の処理 ---
    async def handle_sync(self, resp: nio.SyncResponse) -> None:
        if self.log:
            self.log.debug("sync.received", next_batch=getattr(resp, "next_batch", None),
                           to_device=len(getattr(resp, "to_device_events", None) or []))
        for event in getattr(resp, "to_device_events", None) or []:
            if self.log and str(getattr(event, "type", "")).startswith(e2ee.EVENT_PREFIX):
                keys = e2ee.parse_content(getattr(event, "content", {}) or {})
                self.log.info("e2ee.keys_received", devices=list(keys))
        rooms = getattr(resp, "rooms", None)
        for room_id, info in ((getattr(rooms, "join", None) or {}) if rooms else {}).items():
            timeline = getattr(info, "timeline", None)
            for event in (getattr(timeline, "events", None) or []):
                if self.log:
                    self.log.debug("room.event", room_id=room_id,
                                   type=getattr(event, "type", type(event).__name__))
                await self.handle_event(room_id, event)

    async def handle_event(self, room_id: str, event: Any) -> None:
        for cls, msgtype in MESSAGE_TYPES.items():
            if isinstance(event, cls):
                await self.handle_message(room_id, getattr(event, "sender", "") or "",
                                          getattr(event, "body", "") or "", msgtype)
                return
        if self.log and str(getattr(event, "type", "")) == "m.room.encrypted":
            self.log.warning("room.encrypted_event", room_id=room_id,
                             hint="nio の E2EE（matrix-nio[e2e]）が無いと本文を読めない")

    async def handle_message(self, room_id: str, sender: str, body: str,
                             msgtype: str = "m.text") -> None:
        # 自分の発言は最初に捨てる（返事が返事を呼ぶ無限ループを防ぐ）
        if sender == self.cfg.matrix.user_id:
            return
        prefix = self.cfg.matrix.command_prefix
        if body.strip().startswith(prefix):
            if self.log:
                self.log.info("command.received", room_id=room_id, sender=sender,
                              body=body.strip()[:80])
            await self.handle_command(room_id, sender, body)
            return
        if room_id not in self.sessions:
            return
        if self.store.room_paused(room_id) or not self.store.user_enabled(sender):
            return
        if not text.should_read(body, own_user_id=self.cfg.matrix.user_id,
                               prefix=prefix, sender=sender, msgtype=msgtype,
                               max_chars=self.cfg.tts.max_chars):
            return
        self.sessions[room_id].queue.put_nowait(
            (sender, text.clean(body, self.cfg.tts.max_chars))
        )

    # --- コマンド ---
    async def handle_command(self, room_id: str, sender: str, body: str) -> None:
        try:
            cmd = commands.parse(body, self.cfg.matrix.command_prefix)
        except commands.CommandError as exc:
            await self.reply(room_id, str(exc))
            return
        if cmd is None:
            return
        if self.dry_run:
            if self.log:
                self.log.info("command.dry_run", room_id=room_id, sender=sender,
                              command=cmd.name, args=list(cmd.args))
            return
        try:
            await self._dispatch(room_id, sender, cmd)
        except (commands.CommandError, VoicevoxError, sfu.SfuError, e2ee.E2eeError,
                CallError, RuntimeError) as exc:
            await self.reply(room_id, f"できなかった: {exc}")

    async def _dispatch(self, room_id: str, sender: str, cmd: commands.Command) -> None:
        if cmd.name in ("help",):
            topic = cmd.args[0] if cmd.args else None
            await self.reply(room_id, commands.help_text(
                self.cfg.matrix.command_prefix, topic))
        elif cmd.name == "join":
            await self.reply(room_id, await self.join_room(room_id))
        elif cmd.name == "leave":
            await self.reply(room_id, await self.leave_room(room_id))
        elif cmd.name == "voice":
            spec = commands.parse_speaker(cmd.args[0] if cmd.args else "")
            speaker = await self.tts.resolve_speaker(spec)
            voice = self.store.set_voice(sender, speaker=speaker)
            await self.reply(room_id, f"声を {voice.speaker} にした")
        elif cmd.name == "param":
            params = commands.parse_assignments(cmd.args)
            voice = self.store.set_voice(sender, params=params)
            await self.reply(room_id, f"設定: {_fmt_voice(voice)}")
        elif cmd.name == "show":
            await self.reply(room_id, _fmt_voice(self.store.get_voice(sender)))
        elif cmd.name == "on":
            self.store.set_user_enabled(sender, True)
            await self.reply(room_id, "自分の発言を読むようにした")
        elif cmd.name == "off":
            self.store.set_user_enabled(sender, False)
            await self.reply(room_id, "自分の発言は読まないようにした")
        elif cmd.name == "say":
            if not cmd.args:
                raise commands.CommandError("読む文を書いて")
            if room_id not in self.sessions:
                raise commands.CommandError("先に !tts join して")
            self.sessions[room_id].queue.put_nowait((sender, " ".join(cmd.args)))
        elif cmd.name == "status":
            await self.reply(room_id, self._status())

    def _status(self) -> str:
        if not self.sessions:
            return "いまはどの通話にも入ってない"
        lines = []
        for room_id, session in self.sessions.items():
            state = "入ってる" if session.call.connected else "切断済み"
            lines.append(f"{room_id}: {state}（キュー {session.queue.qsize()}）")
        return "\n".join(lines)

    # --- 通話セッション ---
    async def join_room(self, room_id: str) -> str:
        if room_id in self.sessions:
            return "もう入ってる"
        sfu_cfg = await sfu.resolve_sfu(self.http, self.cfg.matrix, room_id)
        encrypted = await self._is_room_encrypted(room_id)
        key = e2ee.new_key() if encrypted else None

        identity = sfu.jwt_identity(sfu_cfg.token)
        expected = matrixrtc.membership_id(self.cfg.matrix.user_id,
                                           self.cfg.matrix.device_id)
        if self.log:
            self.log.info("sfu.token", identity=identity, expected=expected)
        if identity and identity != expected and self.log:
            self.log.warning("sfu.identity_mismatch", identity=identity,
                             expected=expected,
                             hint="SFU が device を認識していない。membershipID を identity に合わせる")
        identity = identity or expected

        # 先に SFU に繋いでから参加を表明する（見つかった時点で音が出せるように）
        call = CallSession(room_id, sfu_cfg, key, identity=identity, log=self.log)
        await call.connect()

        member = matrixrtc.build_call_member(
            user_id=self.cfg.matrix.user_id,
            device_id=self.cfg.matrix.device_id,
            session_id=self.session_id,
            livekit_service_url=sfu_cfg.service_url or sfu_cfg.url,
            livekit_alias=room_id,
            call_id=self.call_id,
            membership_override=identity,
        )
        style = self.store.get_kv(f"state_key_style:{room_id}") or "rtc"
        try:
            style = await matrixrtc.put_member(self.client, room_id, member,
                                               self.cfg.matrix.user_id,
                                               self.cfg.matrix.device_id,
                                               style=style, call_id=self.call_id)
        except RuntimeError:
            await call.close()
            raise
        self.store.set_kv(f"state_key_style:{room_id}", style)
        self._drop_old_state_keys(room_id, style)

        session = RoomSession(room_id, call)
        session.worker = asyncio.create_task(self._speak_worker(session))
        self.sessions[room_id] = session
        self.store.join_room(room_id)
        if key is not None:
            await self._send_keys(room_id, key, identity)
        return "通話に入った。この部屋のテキストを読むね"

    async def _is_room_encrypted(self, room_id: str) -> bool:
        room = (self.client.rooms or {}).get(room_id) if self.client else None
        if room is not None:
            return bool(getattr(room, "encrypted", False))
        try:
            resp = await self.client.room_get_state_event(room_id, "m.room.encryption")
        except Exception:  # pragma: no cover - 取れないときは平文扱い
            return False
        return not type(resp).__name__.endswith("Error")

    def _drop_old_state_keys(self, room_id: str, keep: str) -> None:
        """前の流儀で書いた古い call.member を消す（残ると幽霊参加者になる）。"""
        for old in matrixrtc.STATE_KEY_STYLES:
            if old == keep:
                continue
            task = self.client.room_put_state(
                room_id,
                matrixrtc.CALL_MEMBER_TYPE,
                {},
                state_key=matrixrtc.member_state_key(
                    self.cfg.matrix.user_id, self.cfg.matrix.device_id, old,
                    self.call_id),
            )
            asyncio.create_task(self._ignore(task))

    async def _ignore(self, awaitable: Any) -> None:
        try:
            await awaitable
        except Exception:  # pragma: no cover - 掃除は失敗してよい
            pass

    async def leave_room(self, room_id: str) -> str:
        session = self.sessions.pop(room_id, None)
        style = self.store.get_kv(f"state_key_style:{room_id}") or "rtc"
        await matrixrtc.remove_member(self.client, room_id,
                                      self.cfg.matrix.user_id, self.cfg.matrix.device_id,
                                      style=style, call_id=self.call_id)
        self.store.leave_room(room_id)
        if session is None:
            return "抜けた（入ってなかった）"
        await self._shutdown_session(session)
        return "通話から抜けた"

    async def _shutdown_session(self, session: RoomSession) -> None:
        if session.worker:
            session.worker.cancel()
        try:
            await session.call.close()
        except Exception:  # pragma: no cover - 切断失敗は無視
            pass

    async def _send_keys(self, room_id: str, key: bytes, membership: str) -> None:
        resp = await self.client.joined_members(room_id)
        members = getattr(resp, "members", None) or []
        user_ids = [m.user_id for m in members if m.user_id != self.cfg.matrix.user_id]
        if not user_ids:
            return
        content = e2ee.build_content(room_id, membership, self.cfg.matrix.device_id, key)
        try:
            sent = await e2ee.send_keys(self.client, room_id, user_ids, content)
        except e2ee.E2eeError as exc:
            if self.log:
                self.log.warning("e2ee.keys_failed", room_id=room_id, error=str(exc))
            return
        if self.log:
            self.log.info("e2ee.keys_sent", room_id=room_id, devices=sent)

    async def _speak_worker(self, session: RoomSession) -> None:
        while True:
            sender, body = await session.queue.get()
            try:
                voice = _to_voice(self.store.get_voice(sender))
                pcm, _ = await self.tts.synthesize(body, voice)
                await session.call.speak(pcm)
            except (VoicevoxError, CallError, asyncio.CancelledError) as exc:
                if isinstance(exc, asyncio.CancelledError):
                    raise
                if self.log:
                    self.log.warning("speak.failed", room_id=session.room_id,
                                     error=str(exc))
            except Exception as exc:  # pragma: no cover - 未知の失敗で止まらない
                if self.log:
                    self.log.warning("speak.unexpected", room_id=session.room_id,
                                     error=str(exc))
            finally:
                session.queue.task_done()

    async def _rejoin_stored_rooms(self) -> None:
        for row in self.store.list_rooms():
            room_id = row["room_id"]
            try:
                await self.join_room(room_id)
                if self.log:
                    self.log.info("room.rejoined", room_id=room_id)
            except Exception as exc:
                if self.log:
                    self.log.warning("room.rejoin_failed", room_id=room_id, error=str(exc))

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(MEMBER_REFRESH_SEC)
            for room_id, session in list(self.sessions.items()):
                try:
                    member = matrixrtc.build_call_member(
                        user_id=self.cfg.matrix.user_id,
                        device_id=self.cfg.matrix.device_id,
                        session_id=self.session_id,
                        livekit_service_url=session.call.sfu.service_url or session.call.sfu.url,
                        livekit_alias=room_id,
                        call_id=self.call_id,
                        expires_ms=matrixrtc.MEMBER_TTL_MS * session.refresh_count,
                        created_ts=session.created_ts,
                    )
                    style = self.store.get_kv(f"state_key_style:{room_id}") or "rtc"
                    style = await matrixrtc.put_member(self.client, room_id, member,
                                                       self.cfg.matrix.user_id,
                                                       self.cfg.matrix.device_id,
                                                       style=style,
                                                       call_id=self.call_id)
                    self.store.set_kv(f"state_key_style:{room_id}", style)
                    session.refresh_count += 1
                except Exception as exc:  # pragma: no cover
                    if self.log:
                        self.log.warning("member.refresh_failed", room_id=room_id,
                                         error=str(exc))

    async def reply(self, room_id: str, body: str) -> None:
        try:
            resp = await self.client.room_send(
                room_id, "m.room.message", {"msgtype": "m.text", "body": body},
                ignore_unverified_devices=True,
            )
        except Exception as exc:  # pragma: no cover - 送信失敗で止まらない
            if self.log:
                self.log.warning("reply.failed", room_id=room_id, error=str(exc))
            return
        if type(resp).__name__.endswith("Error") and self.log:
            self.log.warning("reply.failed", room_id=room_id,
                             error=getattr(resp, "message", str(resp)))


def crypto_available() -> bool:
    """暗号化（matrix-nio[e2e]）が使えるか。無くても平文の部屋なら動く。"""
    try:
        import vodozemac  # noqa: F401
    except ImportError:
        return False
    return True


def _to_voice(voice) -> Voice:
    return Voice(speaker=voice.speaker, style=voice.style, params=dict(voice.params))


def _fmt_voice(voice) -> str:
    params = " ".join(f"{k}={v}" for k, v in sorted((voice.params or {}).items()))
    return f"speaker={voice.speaker} {params}".strip()
