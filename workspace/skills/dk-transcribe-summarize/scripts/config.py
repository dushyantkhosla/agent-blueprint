"""Configuration constants for the transcribe-av-to-pdf pipeline."""

import os

# OpenRouter transcription model (must support input_audio content type)
MODEL_NAME = "xiaomi/mimo-v2.6-flash"

# Local summarization model via LM Studio
LOCAL_MODEL_NAME = os.environ.get("LOCAL_MODEL_NAME", "google/gemma-4-e4b")

# LM Studio API endpoint
LMSTUDIO_URL = "http://localhost:1234/v1"

# Base output directory
OUTPUT_BASE = "/Users/dush/Code/transcribed"


# ── Fallback model chain (OpenRouter model IDs) ───────────────────
FALLBACK_MODELS = {
    "mimo":               "xiaomi/mimo-v2.6-flash",
    "muse_ember":         "meta/muse-ember-1.1",
}

# ── Summarization fallback chain (OpenRouter model IDs) ───────────
# Same order as transcription: primary → fallback, then LM Studio
SUMMARIZATION_MODELS = [
    ("MiMo",              FALLBACK_MODELS["mimo"]),
    ("Muse Ember",        FALLBACK_MODELS["muse_ember"]),
]

# ── Subtitle quality thresholds ───────────────────────────────────
SUBTITLE_MIN_WPM = 50
SUBTITLE_MIN_WORDS_LONG_VIDEO = 500
SUBTITLE_LONG_VIDEO_THRESHOLD_SECS = 600
SUBTITLE_REPEATED_PHRASE_THRESHOLD = 3

# ── Input validation ──────────────────────────────────────────────
MAX_PROMPT_LENGTH = 2000  # chars

# ── Local whisper (Apple Silicon only, macOS) ────────────────────
WHISPER_MODEL_PATH = "/Users/dush/.lmstudio/models/mlx-community/whisper-large-v3-turbo"
