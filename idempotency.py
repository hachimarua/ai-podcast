"""Daily episode idempotency and deduplication guard."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
DEFAULT_PAUSE_CONFIG_PATH = Path("config/auto_generation.json")
WEEKDAY_NAME_TO_INT = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def normalize_schedule_weekdays(raw_weekdays) -> list[str]:
    """Return validated lowercase weekday names, or an empty list when unrestricted."""
    if not isinstance(raw_weekdays, list):
        return []
    result: list[str] = []
    for item in raw_weekdays:
        name = str(item or "").strip().lower()
        if name in WEEKDAY_NAME_TO_INT and name not in result:
            result.append(name)
    return result


def is_scheduled_broadcast_date(target_date: str, schedule_weekdays: list[str]) -> bool:
    """Return whether ``target_date`` (YYYY-MM-DD) falls on an allowed broadcast weekday."""
    normalized = normalize_schedule_weekdays(schedule_weekdays)
    if not normalized:
        return True
    try:
        weekday = date.fromisoformat(str(target_date)).weekday()
    except (TypeError, ValueError):
        return True
    return any(WEEKDAY_NAME_TO_INT[name] == weekday for name in normalized)


def load_auto_generation_pause_state(
    config_path: Path | str = DEFAULT_PAUSE_CONFIG_PATH,
) -> dict:
    """Return pause and schedule configuration; defaults to unpaused/every-day when absent."""
    path = Path(config_path)
    if not path.is_file():
        return {"paused": False, "schedule_weekdays": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"paused": False, "schedule_weekdays": []}
    if not isinstance(data, dict):
        return {"paused": False, "schedule_weekdays": []}
    return {
        "paused": bool(data.get("paused", False)),
        "paused_at": data.get("paused_at"),
        "resumed_at": data.get("resumed_at"),
        "reason": data.get("reason"),
        "schedule_weekdays": normalize_schedule_weekdays(data.get("schedule_weekdays")),
    }


def get_jst_today_date() -> str:
    """Return today's date in JST format (YYYY-MM-DD)."""
    return datetime.now(JST).strftime("%Y-%m-%d")


def is_today_episode_published(
    manifests_dir: Path | str = "episode_manifests",
    target_date: str | None = None,
    episodes_dir: Path | str = "episodes",
    feed_path: Path | str = "podcast.xml",
) -> bool:
    """Check if an episode for the target JST date has already been published.

    Strict verification requirements:
    1. A valid manifest exists with publish_status == 'published' for target_date.
    2. The associated MP3 file strictly exists in episodes_dir and is non-empty (>0 bytes).
    3. The RSS feed XML file strictly exists, is readable, and contains the episode_id.

    All three artifacts must be present and verified. Partial failures (e.g., manifest only,
    or audio synthesized but not archived/indexed in RSS) will return False so the pipeline
    can safely heal and finish publishing.
    """
    if target_date is None:
        target_date = get_jst_today_date()

    manifest_path = Path(manifests_dir)
    episodes_path = Path(episodes_dir)
    feed_file = Path(feed_path)

    if not manifest_path.is_dir() or not episodes_path.is_dir() or not feed_file.is_file():
        return False

    if feed_file.stat().st_size == 0:
        return False

    try:
        feed_content = feed_file.read_text(encoding="utf-8")
    except OSError:
        return False

    for json_file in manifest_path.glob("*.json"):
        try:
            with open(json_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if (
                data.get("broadcast_date") == target_date
                and data.get("publish_status") == "published"
            ):
                episode_id = data.get("episode_id") or json_file.stem

                # 2. Strict MP3 existence and non-empty check
                mp3_path = episodes_path / f"{episode_id}.mp3"
                if not (mp3_path.is_file() and mp3_path.stat().st_size > 0):
                    continue

                # 3. Strict RSS feed inclusion check
                if episode_id not in feed_content:
                    continue

                return True
        except (OSError, json.JSONDecodeError):
            continue

    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check daily podcast idempotency.")
    parser.add_argument(
        "--manifests-dir",
        default="episode_manifests",
        help="Path to episode manifests directory",
    )
    parser.add_argument(
        "--episodes-dir",
        default="episodes",
        help="Path to episodes directory",
    )
    parser.add_argument(
        "--feed-path",
        default="podcast.xml",
        help="Path to podcast RSS feed XML file",
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Target broadcast date in YYYY-MM-DD (defaults to JST today)",
    )
    parser.add_argument(
        "--github-output",
        default=os.environ.get("GITHUB_OUTPUT"),
        help="Path to GITHUB_OUTPUT file for GitHub Actions",
    )
    parser.add_argument(
        "--pause-config",
        default=None,
        help="Optional path to auto-generation pause config JSON",
    )
    parser.add_argument(
        "--enforce-schedule-weekdays",
        action="store_true",
        help="Skip automatic generation on weekdays outside schedule_weekdays in pause config",
    )

    args = parser.parse_args(argv)
    target_date = args.date or get_jst_today_date()

    if args.pause_config:
        pause_state = load_auto_generation_pause_state(args.pause_config)
        if pause_state.get("paused"):
            reason = pause_state.get("reason") or "paused by config"
            print(f"[Auto-Generation Paused] Skipping automatic generation ({reason}).")
            if args.github_output:
                try:
                    with open(args.github_output, "a", encoding="utf-8") as f:
                        f.write("skip=true\n")
                        f.write("paused=true\n")
                        f.write(f"target_date={target_date}\n")
                except OSError as e:
                    print(f"[Warning] Failed to write to GITHUB_OUTPUT: {e}", file=sys.stderr)
            return 0
        schedule_weekdays = pause_state.get("schedule_weekdays") or []
        if args.enforce_schedule_weekdays and not is_scheduled_broadcast_date(
            target_date, schedule_weekdays
        ):
            print(
                f"[Schedule Guard] {target_date} is outside scheduled weekdays "
                f"({', '.join(schedule_weekdays)}). Skipping."
            )
            if args.github_output:
                try:
                    with open(args.github_output, "a", encoding="utf-8") as f:
                        f.write("skip=true\n")
                        f.write("off_schedule=true\n")
                        f.write(f"target_date={target_date}\n")
                except OSError as e:
                    print(f"[Warning] Failed to write to GITHUB_OUTPUT: {e}", file=sys.stderr)
            return 0

    already_published = is_today_episode_published(
        manifests_dir=args.manifests_dir,
        target_date=target_date,
        episodes_dir=args.episodes_dir,
        feed_path=args.feed_path,
    )

    skip_value = "true" if already_published else "false"

    if already_published:
        print(f"[Idempotency Guard] Episode for {target_date} is already published. Skipping.")
    else:
        print(f"[Idempotency Guard] No published episode found for {target_date}. Ready to run.")

    if args.github_output:
        try:
            with open(args.github_output, "a", encoding="utf-8") as f:
                f.write(f"skip={skip_value}\n")
                f.write(f"target_date={target_date}\n")
        except OSError as e:
            print(f"[Warning] Failed to write to GITHUB_OUTPUT: {e}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
