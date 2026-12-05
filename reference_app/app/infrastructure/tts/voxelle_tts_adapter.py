from __future__ import annotations

import asyncio
import logging
import time
from typing import AsyncIterator
import httpx

from ...application.voice.ports import TTSFallbackNotice, TTSPort
from .edge_tts_adapter import EdgeTTSAdapter

logger = logging.getLogger("VoxelleTTSAdapter")

VOXELLE_VOICES = {
    "voxelle:quangminh": "quangminh",
    "voxelle:baotrang": "baotrang",
    "voxelle:maichi": "maichi",
    "voxelle:giahuy": "giahuy",
    "voxelle:huuduc": "huuduc",
    "voxelle:hamy": "hamy",
    "voxelle:kimoanh": "kimoanh",
    "voxelle:tiendat": "tiendat",
}

VOXELLE_MALE_VOICES = {"quangminh", "giahuy", "huuduc", "tiendat"}


class VoxelleTTSAdapter(TTSPort):
    """
    Adapter kết nối tới Voxelle TTS Service chạy trực tiếp (Local GPU/CPU hoặc qua Tailscale).
    Hỗ trợ 8 giọng đọc tiếng Việt Studio Pro, sinh âm thanh thời gian thực.
    Tự động fallback về EdgeTTS nếu service local không khả dụng hoặc quá thời gian chờ.
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8090",
        fallback: TTSPort | None = None,
        timeout_seconds: float = 12.0,
        connect_timeout_seconds: float = 2.0,
        circuit_cooldown_seconds: float = 45.0,
    ) -> None:
        self.base_url = (base_url or "http://127.0.0.1:8090").rstrip("/")
        self.fallback = fallback or EdgeTTSAdapter()
        self.timeout = httpx.Timeout(
            connect=connect_timeout_seconds,
            read=timeout_seconds,
            write=5.0,
            pool=connect_timeout_seconds,
        )
        self.circuit_cooldown_seconds = circuit_cooldown_seconds
        self._circuit_open_until: float = 0.0
        self._cache: dict[tuple[str, str], bytes] = {}

    def _is_circuit_open(self) -> bool:
        return time.monotonic() < self._circuit_open_until

    def _trip_circuit(self, reason: str) -> None:
        self._circuit_open_until = time.monotonic() + self.circuit_cooldown_seconds
        logger.warning(
            "Voxelle TTS circuit opened for %.0fs (%s). Switching to EdgeTTS immediately.",
            self.circuit_cooldown_seconds,
            reason,
        )

    async def check_health(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(connect=2.0, read=3.0, write=2.0, pool=2.0)) as client:
                response = await client.get(f"{self.base_url}/health")
                ok = response.is_success and response.json().get("ready") is True
                if ok:
                    self._circuit_open_until = 0.0
                return ok
        except (httpx.HTTPError, ValueError, AttributeError):
            return False

    def is_voxelle_voice(self, voice: str) -> bool:
        if not voice:
            return False
        clean = voice.lower().strip()
        return clean in VOXELLE_VOICES or clean.startswith("voxelle:")

    def resolve_voice_id(self, voice: str) -> str:
        clean = voice.lower().strip()
        if clean in VOXELLE_VOICES:
            return VOXELLE_VOICES[clean]
        if clean.startswith("voxelle:"):
            return clean.replace("voxelle:", "")
        return clean

    def resolve_fallback_edge_voice(self, voice: str) -> str:
        voice_id = self.resolve_voice_id(voice)
        return "vi-VN-NamMinhNeural" if voice_id in VOXELLE_MALE_VOICES else "vi-VN-HoaiMyNeural"

    async def synthesize_stream(
        self, text: str, voice: str = "voxelle:quangminh", pitch: str = "+0Hz",
    ) -> AsyncIterator[bytes | TTSFallbackNotice]:
        cleaned = text.strip()
        if not cleaned:
            return

        is_voxelle = self.is_voxelle_voice(voice)

        # Nếu không phải giọng Voxelle, chuyển thẳng cho fallback (EdgeTTS)
        if not is_voxelle:
            async for chunk in self.fallback.synthesize_stream(cleaned, voice=voice, pitch=pitch):
                yield chunk
            return

        voice_id = self.resolve_voice_id(voice)
        fallback_voice = self.resolve_fallback_edge_voice(voice)
        cache_key = (cleaned, voice_id)

        # Kiểm tra in-memory cache
        if cache_key in self._cache:
            yield self._cache[cache_key]
            return

        # Circuit breaker: nếu node Tailscale vừa timeout/offline, nhảy thẳng sang EdgeTTS (0ms)
        if self._is_circuit_open():
            yield TTSFallbackNotice("backup")
            async for chunk in self.fallback.synthesize_stream(
                cleaned, voice=fallback_voice, pitch=pitch,
            ):
                yield chunk
            return

        # Gọi tới Local Voxelle TTS service (không retry nếu ConnectTimeout/ConnectError để tránh treo)
        url = f"{self.base_url}/synthesize"
        payload = {
            "text": cleaned,
            "voice": voice_id,
            "format": "mp3",
        }

        last_reason = ""
        for attempt in range(2):
            chunks_collected: list[bytes] = []
            yielded_any = False
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    async with client.stream("POST", url, json=payload) as response:
                        if response.status_code != 200:
                            err_body = await response.aread()
                            last_reason = f"status {response.status_code}: {err_body[:200]!r}"
                            if attempt == 0 and response.status_code >= 500:
                                await asyncio.sleep(0.15)
                                continue
                            logger.warning(
                                "Voxelle TTS trả về %s. Chuyển fallback sang EdgeTTS (%s).",
                                last_reason,
                                fallback_voice,
                            )
                            break

                        async for raw_chunk in response.aiter_bytes():
                            if raw_chunk:
                                chunks_collected.append(raw_chunk)
                                yielded_any = True
                                yield raw_chunk

                if chunks_collected:
                    self._circuit_open_until = 0.0
                    full_audio = b"".join(chunks_collected)
                    if len(self._cache) > 200:
                        self._cache.clear()
                    self._cache[cache_key] = full_audio
                    return

                last_reason = "empty audio response"
                if attempt == 0:
                    await asyncio.sleep(0.15)
                    continue
            except (httpx.ConnectTimeout, httpx.ConnectError) as exc:
                self._trip_circuit(str(exc))
                break
            except Exception as exc:
                last_reason = str(exc)
                if yielded_any:
                    raise
                if attempt == 0:
                    await asyncio.sleep(0.15)
                    continue
                self._trip_circuit(last_reason)

        yield TTSFallbackNotice("backup")
        async for chunk in self.fallback.synthesize_stream(
            cleaned, voice=fallback_voice, pitch=pitch,
        ):
            yield chunk
