"""Trusted Daily Brief / Weekly AI Review format configuration."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, model_validator

from audio_quality import AudioThresholds


FORMATS_PATH = Path(__file__).resolve().parent / "config" / "episode_formats.json"
JST = ZoneInfo("Asia/Tokyo")
WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


class EpisodeFormatError(ValueError):
    """Raised when format configuration or a requested format is unsafe."""


class AudioThresholdConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_duration_seconds: float = Field(gt=0)
    min_duration_seconds: float = Field(gt=0)
    max_duration_seconds: float = Field(gt=0)
    hard_max_duration_seconds: float = Field(gt=0)
    min_mean_volume_db: float
    max_mean_volume_db: float
    max_peak_volume_db: float
    max_long_silence_ratio: float = Field(ge=0, le=1)
    silence_noise_db: float
    silence_min_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def validate_ranges(self):
        if not (
            self.min_duration_seconds
            < self.target_duration_seconds
            < self.max_duration_seconds
            < self.hard_max_duration_seconds
        ):
            raise ValueError(
                "audio duration bounds must satisfy min < target < warning max < hard max"
            )
        if self.min_mean_volume_db >= self.max_mean_volume_db:
            raise ValueError("mean volume minimum must be below maximum")
        return self

    def to_runtime(self) -> AudioThresholds:
        return AudioThresholds(**self.model_dump())


class FormatSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: Literal["Daily Brief", "AI実装ラボ", "AI学習ラジオ（ストック版）"]
    duration_label: Literal["4〜6分", "5〜10分", "6〜8分", "8〜12分"]
    prompt_character_min: int = Field(gt=0)
    prompt_character_max: int = Field(gt=0)
    hard_character_min: int = Field(gt=0)
    hard_character_max: int = Field(gt=0)
    max_news_items: int = Field(ge=1, le=4)
    max_review_terms: int = Field(ge=0, le=3)
    speech_rate: Literal["+10%", "+0%"]
    audio_thresholds: AudioThresholdConfig

    @model_validator(mode="after")
    def validate_character_ranges(self):
        if self.prompt_character_min >= self.prompt_character_max:
            raise ValueError("prompt character minimum must be below maximum")
        if self.hard_character_min >= self.hard_character_max:
            raise ValueError("hard character minimum must be below maximum")
        if not (
            self.hard_character_min
            <= self.prompt_character_min
            < self.prompt_character_max
            <= self.hard_character_max
        ):
            raise ValueError("prompt character target must fit inside the hard range")
        return self


class WeeklyLabConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    weekday: Literal[tuple(WEEKDAYS)]


class EpisodeFormatsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1]
    config_version: str
    timezone: Literal["Asia/Tokyo"]
    default_format: Literal["daily"]
    weekly_lab: WeeklyLabConfig
    formats: dict[Literal["daily", "lab", "stock"], FormatSpec]

    @model_validator(mode="after")
    def validate_closed_formats(self):
        if set(self.formats) != {"daily", "lab", "stock"}:
            raise ValueError("formats must contain exactly daily, lab, and stock")
        if self.formats["daily"].display_name != "Daily Brief":
            raise ValueError("daily display name is fixed")
        if self.formats["lab"].display_name != "AI実装ラボ":
            raise ValueError("lab display name is fixed for RSS compatibility")
        if self.formats["stock"].display_name != "AI学習ラジオ（ストック版）":
            raise ValueError("stock display name is fixed")

        daily = self.formats["daily"]
        lab = self.formats["lab"]
        if daily.duration_label != "4〜6分" or (
            daily.audio_thresholds.min_duration_seconds,
            daily.audio_thresholds.target_duration_seconds,
            daily.audio_thresholds.max_duration_seconds,
            daily.audio_thresholds.hard_max_duration_seconds,
        ) != (180.0, 240.0, 360.0, 600.0):
            raise ValueError(
                "daily must target 240 seconds with 180 floor, 360 warning, 600 hard max"
            )
        if daily.speech_rate != "+10%":
            raise ValueError("daily speech rate is fixed at +10%")
        if (
            daily.prompt_character_min,
            daily.prompt_character_max,
            daily.hard_character_min,
            daily.hard_character_max,
        ) != (1550, 1750, 900, 4200):
            raise ValueError("daily script target must center on 1550-1750 characters")

        if lab.duration_label != "5〜10分" or (
            lab.audio_thresholds.min_duration_seconds,
            lab.audio_thresholds.target_duration_seconds,
            lab.audio_thresholds.max_duration_seconds,
            lab.audio_thresholds.hard_max_duration_seconds,
        ) != (210.0, 480.0, 600.0, 1200.0):
            raise ValueError(
                "weekly must target 480 seconds with 210 floor, 600 warning, 1200 hard max"
            )
        if (
            lab.prompt_character_min,
            lab.prompt_character_max,
            lab.hard_character_min,
            lab.hard_character_max,
        ) != (3000, 3500, 900, 8200):
            raise ValueError("weekly script target must center on 3000-3500 characters")
        if lab.speech_rate != "+10%":
            raise ValueError("lab speech rate is fixed at +10%")

        stock = self.formats["stock"]
        if stock.duration_label != "6〜8分" or (
            stock.audio_thresholds.min_duration_seconds,
            stock.audio_thresholds.target_duration_seconds,
            stock.audio_thresholds.max_duration_seconds,
            stock.audio_thresholds.hard_max_duration_seconds,
        ) != (210.0, 360.0, 540.0, 720.0):
            raise ValueError(
                "stock must target 360 seconds with 210 floor, 540 warning, 720 hard max"
            )
        if (
            stock.prompt_character_min,
            stock.prompt_character_max,
            stock.hard_character_min,
            stock.hard_character_max,
        ) != (2100, 2600, 1200, 4500):
            raise ValueError("stock script target must center on 2100-2600 characters")
        if stock.speech_rate != "+10%":
            raise ValueError("stock speech rate is fixed at +10%")
        if not re.fullmatch(r"formats-v[1-9][0-9]*", self.config_version):
            raise ValueError("config_version must use formats-vN")
        return self


def load_episode_formats() -> EpisodeFormatsConfig:
    path = FORMATS_PATH
    if path.is_symlink() or path.parent.is_symlink():
        raise EpisodeFormatError("episode format path must not use symbolic links")
    if not path.is_file():
        raise EpisodeFormatError("episode format config must be a regular committed file")
    try:
        return EpisodeFormatsConfig.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise EpisodeFormatError("episode format config is malformed or unsafe") from exc


def resolve_episode_format(
    config: EpisodeFormatsConfig,
    *,
    now_jst: datetime | None = None,
    override: str | None = None,
    existing_format: str | None = None,
) -> Literal["daily", "lab", "stock"]:
    """Resolve once per run, locking to an existing same-day format when present."""

    if existing_format is not None:
        if existing_format not in {"daily", "lab", "stock"}:
            raise EpisodeFormatError("existing episode has an unknown format")
        return existing_format

    requested = (override or os.getenv("PODCAST_EPISODE_FORMAT", "auto")).strip().lower()
    if requested not in {"auto", "daily", "lab", "stock"}:
        raise EpisodeFormatError("PODCAST_EPISODE_FORMAT must be auto, daily, lab, or stock")
    if requested != "auto":
        return requested

    now_jst = now_jst or datetime.now(JST)
    if now_jst.tzinfo is None:
        raise EpisodeFormatError("format resolution requires a timezone-aware datetime")
    if (
        config.weekly_lab.enabled
        and now_jst.astimezone(JST).weekday() == WEEKDAYS[config.weekly_lab.weekday]
    ):
        return "lab"
    return config.default_format


def count_script_characters(script: str) -> int:
    return len(re.sub(r"\s+", "", script or ""))


def validate_script_length(script: str, spec: FormatSpec, *, enforce: bool = True) -> dict:
    """Measure script length against the format, raising unless ``enforce`` is off."""
    count = count_script_characters(script)
    result = {
        "passed": spec.hard_character_min <= count <= spec.hard_character_max,
        "character_count": count,
        "hard_min": spec.hard_character_min,
        "hard_max": spec.hard_character_max,
        "target_min": spec.prompt_character_min,
        "target_max": spec.prompt_character_max,
    }
    if not result["passed"] and enforce:
        raise EpisodeFormatError(
            f"generated script length {count} is outside "
            f"{spec.hard_character_min}-{spec.hard_character_max}"
        )
    return result
