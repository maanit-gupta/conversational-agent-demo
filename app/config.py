"""Settings, read once from the environment and the repo's .env file.

Real environment variables win over .env. Model IDs and paths were checked
against the vendors' docs; see SPEC.md section 10.
"""

import os
import secrets
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def is_offline(offline_flag: str, sarvam_key: str) -> bool:
    """Offline when asked for, or when there is no Sarvam key to use."""
    return offline_flag.strip().lower() in {"1", "true", "yes", "on"} or not sarvam_key


GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "").strip()
SARVAM_API_KEY = os.environ.get("SARVAM_API_KEY", "").strip()
SARVAM_WEBHOOK_SECRET = os.environ.get("SARVAM_WEBHOOK_SECRET", "").strip()

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = "openai/gpt-oss-120b"
GROQ_FALLBACK_MODEL = "openai/gpt-oss-20b"  # used for the one retry

SARVAM_STT_URL = "https://api.sarvam.ai/speech-to-text"
SARVAM_STT_MODEL = "saaras:v4"
SARVAM_CHAT_URL = "https://api.sarvam.ai/v2/chat/completions"
SARVAM_CHAT_MODEL = "sarvam-105b-conversations"  # same price as sarvam-105b, never reasons
SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
SARVAM_TTS_MODEL = "bulbul:v4-flash"

# Signs the session snapshots the browser carries. Unset, each server process makes its own
# (fine on a laptop; on Vercel set it, or a conversation can't move between instances).
SESSION_SECRET = os.environ.get("SESSION_SECRET", "").strip() or secrets.token_hex(32)

OFFLINE = is_offline(os.environ.get("OFFLINE", ""), SARVAM_API_KEY)
# Zero-cost local conversational intelligence engine (enabled by default).
USE_LOCAL_ENGINE = os.environ.get("USE_LOCAL_ENGINE", "1").strip().lower() in {"1", "true", "yes", "on"}
# External LLM calls (Groq / Sarvam Chat) are disabled by default to guarantee zero LLM cost.
ENABLE_EXTERNAL_LLM = os.environ.get("ENABLE_EXTERNAL_LLM", "0").strip().lower() in {"1", "true", "yes", "on"}
# Hybrid fallback: call Groq only when local engine is genuinely unsure or voice STT garbled a choice.
ENABLE_GROQ_FALLBACK = os.environ.get("ENABLE_GROQ_FALLBACK", "1").strip().lower() in {"1", "true", "yes", "on"}
BUDGET_LIMIT_INR = 900
REPLY_MAX_CHARS = 300
# One browser session may spend at most this much, so a public link can't drain the budget.
SESSION_LIMIT_INR = float(os.environ.get("SESSION_LIMIT_INR", "25"))
# Spend from before the ledger's store existed, counted toward the ₹900 stop.
SPENT_BEFORE_INR = float(os.environ.get("SPENT_BEFORE_INR", "0"))

# Vercel functions can only write to /tmp, and it doesn't last; the ledger goes to Blob there.
ON_VERCEL = bool(os.environ.get("VERCEL"))
_WRITABLE = Path("/tmp") if ON_VERCEL else ROOT
DATA_DIR = _WRITABLE / "data"
LOG_DIR = _WRITABLE / "logs"
BLOB_TOKEN = os.environ.get("BLOB_READ_WRITE_TOKEN", "").strip()

# MySQL persistence for bookings, food orders, conflicts, and handoffs.
DB_HOST = os.environ.get("DB_HOST", "").strip()
DB_PORT = int(os.environ.get("DB_PORT", "3306"))
DB_NAME = os.environ.get("DB_NAME", "").strip()
DB_USER = os.environ.get("DB_USER", "").strip()
DB_PASSWORD = os.environ.get("DB_PASSWORD", "").strip()
DB_SSL = os.environ.get("DB_SSL", "preferred").strip().lower()
DB_ENABLED = bool(DB_HOST and DB_NAME and DB_USER and DB_PASSWORD)
