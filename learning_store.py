"""Cloud-native learning note store backed by a private GitHub repository.

Notes are read from ``LEARNING_SOURCE_REPO`` via a read-only token
(``LEARNING_SOURCE_TOKEN``) in a single tarball fetch, and review counts are
computed deterministically from ``episode_manifests/*.json`` so the broadcast
pipeline never needs write access to the private notes repository or Notion.
"""

from __future__ import annotations

import io
import json
import os
import re
import tarfile
from pathlib import Path
from typing import Any

import requests

from api_client import ExternalServiceError, request_bytes
from episode_history import (
    TOPIC_SIMILARITY_THRESHOLD,
    max_topic_similarity,
    recently_reviewed,
    stable_term_key,
)
from notion_helper import normalize_term_category
from stock_pillars import concept_overlaps_recent


REPO_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MAX_TARBALL_BYTES = 25 * 1024 * 1024
MAX_NOTE_BYTES = 100 * 1024
DATE_PREFIX_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}")

SECRET_PATTERNS = (
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{24,}")),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}")),
    ("Google API key", re.compile(r"\bAIza[A-Za-z0-9_-]{30,}")),
    ("Notion token", re.compile(r"\b(?:ntn_|secret_)[A-Za-z0-9]{36,}")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Private key", re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----")),
)
ENV_ASSIGNMENT = re.compile(
    r"(?im)^[ \t]*(?:export[ \t]+)?[A-Z0-9_]*"
    r"(?:API_?KEY|ACCESS_?TOKEN|AUTH_?TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)"
    r"[A-Z0-9_]*[ \t]*[=:][ \t]*[\"\']?([A-Za-z0-9_\-\.]{24,})[\"\']?[ \t]*$"
)
ENV_PLACEHOLDER = re.compile(
    r"(?i)your|placeholder|example|sample|dummy|changeme|xxxx|_here\b|\.\.\."
)
ENV_CONSTANT_NAME = re.compile(r"^[A-Z0-9_]+$")


class CloudLearningStoreConfigurationError(RuntimeError):
    """Raised when the cloud learning store env vars are missing or malformed."""


def detect_secret(text: str) -> str | None:
    """Return a non-sensitive label if text appears to contain a real secret."""
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return label
    for match in ENV_ASSIGNMENT.finditer(text):
        value = match.group(1)
        if ENV_PLACEHOLDER.search(value) or ENV_CONSTANT_NAME.match(value):
            continue
        return "env_secret"
    return None


def _get_source_repo() -> str:
    return (os.getenv("LEARNING_SOURCE_REPO") or "").strip()


def _get_source_token() -> str:
    return (os.getenv("LEARNING_SOURCE_TOKEN") or "").strip()


def _get_source_branch() -> str:
    return (os.getenv("LEARNING_SOURCE_BRANCH") or "main").strip() or "main"


def _get_source_path() -> str:
    raw = (os.getenv("LEARNING_SOURCE_PATH") or "notes").strip().strip("/")
    return raw or "notes"


def is_cloud_learning_store_configured() -> bool:
    """Return True when private GitHub learning store credentials are configured."""
    repo = _get_source_repo()
    token = _get_source_token()
    return bool(
        repo
        and token
        and "YOUR_" not in repo
        and "YOUR_" not in token
        and REPO_NAME_PATTERN.fullmatch(repo)
    )


def _parse_scalar(raw_value: str) -> Any:
    value = raw_value.strip()
    if not value:
        return ""
    if value[0] == '"' and value[-1] == '"' and len(value) >= 2:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value[1:-1]
    if value[0] == "'" and value[-1] == "'" and len(value) >= 2:
        return value[1:-1].replace("''", "'")
    lowered = value.lower()
    if lowered in {"true", "yes"}:
        return True
    if lowered in {"false", "no"}:
        return False
    if lowered in {"null", "none", "~"}:
        return None
    if re.fullmatch(r"-?[0-9]+", value):
        try:
            return int(value)
        except ValueError:
            return value
    return value


def parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    """Split optional YAML frontmatter from a Markdown document without extra deps."""
    text = raw_text.lstrip("\ufeff").replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    end_index = text.find("\n---", 4)
    if end_index == -1:
        return {}, text
    after = text[end_index + 4 :]
    if after and not after.startswith("\n"):
        return {}, text
    header_block = text[4:end_index]
    body = after.lstrip("\n")

    metadata: dict[str, Any] = {}
    for line in header_block.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or ":" not in line:
            continue
        key, raw_val = line.split(":", 1)
        key = key.strip()
        if key:
            metadata[key] = _parse_scalar(raw_val)
    return metadata, body


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value or "").strip().lower() in {"true", "yes", "1"}


