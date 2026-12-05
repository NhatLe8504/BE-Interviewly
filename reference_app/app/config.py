from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def get_audio_storage_dir() -> Path:
    env_dir = os.environ.get("AUDIO_STORAGE_DIR")
    if env_dir:
        p = Path(env_dir)
        p.mkdir(parents=True, exist_ok=True)
        return p
    for candidate in [
        Path("/srv/storage/audio"),
        Path("/storage/audio"),
        Path(__file__).resolve().parents[2] / "storage" / "audio",
        Path(os.getcwd()) / "storage" / "audio",
    ]:
        if candidate.exists():
            return candidate
    target = Path("/srv/storage/audio")
    try:
        target.mkdir(parents=True, exist_ok=True)
        return target
    except Exception:
        fallback = Path(os.getcwd()) / "storage" / "audio"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def cleanup_stale_audio_files(
    max_age_seconds: int = 86400,
    session_factory=None,
    completed_ttl_seconds: int = 1800,
    orphan_ttl_seconds: int = 3600,
) -> int:
    """
    Sweep and clean expired session audio directories:
    - Never delete active session audio (status == in_progress and age < max_age_seconds).
    - Remove completed, cancelled, or abandoned sessions once retention TTL (completed_ttl_seconds) expires.
    - Remove orphan / non-existent session folders older than orphan_ttl_seconds.
    - Prevent directory traversal and skip symlinks.
    Returns the count of directories cleaned.
    """
    cleaned_count = 0
    try:
        import time
        import shutil
        import logging
        from .infrastructure.persistence.models.enums import SessionStatus

        base_dir = get_audio_storage_dir().resolve()
        if not base_dir.exists():
            return 0

        now = time.time()
        for item in base_dir.iterdir():
            # Skip non-directories and symlinks
            if not item.is_dir() or item.is_symlink():
                continue

            # Path containment verification: reject symlinks and directory traversal
            resolved_item = item.resolve()
            if resolved_item == base_dir or not resolved_item.is_relative_to(base_dir):
                continue

            should_delete = False
            session_name = item.name
            mtime = item.stat().st_mtime
            age = now - mtime

            # 1. Numeric normal session directories
            if session_name.isdigit() and session_factory:
                try:
                    db = session_factory()
                    from .infrastructure.persistence.models.session import InterviewSession as OrmSession
                    sess = db.get(OrmSession, int(session_name))
                    db.close()

                    if sess:
                        # Active interview: never delete during active session
                        if (
                            sess.status == SessionStatus.in_progress
                            or str(sess.status).lower() == "in_progress"
                        ) and sess.completed_at is None:
                            if age >= max_age_seconds:
                                should_delete = True
                            else:
                                should_delete = False
                        elif (
                            sess.status in (SessionStatus.completed, SessionStatus.abandoned)
                            or str(sess.status).lower() in ("completed", "abandoned", "cancelled")
                            or sess.completed_at is not None
                        ):
                            if age >= completed_ttl_seconds:
                                should_delete = True
                    else:
                        # Session row not found in DB (orphan folder)
                        if age >= orphan_ttl_seconds:
                            should_delete = True
                except Exception as exc:
                    logging.getLogger("AudioCleanup").warning(
                        "Error checking session %s during cleanup: %s", session_name, exc
                    )
            # 2. JD Generation Job directories (e.g. jd_abc or UUID)
            elif (session_name.startswith("jd_") or len(session_name) == 36) and session_factory:
                try:
                    db = session_factory()
                    from .infrastructure.persistence.models.jd_interview import JDGenerationJob
                    job_key = session_name
                    job = db.get(JDGenerationJob, job_key)
                    if not job and session_name.startswith("jd_"):
                        job = db.get(JDGenerationJob, session_name[3:])
                    db.close()

                    if job:
                        if str(job.status).upper() in ("COMPLETED", "FAILED"):
                            if age >= completed_ttl_seconds:
                                should_delete = True
                        else:
                            if age >= max_age_seconds:
                                should_delete = True
                    else:
                        if age >= orphan_ttl_seconds:
                            should_delete = True
                except Exception as exc:
                    logging.getLogger("AudioCleanup").warning(
                        "Error checking JD job %s during cleanup: %s", session_name, exc
                    )
            # 3. Fallback: if session_factory is not provided or other orphan folders
            elif age >= (orphan_ttl_seconds if session_factory else max_age_seconds):
                should_delete = True

            if should_delete:
                shutil.rmtree(resolved_item, ignore_errors=True)
                cleaned_count += 1
                logging.getLogger("AudioCleanup").info(
                    "Cleaned up expired audio folder: %s (age=%.1fs)", session_name, age
                )
    except Exception as exc:
        logging.getLogger("AudioCleanup").error("Failed during audio cleanup sweep: %s", exc)

    return cleaned_count

