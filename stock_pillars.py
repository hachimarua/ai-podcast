"""Three-pillar stock podcast selection, curriculum loading, and fallback logic."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from episode_formats import JST
from episode_history import (
    TOPIC_SIMILARITY_THRESHOLD,
    max_topic_similarity,
    normalize_script,
)


CURRICULUM_PATH = Path(__file__).resolve().parent / "config" / "orchestrator_curriculum.json"
STOCK_HISTORY_WINDOW = 12

# Cross-pillar bilingual concept synonyms used to prevent near-duplicate themes
# across Pillar 1 (orchestrator) and Pillar 3 (fundamentals) — e.g. a Pillar 3
# "Fail-Open/Fail-Closed" episode followed by Pillar 1 orch-03.
CONCEPT_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("fail_closed", ("failclosed", "failopen", "フェイルクローズ", "フェイルオープン", "失敗設計", "握りつぶし")),
    ("idempotency", ("idempotency", "idempotent", "冪等", "二重実行", "二重起動", "再実行安全")),
    ("secrets_auth", ("最小権限", "認証情報", "keychain", "キーチェーン", "鍵管理", "シークレット", "secret")),
    ("source_of_truth", ("正本", "ドリフト", "sourceoftruth", "singletruth")),
    ("queue_fifo", ("キュー", "queue", "fifo", "ファイフォ")),
    ("circuit_breaker", ("サーキットブレーカー", "circuitbreaker", "実行上限", "無限ループ")),
    ("prompt_injection", ("プロンプトインジェクション", "promptinjection", "非信頼データ")),
    ("rollback", ("ロールバック", "rollback", "すぐ戻せる")),
)

PILLARS = ("orchestrator", "adopted_tech", "fundamentals")
PILLAR_LABELS = {
    "orchestrator": "AI統括ナレッジ",
    "adopted_tech": "導入技術解説",
    "fundamentals": "普遍基礎の再解釈",
}
PILLAR_DISPLAY_DESCRIPTIONS = {
    "orchestrator": "柱①：AIチーム統括者・管理者として押さえておきたい実践ナレッジ",
    "adopted_tech": "柱②：新しく導入した技術の仕組みと落とし穴（理解の負債の返済）",
    "fundamentals": "柱③：時代が変わっても変わらない基礎知識のAIエージェント時代における再解釈",
}
# 月=0(柱①), 水=2(柱②), 土=5(柱③)
WEEKDAY_PILLAR_MAP = {
    0: "orchestrator",
    2: "adopted_tech",
    5: "fundamentals",
}
CURRICULUM_ID_PATTERN = re.compile(r"^orch-[0-9]{2,3}$")


class StockPillarError(ValueError):
    """Raised when pillar configuration or selection input is invalid."""


@dataclass(frozen=True)
class CurriculumTopic:
    id: str
    domain: str
    title: str
    core_question: str
    key_points: tuple[str, ...]
    pitfalls: tuple[str, ...]
    keywords: tuple[str, ...]

    def to_prompt_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "domain": self.domain,
            "title": self.title,
            "core_question": self.core_question,
            "key_points": list(self.key_points),
            "pitfalls": list(self.pitfalls),
            "keywords": list(self.keywords),
        }


def load_orchestrator_curriculum(path: Path = CURRICULUM_PATH) -> list[CurriculumTopic]:
    """Load and validate the static Pillar 1 orchestrator curriculum."""
    if path.is_symlink() or path.parent.is_symlink():
        raise StockPillarError("curriculum path must not use symbolic links")
    if not path.is_file():
        raise StockPillarError(f"curriculum file not found: {path}")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StockPillarError("curriculum JSON is malformed") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        raise StockPillarError("curriculum schema_version must be 1")
    topics_raw = raw.get("topics")
    if not isinstance(topics_raw, list) or not topics_raw:
        raise StockPillarError("curriculum must contain at least one topic")

    seen_ids: set[str] = set()
    topics: list[CurriculumTopic] = []
    for item in topics_raw:
        if not isinstance(item, dict):
            raise StockPillarError("curriculum topic must be an object")
        topic_id = str(item.get("id") or "").strip()
        if not CURRICULUM_ID_PATTERN.fullmatch(topic_id):
            raise StockPillarError(f"invalid curriculum id: {topic_id}")
        if topic_id in seen_ids:
            raise StockPillarError(f"duplicate curriculum id: {topic_id}")
        seen_ids.add(topic_id)
        domain = str(item.get("domain") or "").strip()
        title = str(item.get("title") or "").strip()
        core_question = str(item.get("core_question") or "").strip()
        key_points = tuple(str(x).strip() for x in (item.get("key_points") or []) if str(x).strip())
        pitfalls = tuple(str(x).strip() for x in (item.get("pitfalls") or []) if str(x).strip())
        keywords = tuple(str(x).strip() for x in (item.get("keywords") or []) if str(x).strip())
        if not domain or not title or not core_question or not key_points:
            raise StockPillarError(f"curriculum topic {topic_id} is missing required fields")
        topics.append(
            CurriculumTopic(
                id=topic_id,
                domain=domain,
                title=title,
                core_question=core_question,
                key_points=key_points,
                pitfalls=pitfalls,
                keywords=keywords,
            )
        )
    return topics


def resolve_pillar(
    now_jst: datetime | None = None,
    *,
    override: str | None = None,
    existing_pillar: str | None = None,
) -> str:
    """Resolve which pillar to produce for this run."""
    if existing_pillar is not None:
        if existing_pillar not in PILLARS:
            raise StockPillarError(f"unknown existing pillar: {existing_pillar}")
        return existing_pillar

    requested = (override or "auto").strip().lower()
    if requested != "auto":
        if requested not in PILLARS:
            raise StockPillarError(
                "pillar override must be auto, orchestrator, adopted_tech, or fundamentals"
            )
        return requested

    now_jst = now_jst or datetime.now(JST)
    if now_jst.tzinfo is None:
        raise StockPillarError("pillar resolution requires timezone-aware datetime")
    weekday = now_jst.astimezone(JST).weekday()
    return WEEKDAY_PILLAR_MAP.get(weekday, "orchestrator")


def extract_manifest_pillar(manifest: dict[str, Any] | None) -> str | None:
    if not isinstance(manifest, dict):
        return None
    checks = manifest.get("deterministic_checks")
    if isinstance(checks, dict):
        pillar = checks.get("pillar")
        if pillar in PILLARS:
            return pillar
    return None


def extract_manifest_curriculum_id(manifest: dict[str, Any] | None) -> str | None:
    if not isinstance(manifest, dict):
        return None
    checks = manifest.get("deterministic_checks")
    if isinstance(checks, dict):
        cid = checks.get("curriculum_id")
        if isinstance(cid, str) and CURRICULUM_ID_PATTERN.fullmatch(cid):
            return cid
    return None


def load_all_published_manifests(manifests_dir: str | Path) -> list[dict[str, Any]]:
    """Read all published manifests so curriculum rotation tracks full history."""
    directory = Path(manifests_dir)
    if not directory.is_dir():
        return []
    manifests: list[dict[str, Any]] = []
    for path in sorted(directory.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data, dict) and data.get("publish_status", "published") == "published":
            manifests.append(data)
    return manifests


def extract_concept_tags(text: str) -> set[str]:
    """Extract normalized cross-pillar concept tags from Japanese/English text."""
    normalized = normalize_script(text or "")
    if not normalized:
        return set()
    tags: set[str] = set()
    for tag, aliases in CONCEPT_GROUPS:
        if any(alias in normalized for alias in aliases):
            tags.add(tag)
    return tags


def concept_overlaps_recent(
    candidate_text: str,
    recent_manifests: list[dict[str, Any]] | None,
) -> bool:
    """Return True if candidate_text shares a topic or concept group with recent manifests."""
    if not candidate_text or not recent_manifests:
        return False
    if max_topic_similarity(candidate_text, recent_manifests) >= TOPIC_SIMILARITY_THRESHOLD:
        return True
    candidate_tags = extract_concept_tags(candidate_text)
    if not candidate_tags:
        return False
    for manifest in recent_manifests:
        if not isinstance(manifest, dict):
            continue
        manifest_text = " ".join(
            str(manifest.get(key) or "")
            for key in ("primary_topic", "public_topic")
        )
        if candidate_tags & extract_concept_tags(manifest_text):
            return True
    return False


def choose_adopted_tech_fallback_pillar(
    recent_manifests: list[dict[str, Any]] | None,
) -> str:
    """Choose a balanced fallback pillar when adopted_tech stock is empty.

    If the most recent published stock episode was already Pillar 1 (orchestrator),
    prefer Pillar 3 (fundamentals) so Monday and Wednesday do not become back-to-back
    orchestrator broadcasts. Otherwise fall back to orchestrator.
    """
    for manifest in recent_manifests or []:
        if not isinstance(manifest, dict):
            continue
        if manifest.get("publish_status", "published") != "published":
            continue
        pillar = extract_manifest_pillar(manifest)
        if pillar is not None:
            return "fundamentals" if pillar == "orchestrator" else "orchestrator"
    return "orchestrator"


def select_curriculum_topic(
    curriculum: list[CurriculumTopic],
    all_manifests: list[dict[str, Any]],
    *,
    recent_manifests: list[dict[str, Any]] | None = None,
    preferred_curriculum_id: str | None = None,
) -> CurriculumTopic:
    """Pick the least-used curriculum topic in canonical order, avoiding recent repeats."""
    if not curriculum:
        raise StockPillarError("curriculum is empty")

    if preferred_curriculum_id:
        for topic in curriculum:
            if topic.id == preferred_curriculum_id:
                return topic

    usage_counts: dict[str, int] = {topic.id: 0 for topic in curriculum}
    for manifest in all_manifests or []:
        cid = extract_manifest_curriculum_id(manifest)
        if cid in usage_counts:
            usage_counts[cid] += 1

    domain_by_id = {topic.id: topic.domain for topic in curriculum}
    recent_manifests = recent_manifests or []
    recent_ids = {
        cid
        for manifest in recent_manifests
        if (cid := extract_manifest_curriculum_id(manifest))
    }
    last_orchestrator_domain: str | None = None
    for manifest in recent_manifests:
        cid = extract_manifest_curriculum_id(manifest)
        if cid and cid in domain_by_id:
            last_orchestrator_domain = domain_by_id[cid]
            break

    def sort_key(pair: tuple[int, CurriculumTopic]) -> tuple[int, int, int, int, int]:
        index, topic = pair
        used_recently = 1 if topic.id in recent_ids else 0
        topic_search_text = " ".join(
            [topic.title, topic.core_question, *topic.key_points, *topic.keywords]
        )
        similar_recently = (
            1
            if (
                max_topic_similarity(topic.title, recent_manifests)
                >= TOPIC_SIMILARITY_THRESHOLD
                or concept_overlaps_recent(topic_search_text, recent_manifests)
            )
            else 0
        )
        same_domain_as_last = (
            1
            if last_orchestrator_domain and topic.domain == last_orchestrator_domain
            else 0
        )
        return (
            usage_counts[topic.id],
            used_recently,
            similar_recently,
            same_domain_as_last,
            index,
        )

    _, chosen = min(enumerate(curriculum), key=sort_key)
    return chosen


def pick_supporting_news(
    keywords: tuple[str, ...] | list[str],
    news_items: list[dict[str, Any]],
    *,
    max_items: int = 1,
) -> list[dict[str, Any]]:
    """Optionally pick up to ``max_items`` relevant news articles as concrete examples."""
    if not keywords or not news_items or max_items <= 0:
        return []
    lowered_keywords = [kw.strip().lower() for kw in keywords if kw and kw.strip()]
    if not lowered_keywords:
        return []

    scored: list[tuple[int, int, dict[str, Any]]] = []
    for index, item in enumerate(news_items):
        haystack = f"{item.get('title', '')}\n{item.get('content', '')[:1500]}".lower()
        hits = sum(1 for kw in lowered_keywords if kw in haystack)
        if hits > 0:
            official_bonus = 1 if item.get("evidence_role") == "official" else 0
            scored.append((hits * 10 + official_bonus, -index, item))
    scored.sort(reverse=True)
    return [entry[2] for entry in scored[:max_items]]


_RESEARCH_ONLY_SOURCE_MARKERS = ("arxiv", "papers with code", "paper")
_RESEARCH_ONLY_TITLE_MARKERS = (
    "arxiv",
    "preprint",
    "benchmark paper",
    "論文",
    "サーベイ論文",
)


def _is_research_only_news(item: dict[str, Any]) -> bool:
    if str(item.get("lane") or "").strip().lower() == "research":
        return True
    if str(item.get("evidence_role") or "").strip().lower() == "research":
        return True
    source = str(item.get("source") or "").lower()
    title = str(item.get("title") or "").lower()
    if any(marker in source for marker in _RESEARCH_ONLY_SOURCE_MARKERS):
        return True
    if any(marker in title for marker in _RESEARCH_ONLY_TITLE_MARKERS):
        return True
    return False


def pick_practical_news(
    news_items: list[dict[str, Any]],
    *,
    keywords: tuple[str, ...] | list[str] = (),
    max_items: int = 1,
) -> list[dict[str, Any]]:
    """Pick up to ``max_items`` practical, immediately usable AI news articles.

    Excludes research papers / preprints so broadcasts stay grounded in
    actionable developer workflows and concrete use cases.
    """
    if not news_items or max_items <= 0:
        return []
    lowered_keywords = [kw.strip().lower() for kw in keywords if kw and kw.strip()]
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for index, item in enumerate(news_items):
        if _is_research_only_news(item):
            continue
        haystack = f"{item.get('title', '')}\n{item.get('content', '')[:1500]}".lower()
        hits = sum(1 for kw in lowered_keywords if kw in haystack) if lowered_keywords else 0
        official_bonus = 4 if item.get("evidence_role") == "official" else 0
        japan_bonus = 2 if item.get("lane") == "japan" else 0
        score = hits * 10 + official_bonus + japan_bonus
        scored.append((score, -index, item))
    scored.sort(reverse=True)
    return [entry[2] for entry in scored[:max_items]]