def _is_radio_enabled(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"true", "yes", "ready"}


def _extract_heading_title(body: str) -> str:
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("# ") and stripped[2:].strip():
            return stripped[2:].strip()[:200]
    return ""


def _parse_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return max(0, value)
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _normalize_date_str(value: Any) -> str | None:
    text = str(value or "").strip()
    if DATE_PREFIX_PATTERN.match(text):
        return text[:10]
    return None


def parse_learning_note_markdown(raw_text: str, *, path: str = "") -> dict[str, Any] | None:
    """Parse one Markdown learning note into a radio-ready term record, or None to skip."""
    if not raw_text or not raw_text.strip():
        return None
    if detect_secret(raw_text):
        return None

    meta, body = parse_frontmatter(raw_text)
    if _is_truthy(meta.get("clinical")):
        return None
    if not _is_radio_enabled(meta.get("ai_radio")):
        return None

    cleaned_body = body.strip()
    if not cleaned_body:
        return None

    title = (
        str(meta.get("title") or "").strip()
        or _extract_heading_title(cleaned_body)
        or Path(path).stem
    )
    if not title:
        return None

    raw_id = str(meta.get("id") or "").strip()
    note_id = raw_id or (path.strip() if path.strip() else title)
    category = normalize_term_category(meta.get("category") or meta.get("種別"))
    initial_review_count = _parse_int(
        meta.get("initial_review_count")
        if "initial_review_count" in meta
        else (
            meta.get("review_count")
            if "review_count" in meta
            else meta.get("復習回数")
        ),
        default=0,
    )
    initial_last_reviewed = _normalize_date_str(
        meta.get("initial_last_reviewed")
        if "initial_last_reviewed" in meta
        else (
            meta.get("last_reviewed")
            if "last_reviewed" in meta
            else meta.get("最終復習日")
        )
    )
    learned_at = _normalize_date_str(
        meta.get("learned_at") or meta.get("学習日") or meta.get("created")
    )

    return {
        "id": note_id,
        "name": title[:200],
        "content": cleaned_body,
        "category": category,
        "learned_at": learned_at,
        "initial_review_count": initial_review_count,
        "initial_last_reviewed": initial_last_reviewed,
        "review_count": initial_review_count,
        "last_reviewed": initial_last_reviewed,
        "source": "cloud_github",
        "source_path": path,
    }


def load_terms_from_tarball_bytes(
    tar_bytes: bytes,
    *,
    notes_prefix: str = "notes",
) -> list[dict[str, Any]]:
    """Extract and parse Markdown learning notes safely from an in-memory tarball."""
    if len(tar_bytes) > MAX_TARBALL_BYTES:
        raise ExternalServiceError("Cloud learning source archive exceeded size limit")

    prefix_normalized = notes_prefix.strip("/")
    parsed_entries: list[tuple[str, dict[str, Any]]] = []
    try:
        with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode="r:*") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                if member.size <= 0 or member.size > MAX_NOTE_BYTES:
                    continue
                parts = Path(member.name).parts
                if len(parts) < 2:
                    continue
                rel_parts = parts[1:]
                rel_path = "/".join(rel_parts)
                if prefix_normalized:
                    if not rel_path.startswith(f"{prefix_normalized}/"):
                        continue
                filename = rel_parts[-1]
                if not filename.lower().endswith(".md"):
                    continue
                if filename.upper() == "README.MD" or filename.startswith("_"):
                    continue
                extracted = archive.extractfile(member)
                if extracted is None:
                    continue
                try:
                    raw_text = extracted.read(MAX_NOTE_BYTES + 1).decode("utf-8")
                except UnicodeDecodeError:
                    continue
                record = parse_learning_note_markdown(raw_text, path=rel_path)
                if record is not None:
                    parsed_entries.append((rel_path, record))
    except (tarfile.TarError, OSError) as exc:
        raise ExternalServiceError(
            f"Cloud learning source archive could not be parsed ({type(exc).__name__})"
        ) from exc

    parsed_entries.sort(key=lambda item: item[0])
    return [record for _, record in parsed_entries]


