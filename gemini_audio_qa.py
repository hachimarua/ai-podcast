"""Gemini-based podcast QA that runs in non-blocking shadow mode."""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from episode_history import public_qa_summary, safe_public_text
from gemini_models import (
    DEFAULT_AUDIO_QA_MODEL,
    normalize_gemini_model,
    uses_legacy_sampling_parameters,
)


SAFE_IMPROVEMENT_BY_CATEGORY = {
    "pronunciation": "発音ルールを確認する",
    "speaker": "話者切替ルールを確認する",
    "bgm": "BGM音量設定を確認する",
    "silence": "無音区間の生成条件を確認する",
    "clipping": "音量ピーク設定を確認する",
    "pacing": "読み上げ速度と間を確認する",
    "repetition": "台本の重複検査を確認する",
    "format": "番組形式の生成条件を確認する",
    "other": "音声品質を人間が確認する",
}


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False, prefix=".public-qa-"
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        temporary = Path(handle.name)
    os.replace(temporary, path)


def sanitize_public_proposal(proposal: dict) -> dict:
    """Sanitize proposal fields while preserving structured evidence and suggested changes."""
    issues = []
    raw_issues = proposal.get("evidence", [])
    if isinstance(raw_issues, list):
        for raw_issue in raw_issues:
            if not isinstance(raw_issue, dict):
                continue
            category = raw_issue.get("category")
            severity = raw_issue.get("severity")
            timestamp = raw_issue.get("timestamp")
            if category not in {
                "pronunciation",
                "speaker",
                "bgm",
                "silence",
                "clipping",
                "pacing",
                "repetition",
                "format",
                "other",
            }:
                continue
            if severity not in {"info", "warning", "critical"}:
                continue
            if not isinstance(timestamp, str) or not re.fullmatch(r"unknown|\d{2}:\d{2}", timestamp):
                timestamp = "unknown"

            issue_dict = {
                "category": category,
                "severity": severity,
                "timestamp": timestamp,
            }
            evidence_text = raw_issue.get("evidence")
            if isinstance(evidence_text, str) and evidence_text.strip():
                safe_ev = safe_public_text(evidence_text, fallback="", max_length=300)
                if safe_ev:
                    issue_dict["evidence"] = safe_ev
            issues.append(issue_dict)

    suggested_changes = []
    raw_suggestions = proposal.get("suggested_changes", [])
    if isinstance(raw_suggestions, list):
        for item in raw_suggestions:
            if isinstance(item, str) and item.strip():
                safe_item = safe_public_text(item, fallback="", max_length=200)
                if safe_item:
                    suggested_changes.append(safe_item)
    if not suggested_changes and issues:
        suggested_changes = list(dict.fromkeys(
            SAFE_IMPROVEMENT_BY_CATEGORY[issue["category"]]
            for issue in issues
        ))

    summary = safe_public_text(
        proposal.get("summary", ""),
        fallback="音声品質の確認が必要です。",
        max_length=200,
    )

    overall_score = proposal.get("overall_score")
    if not (isinstance(overall_score, int) and 1 <= overall_score <= 5):
        overall_score = None

    updated = dict(proposal)
    updated["summary"] = summary
    updated["overall_score"] = overall_score
    updated["evidence"] = issues[:10]
    updated["suggested_changes"] = suggested_changes[:10]
    return updated


