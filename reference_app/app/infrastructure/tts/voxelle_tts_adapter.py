from __future__ import annotations

import logging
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
        timeout_seconds: float = 15.0,
    ) -> None:
        self.base_url = (base_url or "http://127.0.0.1:8090").rstrip("/")
        self.fallback = fallback or EdgeTTSAdapter()
        self.timeout = timeout_seconds
        self._cache: dict[tuple[str, str], bytes] = {}

    async def check_health(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.get(f"{self.base_url}/health")
                return response.is_success and response.json().get("ready") is True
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
        cache_key = (cleaned, voice_id)

        # Kiểm tra in-memory cache
        if cache_key in self._cache:
            yield self._cache[cache_key]
            return

        # Gọi tới Local Voxelle TTS service
        url = f"{self.base_url}/synthesize"
        payload = {
            "text": cleaned,
            "voice": voice_id,
            "format": "mp3",
        }

        chunks_collected: list[bytes] = []
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                async with client.stream("POST", url, json=payload) as response:
                    if response.status_code != 200:
                        err_body = await response.aread()
                        logger.warning(
                            "Voxelle TTS trả về status %d: %s. Chuyển fallback sang EdgeTTS.",
                            response.status_code,
                            err_body[:200],
                        )
                        yield TTSFallbackNotice("backup")
                        async for chunk in self.fallback.synthesize_stream(
                            cleaned, voice="vi-VN-HoaiMyNeural", pitch=pitch,
                        ):
                            yield chunk
                        return

                    async for raw_chunk in response.aiter_bytes():
                        if raw_chunk:
                            chunks_collected.append(raw_chunk)
                            yield raw_chunk

            if chunks_collected:
                full_audio = b"".join(chunks_collected)
                if len(self._cache) > 200:
                    self._cache.clear()
                self._cache[cache_key] = full_audio
            else:
                yield TTSFallbackNotice("backup")
                async for chunk in self.fallback.synthesize_stream(
                    cleaned, voice="vi-VN-HoaiMyNeural", pitch=pitch,
                ):
                    yield chunk

        except Exception as exc:
            logger.warning("Không kết nối được Voxelle TTS (%s). Chuyển fallback sang EdgeTTS.", exc)
            yield TTSFallbackNotice("backup")
            async for chunk in self.fallback.synthesize_stream(
                cleaned, voice="vi-VN-HoaiMyNeural", pitch=pitch,
            ):
                yield chunk
