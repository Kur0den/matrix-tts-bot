"""VOICEVOX ENGINE を http / docker のどちらでも扱えるようにする。"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

import httpx
import numpy as np

from . import audio
from .config import VoicevoxConfig


class VoicevoxError(RuntimeError):
    """VOICEVOX に繋がらない・返事がおかしい。"""


@dataclass
class Voice:
    speaker: int
    style: str | None = None
    params: dict[str, float] | None = None


class DockerEngine:
    """`docker run` で VOICEVOX ENGINE を起こして面倒を見る。"""

    def __init__(self, cfg: VoicevoxConfig, log=None):
        self.cfg = cfg
        self.log = log
        self.started_here = False

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.cfg.docker_port}"

    def _docker(self, *args: str, check: bool = False) -> subprocess.CompletedProcess:
        if shutil.which("docker") is None:
            raise VoicevoxError(
                "docker コマンドが見つからない。voicevox.mode = \"http\" にして、"
                "動いている VOICEVOX の URL を voicevox.url に書いて"
            )
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, check=check
        )

    async def ensure(self) -> str:
        info = self._docker("info")
        if info.returncode != 0:
            raise VoicevoxError(
                "docker デーモンに繋がらない（このコンテナは dockerd 無し）。"
                "自宅ホストで動かすか、voicevox.mode = \"http\" にして"
            )
        inspected = self._docker("inspect", "-f", "{{.State.Running}}", self.cfg.docker_name)
        if inspected.returncode == 0 and inspected.stdout.strip() == "true":
            if self.log:
                self.log.info("voicevox.container_reused", name=self.cfg.docker_name)
            return self.url
        if inspected.returncode == 0:
            self._docker("start", self.cfg.docker_name)
            self.started_here = True
        else:
            run = self._docker(
                "run", "-d", "--rm",
                "--name", self.cfg.docker_name,
                "-p", f"{self.cfg.docker_port}:50021",
                self.cfg.docker_image,
            )
            if run.returncode != 0:
                raise VoicevoxError(f"docker run に失敗: {run.stderr.strip()}")
            self.started_here = True
        await self._wait_ready()
        return self.url

    async def _wait_ready(self, timeout: float = 90.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        async with httpx.AsyncClient(timeout=5.0) as client:
            while asyncio.get_running_loop().time() < deadline:
                try:
                    resp = await client.get(f"{self.url}/version")
                    if resp.status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1.0)
        raise VoicevoxError("VOICEVOX ENGINE が起動しなかった（90秒待った）")

    async def stop(self) -> None:
        if not self.started_here:
            return
        self._docker("stop", self.cfg.docker_name)
        self.started_here = False


class VoicevoxClient:
    def __init__(self, cfg: VoicevoxConfig, log=None):
        self.cfg = cfg
        self.log = log
        self.docker = DockerEngine(cfg, log=log) if cfg.mode == "docker" else None
        self._client: httpx.AsyncClient | None = None
        self._url = cfg.url
        self._speakers_cache: list[dict[str, Any]] | None = None

    @property
    def url(self) -> str:
        return self._url

    async def start(self, wait_seconds: float = 0.0) -> None:
        if self.docker is not None:
            self._url = await self.docker.ensure()
        self._client = httpx.AsyncClient(base_url=self._url.rstrip("/"),
                                         timeout=self.cfg.timeout)
        if wait_seconds > 0:
            await self._wait_ready(wait_seconds)

    async def _wait_ready(self, wait_seconds: float) -> None:
        """エンジンが立ち上がるまで少し待つ（compose で先に起動する場合用）。"""
        deadline = asyncio.get_running_loop().time() + wait_seconds
        while asyncio.get_running_loop().time() < deadline:
            try:
                await self.version()
                return
            except (httpx.HTTPError, VoicevoxError):
                await asyncio.sleep(1.0)
        raise VoicevoxError(f"VOICEVOX に繋がらない（{self._url}・{wait_seconds:.0f}秒待った）")

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None
        if self.docker is not None:
            await self.docker.stop()

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            raise VoicevoxError("VoicevoxClient.start() を先に呼んで")
        return self._client

    async def version(self) -> str:
        resp = await self._http().get("/version")
        if resp.status_code != 200:
            raise VoicevoxError(f"/version が {resp.status_code}")
        return resp.text.strip().strip('"')

    async def speakers(self) -> list[dict[str, Any]]:
        if self._speakers_cache is None:
            resp = await self._http().get("/speakers")
            if resp.status_code != 200:
                raise VoicevoxError(f"/speakers が {resp.status_code}")
            self._speakers_cache = resp.json()
        return self._speakers_cache

    async def resolve_speaker(self, spec: int | str) -> int:
        if isinstance(spec, int):
            return spec
        needle = spec.strip().lower()
        for speaker in await self.speakers():
            name = str(speaker.get("name", "")).lower()
            if name == needle:
                styles = speaker.get("styles") or []
                if not styles:
                    continue
                return int(styles[0]["id"])
            for style in speaker.get("styles") or []:
                if str(style.get("name", "")).lower() == needle:
                    return int(style["id"])
        raise VoicevoxError(f"話者が見つからない: {spec}")

    async def synthesize(self, text: str, voice: Voice | None = None) -> tuple[np.ndarray, int]:
        query = await self._query(text, voice)
        synth = await self._http().post(
            "/synthesis", params={"speaker": (voice or Voice(speaker=0)).speaker}, json=query
        )
        if synth.status_code != 200:
            raise VoicevoxError(f"/synthesis が {synth.status_code}")
        pcm, rate = audio.decode_wav(synth.content)
        return audio.to_48k(pcm, rate), audio.LIVEKIT_RATE

    async def stream(self, text: str, voice: Voice | None = None):
        """届いたぶんから順に PCM を返す（/streaming_synthesis）。

        エンジンが対応していなければ、丸ごと合成したものを1回だけ返す。
        """
        voice = voice or Voice(speaker=0)
        query = await self._query(text, voice)
        reader = audio.StreamingWavReader()
        async with self._http().stream(
            "POST", "/streaming_synthesis",
            params={"speaker": voice.speaker}, json=query,
        ) as resp:
            if resp.status_code in (404, 405):
                await resp.aclose()
                pcm, _ = await self.synthesize(text, voice)
                yield pcm
                return
            if resp.status_code != 200:
                raise VoicevoxError(f"/streaming_synthesis が {resp.status_code}")
            async for chunk in resp.aiter_bytes():
                for part in reader.feed(chunk):
                    if reader.rate != audio.LIVEKIT_RATE:
                        # 小分けのリサンプルは継ぎ目でノイズになる。まとめて作り直す
                        pcm, _ = await self.synthesize(text, voice)
                        yield pcm
                        return
                    yield part

    async def _query(self, text: str, voice: Voice | None) -> dict:
        voice = voice or Voice(speaker=0)
        resp = await self._http().post(
            "/audio_query", params={"text": text, "speaker": voice.speaker}
        )
        if resp.status_code != 200:
            raise VoicevoxError(f"/audio_query が {resp.status_code}")
        query = resp.json()
        params = voice.params or {}
        query.update({
            "speedScale": float(params.get("speed", 1.0)),
            "pitchScale": float(params.get("pitch", 0.0)),
            "intonationScale": float(params.get("intonation", 1.0)),
            "volumeScale": float(params.get("volume", 1.0)),
            "outputSamplingRate": audio.LIVEKIT_RATE,
            "outputStereo": False,
        })
        return query
