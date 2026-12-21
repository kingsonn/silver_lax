"""Configuration: everything from environment; nothing secret hardcoded."""
import json
import os
from pathlib import Path
from urllib.parse import quote


def _load_dotenv():
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


_load_dotenv()


def _database_url():
    url = os.environ.get(
        "DATABASE_URL", "postgresql://postgres@127.0.0.1:5432/app")
    pw = os.environ.get("SUPABASE_DB_PASSWORD", "")
    if pw and "://" in url and "@" in url:
        scheme, rest = url.split("://", 1)
        creds, tail = rest.rsplit("@", 1)
        if ":" not in creds:
            return f"{scheme}://{quote(creds, safe='')}:{quote(pw, safe='')}@{tail}"
    return url


DATABASE_URL = _database_url()

# LLM fallback: Azure AI Foundry, GPT-OSS-120B. Used only when the
# deterministic compiler cannot confidently slot an ambiguous/Hinglish ask.
AZURE_CHAT_ENDPOINT = os.environ.get(
    "AZURE_CHAT_ENDPOINT",
    "https://meghna-ai-in.services.ai.azure.com/openai/v1").rstrip("/")
AZURE_API_KEY = os.environ.get("AZURE_API_KEY", "")
AZURE_CHAT_MODEL = os.environ.get("AZURE_CHAT_MODEL", "gpt-oss-120b")
AZURE_SP_JSON = os.environ.get("AZURE_SP_JSON", "")


def azure_sp():
    if not AZURE_SP_JSON:
        return None
    try:
        sp = json.loads(AZURE_SP_JSON)
        return {"client": sp["client"], "secret": sp["secret"],
                "tenant": sp["tenant"], "sub": sp.get("sub", "")}
    except Exception:
        return None


LLM_TIMEOUT_S = float(os.environ.get("LLM_TIMEOUT_S", "3.5"))
# GPT-OSS spends part of max_tokens on reasoning; leave room for the JSON.
LLM_MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", "420"))
LLM_REASONING_EFFORT = os.environ.get("LLM_REASONING_EFFORT", "low")
# Open the breaker after consecutive failures (so one transient timeout does not
# freeze every session), per-session as well as globally; recover after cooldown.
BREAKER_THRESHOLD = int(os.environ.get("BREAKER_THRESHOLD", "2"))
BREAKER_COOLDOWN_S = int(os.environ.get("BREAKER_COOLDOWN_S", "20"))
LLM_FORCE_FAIL_HEADER = "x-eval-force-llm-fail"

# Cost controls (paise). ~10 paise per 1k tokens => Rs 0.10/1k.
LLM_COST_PAISE_PER_1K_TOKENS = int(os.environ.get("LLM_COST_PAISE_PER_1K_TOKENS", "10"))
SESSION_LLM_COST_CAP_PAISE = int(os.environ.get("SESSION_LLM_COST_CAP_PAISE", "25"))

# Rate limiting is enforced for UI/product traffic; eval requests opt out
# with the bypass header so continuous evals never throttle themselves.
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "10"))
RATE_LIMIT_ENABLED = os.environ.get("RATE_LIMIT_ENABLED", "1") != "0"
EVAL_BYPASS_HEADER = "x-eval-bypass-rate-limit"

TRACE_DIR = os.environ.get("TRACE_DIR", "/tmp/surecart_traces")

# Voice agent (Pipecat + Sarvam). Keys stay server-side; prices in paise for session cost.
SARVAM_API_KEY = os.environ.get("SARVAM_API_KEY", "")
VOICE_STT_MODEL = os.environ.get("VOICE_STT_MODEL", "saaras:v4")
VOICE_TTS_MODEL = os.environ.get("VOICE_TTS_MODEL", "bulbul:v4-flash")
VOICE_TTS_VOICE = os.environ.get("VOICE_TTS_VOICE", "shubh_en_narration_gentle")
VOICE_TTS_LANGUAGE = os.environ.get("VOICE_TTS_LANGUAGE", "en-IN")
# Sarvam list rates (overridable): STT ~Rs 30/hour, TTS ~Rs 15 per 10,000 characters.
SARVAM_STT_PAISE_PER_HOUR = float(os.environ.get("SARVAM_STT_PAISE_PER_HOUR", "3000"))
SARVAM_TTS_PAISE_PER_10K_CHARS = float(os.environ.get("SARVAM_TTS_PAISE_PER_10K_CHARS", "1500"))
VOICE_MAX_SPEAK_CHARS = int(os.environ.get("VOICE_MAX_SPEAK_CHARS", "260"))