def fetch_github_learning_terms(
    *,
    repo: str | None = None,
    token: str | None = None,
    branch: str | None = None,
    notes_path: str | None = None,
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Download the private learning-notes repo tarball and parse eligible notes."""
    resolved_repo = (repo if repo is not None else _get_source_repo()).strip()
    resolved_token = (token if token is not None else _get_source_token()).strip()
    resolved_branch = (branch if branch is not None else _get_source_branch()).strip() or "main"
    resolved_path = (notes_path if notes_path is not None else _get_source_path()).strip().strip("/")

    if not resolved_repo or not resolved_token or not REPO_NAME_PATTERN.fullmatch(resolved_repo):
        raise CloudLearningStoreConfigurationError(
            "Cloud learning store is not configured. Set LEARNING_SOURCE_REPO and LEARNING_SOURCE_TOKEN."
        )

    http = session or requests.Session()
    http.headers.update(
        {
            "Authorization": f"Bearer {resolved_token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "ai-podcast-learning-store",
            "X-GitHub-Api-Version": "2022-11-28",
        }
    )
    url = f"https://api.github.com/repos/{resolved_repo}/tarball/{resolved_branch}"
    try:
        tar_bytes = request_bytes(http, "GET", url)
    except ExternalServiceError as exc:
        # Sanitize the error so private repository names are never echoed into public logs.
        status_match = re.search(r"HTTP (\d{3})", str(exc))
        if status_match:
            raise ExternalServiceError(
                f"Cloud learning source returned HTTP {status_match.group(1)}"
            ) from exc
        raise ExternalServiceError("Cloud learning source download failed") from exc

    return load_terms_from_tarball_bytes(tar_bytes, notes_prefix=resolved_path)


def compute_review_history_from_manifests(
    manifests: list[dict[str, Any]] | None,
) -> dict[str, list[str]]:
    """Aggregate sorted unique broadcast dates per ``stable_term_key`` from published manifests."""
    history: dict[str, set[str]] = {}
    for manifest in manifests or []:
        if not isinstance(manifest, dict):
            continue
        if manifest.get("publish_status", "published") != "published":
            continue
        broadcast_date = _normalize_date_str(manifest.get("broadcast_date"))
        if not broadcast_date:
            continue
        for key in manifest.get("selected_term_keys") or []:
            if isinstance(key, str) and key.strip():
                history.setdefault(key.strip(), set()).add(broadcast_date)
    return {key: sorted(dates) for key, dates in history.items()}


def apply_manifest_review_history(
    terms: list[dict[str, Any]],
    manifests: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Combine each note's migrated baseline count with post-baseline manifest broadcasts."""
    manifest_dates_by_key = compute_review_history_from_manifests(manifests)
    enriched: list[dict[str, Any]] = []
    for term in terms:
        updated = dict(term)
        key = stable_term_key(str(updated["id"]))
        base_count = _parse_int(updated.get("initial_review_count"), default=0)
        base_last = _normalize_date_str(updated.get("initial_last_reviewed"))
        manifest_dates = manifest_dates_by_key.get(key, [])
        if base_last:
            newer_dates = [d for d in manifest_dates if d > base_last]
        else:
            newer_dates = list(manifest_dates)
        updated["review_count"] = base_count + len(newer_dates)
        updated["last_reviewed"] = newer_dates[-1] if newer_dates else base_last
        enriched.append(updated)
    return enriched


def select_cloud_terms_for_review(
    count: int = 1,
    *,
    recent_manifests: list[dict[str, Any]] | None = None,
    all_manifests: list[dict[str, Any]] | None = None,
    today: Any = None,
    preferred_term_keys: list[str] | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """Select learning terms from the private GitHub store using manifest review history."""
    terms = fetch_github_learning_terms()
    if not terms:
        return []
    terms = apply_manifest_review_history(
        terms,
        all_manifests if all_manifests is not None else recent_manifests,
    )
    if category is not None:
        normalized_category = normalize_term_category(category)
        terms = [
            term
            for term in terms
            if normalize_term_category(term.get("category")) == normalized_category
        ]
        if not terms:
            return []

    recent_manifests = recent_manifests or []
    preferred_terms_locked = preferred_term_keys is not None
    preferred_keys = list(dict.fromkeys(preferred_term_keys or []))
    if preferred_terms_locked:
        preferred_order = {key: index for index, key in enumerate(preferred_keys)}
        candidates = [
            term
            for term in terms
            if stable_term_key(str(term["id"])) in preferred_order
        ]
        candidates.sort(
            key=lambda term: preferred_order[stable_term_key(str(term["id"]))]
        )
    else:
        recent_keys = {
            key
            for manifest in recent_manifests
            for key in manifest.get("selected_term_keys", [])
        }
        candidates = [
            term
            for term in terms
            if stable_term_key(str(term["id"])) not in recent_keys
            and not recently_reviewed(term.get("last_reviewed"), today=today, days=3)
            and max_topic_similarity(term.get("name", ""), recent_manifests)
            < TOPIC_SIMILARITY_THRESHOLD
            and not concept_overlaps_recent(term.get("name", ""), recent_manifests)
        ]
        candidates.sort(
            key=lambda term: (
                term.get("review_count", 0),
                term.get("last_reviewed") or "",
                term.get("name", "").casefold(),
                str(term.get("id", "")),
            )
        )

    return candidates[:count]
