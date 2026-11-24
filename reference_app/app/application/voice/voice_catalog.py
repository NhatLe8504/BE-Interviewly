from __future__ import annotations

from typing import Any

# Default Edge TTS Voices (Included in Free tier, organized by language - Native, High Quality)
DEFAULT_EDGE_VOICES = [
    # Tiếng Việt (VI)
    {
        "id": "vi-VN-HoaiMyNeural",
        "name": "Hoài My (Nữ - Tiếng Việt Chuẩn)",
        "provider": "edge",
        "language": "vi",
        "gender": "female",
        "description": "Giọng nữ miền Bắc tự nhiên, truyền cảm, phát âm tiếng Việt chuẩn xác",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "vi-VN-NamMinhNeural",
        "name": "Nam Minh (Nam - Tiếng Việt Chuẩn)",
        "provider": "edge",
        "language": "vi",
        "gender": "male",
        "description": "Giọng nam miền Bắc lịch thiệp, đĩnh đạc, rõ ràng, phong thái chuyên gia",
        "is_default": False,
        "is_premium": False,
    },
    # English (EN)
    {
        "id": "en-US-JennyNeural",
        "name": "Jenny (Female - English)",
        "provider": "edge",
        "language": "en",
        "gender": "female",
        "description": "Natural, clear professional American English voice",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "en-US-GuyNeural",
        "name": "Guy (Male - English)",
        "provider": "edge",
        "language": "en",
        "gender": "male",
        "description": "Confident, friendly corporate English voice",
        "is_default": False,
        "is_premium": False,
    },
    # 中文 (ZH)
    {
        "id": "zh-CN-XiaoxiaoNeural",
        "name": "Xiaoxiao (Nữ - 中文)",
        "provider": "edge",
        "language": "zh",
        "gender": "female",
        "description": "Giọng nữ tiếng Trung phổ thông tiêu chuẩn, tự nhiên",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "zh-CN-YunxiNeural",
        "name": "Yunxi (Nam - 中文)",
        "provider": "edge",
        "language": "zh",
        "gender": "male",
        "description": "Giọng nam tiếng Trung đĩnh đạc, rõ ràng",
        "is_default": False,
        "is_premium": False,
    },
    # 日本語 (JA)
    {
        "id": "ja-JP-NanamiNeural",
        "name": "Nanami (Nữ - 日本語)",
        "provider": "edge",
        "language": "ja",
        "gender": "female",
        "description": "Giọng nữ tiếng Nhật lịch thiệp, phong thái doanh nghiệp",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "ja-JP-KeitaNeural",
        "name": "Keita (Nam - 日本語)",
        "provider": "edge",
        "language": "ja",
        "gender": "male",
        "description": "Giọng nam tiếng Nhật chuẩn mực, điềm đạm",
        "is_default": False,
        "is_premium": False,
    },
    # 한국어 (KO)
    {
        "id": "ko-KR-SunHiNeural",
        "name": "Sun-Hi (Nữ - 한국어)",
        "provider": "edge",
        "language": "ko",
        "gender": "female",
        "description": "Giọng nữ tiếng Hàn chuẩn mực, rõ ràng",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "ko-KR-InJoonNeural",
        "name": "InJoon (Nam - 한국어)",
        "provider": "edge",
        "language": "ko",
        "gender": "male",
        "description": "Giọng nam tiếng Hàn lịch sự, phong thái công sở",
        "is_default": False,
        "is_premium": False,
    },
    # Français (FR)
    {
        "id": "fr-FR-DeniseNeural",
        "name": "Denise (Nữ - Français)",
        "provider": "edge",
        "language": "fr",
        "gender": "female",
        "description": "Giọng nữ tiếng Pháp thanh lịch, chuyên nghiệp",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "fr-FR-HenriNeural",
        "name": "Henri (Nam - Français)",
        "provider": "edge",
        "language": "fr",
        "gender": "male",
        "description": "Giọng nam tiếng Pháp trang nhã, đĩnh đạc",
        "is_default": False,
        "is_premium": False,
    },
    # Deutsch (DE)
    {
        "id": "de-DE-KatjaNeural",
        "name": "Katja (Nữ - Deutsch)",
        "provider": "edge",
        "language": "de",
        "gender": "female",
        "description": "Giọng nữ tiếng Đức chuẩn xác, bản lĩnh",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "de-DE-ConradNeural",
        "name": "Conrad (Nam - Deutsch)",
        "provider": "edge",
        "language": "de",
        "gender": "male",
        "description": "Giọng nam tiếng Đức chuyên nghiệp",
        "is_default": False,
        "is_premium": False,
    },
    # Español (ES)
    {
        "id": "es-ES-ElviraNeural",
        "name": "Elvira (Nữ - Español)",
        "provider": "edge",
        "language": "es",
        "gender": "female",
        "description": "Giọng nữ tiếng Tây Ban Nha ấm áp, tự tin",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "es-ES-AlvaroNeural",
        "name": "Alvaro (Nam - Español)",
        "provider": "edge",
        "language": "es",
        "gender": "male",
        "description": "Giọng nam tiếng Tây Ban Nha trầm ấm, tự nhiên",
        "is_default": False,
        "is_premium": False,
    },
]

