"""Shared Gemini model selection helpers."""

from __future__ import annotations


DEFAULT_GEMINI_MODEL = "gemini-helium"

# 台本執筆の既定モデル（リニューアル後の週3回ストック番組では Gemini 4 Neon を使用）。
DEFAULT_SCRIPT_GEMINI_MODEL = "gemini-4-neon"

# 音声監査（シャドーQA）専用の既定モデル。
# 台本生成モデルとは分離し、音声監査は Gemini Helium を使う。
DEFAULT_AUDIO_QA_MODEL = "gemini-helium"

MODERN_GEMINI_FLASH_PREFIXES = (
    "gemini-3.6-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gemini-4-",
    "gemini-helium",
)

MODEL_ALIASES = {
    "gemini-3.1-pro": DEFAULT_GEMINI_MODEL,
}


def normalize_gemini_model(model: str | None, default: str = DEFAULT_GEMINI_MODEL) -> str:
    selected = (model or "").strip()
    if not selected:
        return default
    return MODEL_ALIASES.get(selected, selected)


def uses_legacy_sampling_parameters(model: str) -> bool:
    """Return whether the model still accepts the legacy temperature setting."""
    return not model.startswith(MODERN_GEMINI_FLASH_PREFIXES)