def sanitize_public_report_tree(reports_dir: str | os.PathLike[str]) -> None:
    """Migrate previously committed QA reports onto the current public boundary."""
    root = Path(reports_dir)
    for path in sorted((root / "pending").glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            _write_json_atomic(path, sanitize_public_proposal(payload))
    for path in sorted((root / "evaluations").glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict):
            _write_json_atomic(path, public_qa_summary(payload) or {})


class AudioIssue(BaseModel):
    category: Literal[
        "pronunciation",
        "speaker",
        "bgm",
        "silence",
        "clipping",
        "pacing",
        "repetition",
        "format",
        "other",
    ]
    severity: Literal["info", "warning", "critical"]
    timestamp: str = Field(description="問題が始まるMM:SS。特定不能ならunknown。")
    evidence: str = Field(description="実際に聞こえた問題の簡潔な説明。")
    suggested_change: str = Field(description="次回生成へ適用できる具体的な改善案。")


class AudioQAAnalysis(BaseModel):
    summary: str
    overall_score: int = Field(ge=1, le=5)
    speech_clarity_score: int = Field(ge=1, le=5)
    dialogue_naturalness_score: int = Field(ge=1, le=5)
    bgm_balance_score: int = Field(ge=1, le=5)
    pacing_score: int = Field(ge=1, le=5)
    has_internal_repetition: bool
    # 音質ではなく「ニュース番組として成立していたか」。丁寧なだけで中身のない回を
    # 通してしまった 2026-09-20 の事故を、耳で聴く側からも拾うための判定。
    delivers_news: bool
    requires_human_review: bool
    issues: list[AudioIssue]


QA_PROMPT = """
この日本語AI学習ラジオを、公開後の品質監査担当として最後まで聞いてください。

【最重要監査項目：内容の堂々巡り・水増し・反復ループの検知】
- 番組内で同じ説明、同じ話題、同じ結論を言葉を変えて何度も繰り返していないか（内容ループ・堂々巡りの厳格検知）。
- 情報量が少ない話題を無理に長尺へ引き伸ばし、1回聞けば分かる話を3回も4回も繰り返す「中身のない水増し」になっていないか。
- 新しい事実や論点の展開がなく、同じ感想や相づちをループさせて時間を稼いでいる場合は、音質や発音が明瞭であっても必ず repetition カテゴリの問題（severity: warning または critical）として指摘してください。
- その場合、has_internal_repetition を true にし、requires_human_review を true（黄色信号）にし、overall_score は 3 以下（深刻なら 1〜2）に減点してください。

【最重要監査項目：ニュース番組として成立しているか】
- 聴き終えたあとに「今日何が起きたのか」を一つでも言えるか。固有名詞、数字、日付、具体的な変更点が語られているか。
- 一次情報に書かれていない事柄について「記事には書かれていません」「確認できません」「触れられていません」と述べて尺を埋めていないか。これは出典への誠実さではなく、中身の欠落です。
- 出典の種類や信頼度、取材の限界を番組内で論評していないか。この番組は記事の査読ではありません。
- 上記に当てはまる場合は delivers_news を false にし、requires_human_review を true、overall_score を 2 以下にしてください。
- 具体的な事実が語られていれば、話題が地味でも delivers_news は true です。判断するのは中身の有無であって、面白さではありません。

【最重要監査項目：対話の自然さと役割分担（一方的なインタビュー構造の検知）】
- ケンジとアミが対等な共同ホストとして会話しているか。片方が記者やインタビュアーのように延々と質問を浴びせ、もう片方が答えるだけの「一問一答インタビュー」になっていないか。
- キャスター側も一定の前提知識を持ってニュースを伝えているか（何の情報も持たない素人として質問攻めにしていないか）。
- 一方の発話がほぼすべて質問で占められているような不自然な構造があれば、dialogue_naturalness_score を 3 以下にし、category: "speaker" または "format" の問題（severity: warning または critical）として指摘し、requires_human_review を true にしてください。

【その他の音声品質評価】
- ケンジ（男性）とアミ（女性）の音声が明瞭で、途中で声が入れ替わったり急に別人の声質へ変わったりしていないか（声の入れ替わりがあれば category: "speaker", severity: "critical", requires_human_review: true にする）
- 誤読、記号の読み上げ、文の途中切れ、単語やフレーズの吃音・音声ループがないか
- BGMが声を覆っていないか、急な音量変化やクリッピングがないか
- 間、テンポ、会話の応酬が通勤中に聞きやすいか

音声から確認できない事実は推測しないでください。問題を挙げる場合はMM:SSの時刻と、
実際に聞こえた根拠を付けてください。単なる好みはinfoとし、人間の確認が必要な問題（内容ループ・水増しを含む）は
requires_human_reviewをtrueにしてください。
""".strip()


STOCK_QA_PROMPT = """
この日本語AI学習ラジオ（ストック型解説番組）を、公開後の品質監査担当として最後まで聞いてください。

【最重要監査項目：内容の堂々巡り・水増し・反復ループの検知】
- 番組内で同じ説明、同じ話題、同じ結論を言葉を変えて何度も繰り返していないか（内容ループ・堂々巡りの厳格検知）。
- 情報量が少ない話題を無理に長尺へ引き伸ばし、1回聞けば分かる話を3回も4回も繰り返す「中身のない水増し」になっていないか。
- 新しい構造や論点の展開がなく、同じ感想や相づちをループさせて時間を稼いでいる場合は、音質や発音が明瞭であっても必ず repetition カテゴリの問題（severity: warning または critical）として指摘してください。
- その場合、has_internal_repetition を true にし、requires_human_review を true（黄色信号）にし、overall_score は 3 以下（深刻なら 1〜2）に減点してください。

【最重要監査項目：ストック型解説番組として成立しているか】
- この番組は最新ニュース速報ではなく、AI統括ナレッジ・導入技術解説・普遍基礎の再解釈を扱うストック型の学習解説番組です。
- したがって、日付や時事ニュースの報道がないこと自体は正常であり、最新ニュースではないことを理由に減点したり format 問題を指摘したりしないでください。
- 代わりに、聴き終えたあとに「取り上げた概念・設計・技術の構造や、実務で使える判断軸」を一つでも持ち帰れるかを確認してください。具体例、仕組みの分解、設計上のトレードオフや見極めポイントが語られているかが評価軸です。
- 抽象的なスローガンや一般論だけを薄く繰り返している場合、または素材に書かれていないことを「記事には書かれていません」「確認できません」と述べて尺を埋めている場合は、中身の欠落として delivers_news を false、requires_human_review を true、overall_score を 2 以下にしてください。
- 具体的な仕組み・事例・判断軸が語られていれば、時事ニュースでなくても delivers_news は true にしてください（互換スキーマ上、中身の伝達成立フラグとして扱います）。

【最重要監査項目：対話の自然さと役割分担（一方的なインタビュー構造の検知）】
- ケンジとアミが対等な共同ホストとして会話しているか。片方が記者やインタビュアーのように延々と質問を浴びせ、もう片方が答えるだけの「一問一答インタビュー」になっていないか。
- キャスター側も一定の前提知識を持って解説を咀嚼しているか（何の情報も持たない素人として質問攻めにしていないか）。
- 一方の発話がほぼすべて質問で占められているような不自然な構造があれば、dialogue_naturalness_score を 3 以下にし、category: "speaker" または "format" の問題（severity: warning または critical）として指摘し、requires_human_review を true にしてください。

【その他の音声品質評価】
- ケンジ（男性）とアミ（女性）の音声が明瞭で、途中で声が入れ替わったり急に別人の声質へ変わったりしていないか（声の入れ替わりがあれば category: "speaker", severity: "critical", requires_human_review: true にする）
- 誤読、記号の読み上げ、文の途中切れ、単語やフレーズの吃音・音声ループがないか
- BGMが声を覆っていないか、急な音量変化やクリッピングがないか
- 間、テンポ、会話の応酬が通勤中に聞きやすいか

音声から確認できない事実は推測しないでください。問題を挙げる場合はMM:SSの時刻と、
実際に聞こえた根拠を付けてください。単なる好みはinfoとし、人間の確認が必要な問題（内容ループ・水増しを含む）は
requires_human_reviewをtrueにしてください。
""".strip()


def select_qa_prompt(episode_format: str | None = None) -> str:
    """Choose the QA prompt matching the broadcast format."""
    resolved = (
        episode_format
        if episode_format is not None
        else os.getenv("PODCAST_EPISODE_FORMAT", "daily")
    )
    if str(resolved or "").strip().lower() == "stock":
        return STOCK_QA_PROMPT
    return QA_PROMPT


def _infer_episode_format_from_manifest(
    episode_id: str,
    manifests_dir: str | os.PathLike[str] = "episode_manifests",
) -> str | None:
    manifest_path = Path(manifests_dir) / f"{episode_id}.json"
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if isinstance(data, dict):
        fmt = data.get("episode_format")
        if isinstance(fmt, str) and fmt.strip():
            return fmt.strip().lower()
    return None


def analyze_audio(
    client,
    model: str,
    audio_path: str | os.PathLike[str],
    *,
    episode_format: str | None = None,
) -> AudioQAAnalysis:
    uploaded = client.files.upload(file=str(audio_path))
    prompt = select_qa_prompt(episode_format)
    try:
        config_kwargs = {
            "response_mime_type": "application/json",
            "response_schema": AudioQAAnalysis,
        }
        if uses_legacy_sampling_parameters(model):
            config_kwargs["temperature"] = 0.0
        response = client.models.generate_content(
            model=model,
            contents=[uploaded, prompt],
            config=types.GenerateContentConfig(**config_kwargs),
        )
        if response.parsed:
            return response.parsed
        return AudioQAAnalysis.model_validate(json.loads(response.text))
    finally:
        try:
            client.files.delete(name=uploaded.name)
        except Exception as exc:
            print(f"[Warning] Temporary Gemini QA file cleanup failed: {type(exc).__name__}")


def run_shadow_audio_qa(
    audio_path: str | os.PathLike[str],
    model: str | None = None,
    *,
    episode_format: str | None = None,
    max_retries: int = 2,
    retry_delays: tuple[float, ...] = (10.0, 30.0),
) -> dict:
    """Return a bounded QA result. Transient errors are retried before failing safe."""
    load_dotenv()
    selected_model = normalize_gemini_model(
        model or os.getenv("GEMINI_AUDIO_QA_MODEL"), default=DEFAULT_AUDIO_QA_MODEL
    )
    if os.getenv("ENABLE_GEMINI_AUDIO_QA", "true").lower() != "true":
        return {"status": "disabled", "model": selected_model, "issues": []}

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or "YOUR_GEMINI" in api_key:
        return {
            "status": "unavailable",
            "model": selected_model,
            "error_type": "missing_api_key",
            "issues": [],
        }

    client = genai.Client(api_key=api_key)
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            analysis = analyze_audio(
                client,
                selected_model,
                audio_path,
                episode_format=episode_format,
            )
            return {
                "status": "completed",
                "model": selected_model,
                "evaluated_at": datetime.now(timezone.utc).isoformat(),
                **analysis.model_dump(),
            }
        except Exception as exc:
            last_exc = exc
            if attempt < max_retries:
                delay = retry_delays[attempt] if attempt < len(retry_delays) else retry_delays[-1]
                print(
                    f"[Warning] Gemini audio QA attempt {attempt + 1}/{max_retries + 1} "
                    f"failed ({type(exc).__name__}: {exc}). Retrying in {delay:.0f}s...",
                    flush=True,
                )
                time.sleep(delay)
            else:
                print(
                    f"[Warning] Gemini audio QA failed safely after {max_retries + 1} attempts: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )

    return {
        "status": "unavailable",
        "model": selected_model,
        "error_type": type(last_exc).__name__ if last_exc else "unknown_error",
        "issues": [],
    }


def needs_improvement_proposal(qa_result: dict) -> bool:
    if qa_result.get("status") != "completed":
        return False
    if qa_result.get("requires_human_review") or qa_result.get("has_internal_repetition"):
        return True
    if qa_result.get("delivers_news") is False:
        return True
    return any(
        issue.get("severity") in {"warning", "critical"}
        for issue in qa_result.get("issues", [])
    )


def write_improvement_proposal(
    *,
    qa_result: dict,
    episode_id: str,
    broadcast_date: str,
    reports_dir: str | os.PathLike[str],
) -> Path | None:
    if not needs_improvement_proposal(qa_result):
        return None

    directory = Path(reports_dir) / "pending"
    directory.mkdir(parents=True, exist_ok=True)
    proposal_id = f"qa-{episode_id}"
    severity_order = {"info": 0, "warning": 1, "critical": 2}
    raw_issues = qa_result.get("issues", [])
    severity = max(
        (
            issue.get("severity", "info")
            for issue in raw_issues
            if isinstance(issue, dict) and issue.get("severity") in severity_order
        ),
        key=lambda value: severity_order.get(value, 0),
        default="warning",
    )
    raw_suggested = [
        issue.get("suggested_change")
        for issue in raw_issues
        if isinstance(issue, dict) and issue.get("suggested_change")
    ]
    proposal = sanitize_public_proposal({
        "schema_version": 1,
        "proposal_id": proposal_id,
        "episode_id": episode_id,
        "broadcast_date": broadcast_date,
        "severity": severity,
        "category": "audio_quality",
        "summary": qa_result.get("summary", "音声品質の確認が必要です。"),
        "overall_score": qa_result.get("overall_score"),
        "evidence": raw_issues,
        "suggested_changes": raw_suggested,
        "safe_auto_apply": False,
        "status": "pending",
        "decision_reason": None,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "decided_at": None,
    })
    destination = directory / f"{proposal_id}.json"
    _write_json_atomic(destination, proposal)
    return destination


def write_public_evaluation(
    qa_result: dict, episode_id: str, reports_dir: str | os.PathLike[str]
) -> Path:
    """Persist only closed QA fields in the public report tree."""
    directory = Path(reports_dir) / "evaluations"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{episode_id}.json"
    payload = public_qa_summary(qa_result) or {}
    _write_json_atomic(destination, payload)
    return destination


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("audio")
    parser.add_argument("--episode-id", required=True)
    parser.add_argument("--broadcast-date", required=True)
    parser.add_argument("--reports-dir", default="quality_reports")
    parser.add_argument("--model", default=None)
    parser.add_argument("--episode-format", default=None)
    args = parser.parse_args()

    resolved_format = args.episode_format or _infer_episode_format_from_manifest(
        args.episode_id
    )
    result = run_shadow_audio_qa(
        args.audio, model=args.model, episode_format=resolved_format
    )
    proposal = write_improvement_proposal(
        qa_result=result,
        episode_id=args.episode_id,
        broadcast_date=args.broadcast_date,
        reports_dir=args.reports_dir,
    )
    write_public_evaluation(result, args.episode_id, args.reports_dir)
    print(f"Gemini audio QA status: {result.get('status')}")
    print(f"Improvement proposal: {proposal or 'none'}")


if __name__ == "__main__":
    main()