# Premium Voxelle ZeroTTS Voices (Active Local GPU Studio Voices)
PREMIUM_VOXELLE_VOICES: list[dict[str, Any]] = [
    {
        "id": "voxelle:quangminh",
        "name": "Quang Minh (Nam - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "male",
        "description": "Giọng nam miền Bắc tự nhiên, truyền cảm, phong thái cố vấn tuyển dụng cấp cao",
        "is_default": False,
        "is_premium": True,
    },
    {
        "id": "voxelle:baotrang",
        "name": "Bảo Trang (Nữ - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "female",
        "description": "Giọng nữ miền Nam nhẹ nhàng, trong trẻo, biểu cảm tự nhiên chuẩn studio",
        "is_default": False,
        "is_premium": True,
    },
    {
        "id": "voxelle:maichi",
        "name": "Mai Chi (Nữ - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "female",
        "description": "Giọng nữ miền Bắc chuẩn mực, thanh lịch, đĩnh đạc",
        "is_default": False,
        "is_premium": True,
    },
    {
        "id": "voxelle:giahuy",
        "name": "Gia Huy (Nam - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "male",
        "description": "Giọng nam miền Bắc năng động, sắc nét, rõ ràng",
        "is_default": False,
        "is_premium": True,
    },
    {
        "id": "voxelle:huuduc",
        "name": "Hữu Đức (Nam - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "male",
        "description": "Giọng nam ấm áp, chững chạc, phong thái chuyên gia",
        "is_default": False,
        "is_premium": True,
    },
    {
        "id": "voxelle:hamy",
        "name": "Hà My (Nữ - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "female",
        "description": "Giọng nữ trẻ trung, tươi tắn, biểu cảm linh hoạt",
        "is_default": False,
        "is_premium": True,
    },
    {
        "id": "voxelle:kimoanh",
        "name": "Kim Oanh (Nữ - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "female",
        "description": "Giọng nữ dịu dàng, tự nhiên, êm dịu",
        "is_default": False,
        "is_premium": True,
    },
    {
        "id": "voxelle:tiendat",
        "name": "Tiến Đạt (Nam - Studio AI Pro)",
        "provider": "voxelle",
        "language": "vi",
        "gender": "male",
        "description": "Giọng nam trầm ấm, chững chạc, tin cậy",
        "is_default": False,
        "is_premium": True,
    },
]

# STT Providers
STT_ENGINES = [
    {
        "id": "browser_speech",
        "name": "Web Speech API (Trình duyệt)",
        "provider": "browser",
        "description": "Nhận diện giọng nói trực tiếp qua Microphone trình duyệt (Mặc định)",
        "is_default": True,
        "is_premium": False,
    },
    {
        "id": "whisper_pro",
        "name": "Whisper Cloud AI (Đa âm sắc)",
        "provider": "whisper",
        "description": "Bộ nhận diện AI độ chính xác cao, lọc tạp âm và nhận diện chuẩn xác",
        "is_default": False,
        "is_premium": True,
    },
]


def get_voice_catalog_options(
    is_premium_user: bool,
    language: str | None = None,
    vieneu_available: bool = False,
    voxelle_available: bool = True,
) -> dict[str, Any]:
    """
    Returns full voice and STT catalog decorated with lock status.
    Optionally filters or prioritizes voices strictly compatible with the requested language.
    """
    voices: list[dict[str, Any]] = []

    for v in DEFAULT_EDGE_VOICES:
        item = dict(v)
        item["is_locked"] = False
        item["lock_reason"] = None
        voices.append(item)

    if voxelle_available:
        for v in PREMIUM_VOXELLE_VOICES:
            item = dict(v)
            item["is_locked"] = not is_premium_user
            item["lock_reason"] = "Yêu cầu tài khoản Pro để mở khóa giọng đọc Studio AI Pro." if not is_premium_user else None
            voices.append(item)

    if vieneu_available:
        for voice_name in ("Ngọc Lan", "Kim Chi"):
            voices.append({
                "id": f"vieneu:{voice_name}",
                "name": voice_name,
                "provider": "vieneu",
                "language": "vi",
                "gender": "female",
                "description": "VieNeu Cloud v4 - giọng tiếng Việt",
                "is_default": voice_name == "Ngọc Lan",
                "is_premium": False,
                "is_locked": False,
                "lock_reason": None,
            })

    # Lọc nghiêm ngặt: chỉ giữ giọng của ngôn ngữ được chọn HOẶC giọng đa ngôn ngữ (multi)
    if language:
        lang_clean = language.lower().strip()
        voices = [v for v in voices if v.get("language") == lang_clean or v.get("language") == "multi"]

    stt: list[dict[str, Any]] = []
    for s in STT_ENGINES:
        item = dict(s)
        item["is_locked"] = False
        item["lock_reason"] = None
        stt.append(item)

    return {
        "is_premium_user": is_premium_user,
        "voices": voices,
        "stt_engines": stt,
    }