def _load_env_file() -> None:
    for candidate in [
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"),
        os.path.join(os.getcwd(), ".env"),
    ]:
        if os.path.exists(candidate):
            try:
                with open(candidate, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k, v = k.strip(), v.strip()
                            if k:
                                os.environ[k] = v
            except Exception:
                pass


_load_env_file()
from dataclasses import dataclass

API_TITLE = "BE-Interviewly"
API_VERSION = "0.1.0"
API_DESCRIPTION = "BE Interview Coach API."

DEFAULT_DATABASE_URL = (
    "postgresql+psycopg://interviewly:interviewly@localhost:5432/interviewly"
)
DEFAULT_JWT_SECRET = "dev-only-secret-change-me-please-set-JWT_SECRET-32-chars-min"
DEFAULT_JWT_EXPIRES_MINUTES = 1440
DEFAULT_GOOGLE_CLIENT_ID = ""
DEFAULT_GOOGLE_CLIENT_SECRET = ""
DEFAULT_SENDGRID_FROM_EMAIL = "fuji@mg.fuji.io.vn"
DEFAULT_SENDGRID_FROM_NAME = "FUJI"
DEFAULT_REDIS_URL = "redis://localhost:6379/0"
DEFAULT_VNPAY_TMN_CODE = "INTERVIE"
DEFAULT_VNPAY_HASH_SECRET = "SANDBOXSECRETKEY1234567890ABCDEF"
DEFAULT_VNPAY_PAYMENT_URL = "https://sandbox.vnpayment.vn/paymentv2/vpcpay.html"
DEFAULT_VNPAY_RETURN_URL = "http://localhost:3000/subscription/result/success"

# Groq Ultra-Fast LPU Configuration
DEFAULT_GROQ_KEY = "dummy-groq-key-configured-in-env"
DEFAULT_GROQ_MODEL = "qwen/qwen3.8-27b"
DEFAULT_GROQ_BASE_URL = "https://api.groq.com/openai/v1"

# xGate Payment Gateway Config
DEFAULT_XGATE_API_KEY = "xgate_86c34581a1efc75cf97ab04f51eae3845030"
DEFAULT_XGATE_API_URL = "https://api.xgate.vn/api/v1/transactions"
DEFAULT_XGATE_RECEIVER_BANK = "mb"
DEFAULT_XGATE_RECEIVER_ACCOUNT = "9394441571"
DEFAULT_XGATE_RECEIVER_NAME = "LE VAN NHAT"


@dataclass(frozen=True)
class Settings:
    database_url: str = DEFAULT_DATABASE_URL
    jwt_secret: str = DEFAULT_JWT_SECRET
    jwt_expires_minutes: int = DEFAULT_JWT_EXPIRES_MINUTES
    google_client_id: str = DEFAULT_GOOGLE_CLIENT_ID
    google_client_secret: str = DEFAULT_GOOGLE_CLIENT_SECRET
    sendgrid_api_key: str = ""
    sendgrid_from_email: str = DEFAULT_SENDGRID_FROM_EMAIL
    sendgrid_from_name: str = DEFAULT_SENDGRID_FROM_NAME
    openai_api_key: str = ""
    openai_model: str = "qwen/qwen3.8-27b"
    openai_base_url: str = "https://api.groq.com/openai/v1"
    deepseek_api_key: str = ""
    deepseek_model: str = "deepseek-flash"
    deepseek_api_url: str = "https://api.deepseek.com/v1"
    redis_url: str = DEFAULT_REDIS_URL
    cloudinary_cloud_name: str = ""
    cloudinary_api_key: str = ""
    cloudinary_api_secret: str = ""
    cloudinary_url: str = ""
    vnpay_tmn_code: str = DEFAULT_VNPAY_TMN_CODE
    vnpay_hash_secret: str = DEFAULT_VNPAY_HASH_SECRET
    vnpay_payment_url: str = DEFAULT_VNPAY_PAYMENT_URL
    vnpay_return_url: str = DEFAULT_VNPAY_RETURN_URL
    stripe_api_key: str = ""
    stripe_webhook_secret: str = ""
    xgate_api_key: str = DEFAULT_XGATE_API_KEY
    xgate_api_url: str = DEFAULT_XGATE_API_URL
    xgate_receiver_bank: str = DEFAULT_XGATE_RECEIVER_BANK
    xgate_receiver_account: str = DEFAULT_XGATE_RECEIVER_ACCOUNT
    xgate_receiver_name: str = DEFAULT_XGATE_RECEIVER_NAME
    pdf_reports_dir: str = "reports"
    serper_api_key: str = ""
    jev_api_key: str = ""
    jev_api_url: str = "https://api.typesafe.ai/v1/systemone"
    jev_model: str = "jev-latest"
    tts_service_url: str = "http://127.0.0.1:8090"
    vieneu_api_key: str = ""

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.environ.get("DATABASE_URL", DEFAULT_DATABASE_URL),
            jwt_secret=os.environ.get("JWT_SECRET", DEFAULT_JWT_SECRET),
            jwt_expires_minutes=int(
                os.environ.get(
                    "JWT_EXPIRES_MINUTES", str(DEFAULT_JWT_EXPIRES_MINUTES),
                ),
            ),
            google_client_id=os.environ.get(
                "GOOGLE_CLIENT_ID", DEFAULT_GOOGLE_CLIENT_ID,
            ),
            google_client_secret=os.environ.get(
                "GOOGLE_CLIENT_SECRET", DEFAULT_GOOGLE_CLIENT_SECRET,
            ),
            sendgrid_api_key=os.environ.get("SENDGRID_API_KEY", ""),
            sendgrid_from_email=os.environ.get(
                "SENDGRID_FROM_EMAIL", DEFAULT_SENDGRID_FROM_EMAIL,
            ),
            sendgrid_from_name=os.environ.get(
                "SENDGRID_FROM_NAME", DEFAULT_SENDGRID_FROM_NAME,
            ),
            openai_api_key=(
                os.environ.get("GROQ_KEY")
                or os.environ.get("GROQ_API_KEY")
                or DEFAULT_GROQ_KEY
            ),
            openai_model=os.environ.get("GROQ_MODEL", DEFAULT_GROQ_MODEL),
            openai_base_url=os.environ.get("GROQ_BASE_URL", DEFAULT_GROQ_BASE_URL),
            deepseek_api_key=os.environ.get("DEEPSEEK_API_KEY", ""),
            deepseek_model=os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"),
            deepseek_api_url=os.environ.get("DEEPSEEK_API_URL", "https://api.deepseek.com/v1"),
            redis_url=os.environ.get("REDIS_URL", DEFAULT_REDIS_URL),
            cloudinary_cloud_name=os.environ.get("CLOUDINARY_CLOUD_NAME", ""),
            cloudinary_api_key=os.environ.get("CLOUDINARY_API_KEY", ""),
            cloudinary_api_secret=os.environ.get("CLOUDINARY_API_SECRET", ""),
            cloudinary_url=os.environ.get("CLOUDINARY_URL", ""),
            vnpay_tmn_code=os.environ.get(
                "VNPAY_TMN_CODE", DEFAULT_VNPAY_TMN_CODE,
            ),
            vnpay_hash_secret=os.environ.get(
                "VNPAY_HASH_SECRET", DEFAULT_VNPAY_HASH_SECRET,
            ),
            vnpay_payment_url=os.environ.get(
                "VNPAY_PAYMENT_URL", DEFAULT_VNPAY_PAYMENT_URL,
            ),
            vnpay_return_url=os.environ.get(
                "VNPAY_RETURN_URL", DEFAULT_VNPAY_RETURN_URL,
            ),
            stripe_api_key=os.environ.get("STRIPE_API_KEY", ""),
            stripe_webhook_secret=os.environ.get("STRIPE_WEBHOOK_SECRET", ""),
            xgate_api_key=os.environ.get("XGATE_API_KEY", DEFAULT_XGATE_API_KEY),
            xgate_api_url=os.environ.get("XGATE_API_URL", DEFAULT_XGATE_API_URL),
            xgate_receiver_bank=os.environ.get("PAYMENT_QR_BANK_CODE", os.environ.get("XGATE_RECEIVER_BANK", DEFAULT_XGATE_RECEIVER_BANK)),
            xgate_receiver_account=os.environ.get("PAYMENT_QR_ACCOUNT_NUMBER", os.environ.get("XGATE_RECEIVER_ACCOUNT", os.environ.get("XGATE_ACCOUNT", DEFAULT_XGATE_RECEIVER_ACCOUNT))),
            xgate_receiver_name=os.environ.get("PAYMENT_QR_ACCOUNT_NAME", os.environ.get("XGATE_RECEIVER_NAME", DEFAULT_XGATE_RECEIVER_NAME)),
            pdf_reports_dir=os.environ.get("PDF_REPORTS_DIR", "reports"),
            serper_api_key=os.environ.get("SERPER_API_KEY", ""),
            jev_api_key=os.environ.get("JEV_API_KEY", ""),
            jev_api_url=os.environ.get("JEV_API_URL", "https://api.typesafe.ai/v1/systemone"),
            jev_model=os.environ.get("JEV_MODEL", "jev-latest"),
            tts_service_url=os.environ.get("TTS_SERVICE_URL", "http://127.0.0.1:8090"),
            vieneu_api_key=os.environ.get("VIENEU_API_KEY", ""),
        )
