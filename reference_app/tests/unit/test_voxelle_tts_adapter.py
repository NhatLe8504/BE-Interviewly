import pytest
from app.infrastructure.tts.voxelle_tts_adapter import VoxelleTTSAdapter, VOXELLE_VOICES


def test_voxelle_voices_catalog():
    adapter = VoxelleTTSAdapter()
    assert adapter.is_voxelle_voice("voxelle:quangminh") is True
    assert adapter.is_voxelle_voice("voxelle:baotrang") is True
    assert adapter.is_voxelle_voice("vi-VN-HoaiMyNeural") is False
    assert adapter.resolve_voice_id("voxelle:quangminh") == "quangminh"
    assert adapter.resolve_voice_id("voxelle:baotrang") == "baotrang"
