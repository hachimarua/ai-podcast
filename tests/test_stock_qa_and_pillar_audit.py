"""Tests for stock-format Gemini Audio QA prompts and pillar fallback visibility in daily audit."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import antigravity_review_notifier
import gemini_audio_qa


class StockAudioQAPromptTests(unittest.TestCase):
    def test_select_qa_prompt_switches_for_stock_format_and_env_var(self):
        self.assertEqual(gemini_audio_qa.select_qa_prompt("stock"), gemini_audio_qa.STOCK_QA_PROMPT)
        self.assertEqual(gemini_audio_qa.select_qa_prompt("daily"), gemini_audio_qa.QA_PROMPT)
        self.assertEqual(gemini_audio_qa.select_qa_prompt("lab"), gemini_audio_qa.QA_PROMPT)

        with patch.dict(os.environ, {"PODCAST_EPISODE_FORMAT": "stock"}, clear=False):
            self.assertEqual(
                gemini_audio_qa.select_qa_prompt(), gemini_audio_qa.STOCK_QA_PROMPT
            )
        with patch.dict(os.environ, {"PODCAST_EPISODE_FORMAT": "daily"}, clear=False):
            self.assertEqual(
                gemini_audio_qa.select_qa_prompt(), gemini_audio_qa.QA_PROMPT
            )

        self.assertIn("ストック型解説番組", gemini_audio_qa.STOCK_QA_PROMPT)
        self.assertIn("最新ニュースではないことを理由に減点", gemini_audio_qa.STOCK_QA_PROMPT)

    def test_analyze_audio_passes_stock_prompt_for_stock_episodes(self):
        fake_client = MagicMock()
        uploaded = MagicMock()
        uploaded.name = "files/test-audio"
        fake_client.files.upload.return_value = uploaded
        parsed = gemini_audio_qa.AudioQAAnalysis(
            summary="構造解説が明瞭でした。",
            overall_score=5,
            speech_clarity_score=5,
            dialogue_naturalness_score=5,
            bgm_balance_score=5,
            pacing_score=5,
            has_internal_repetition=False,
            delivers_news=True,
            requires_human_review=False,
            issues=[],
        )
        fake_response = MagicMock()
        fake_response.parsed = parsed
        fake_client.models.generate_content.return_value = fake_response

        result = gemini_audio_qa.analyze_audio(
            fake_client, "gemini-3.8-flash", "dummy.mp3", episode_format="stock"
        )
        self.assertEqual(result.overall_score, 5)
        call_kwargs = fake_client.models.generate_content.call_args.kwargs
        self.assertEqual(call_kwargs["contents"][1], gemini_audio_qa.STOCK_QA_PROMPT)
        fake_client.files.delete.assert_called_once_with(name="files/test-audio")

    def test_infer_episode_format_from_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifests = Path(tmp)
            (manifests / "podcast_20261216_041803.json").write_text(
                json.dumps({"episode_id": "podcast_20261216_041803", "episode_format": "stock"}),
                encoding="utf-8",
            )
            self.assertEqual(
                gemini_audio_qa._infer_episode_format_from_manifest(
                    "podcast_20261216_041803", manifests
                ),
                "stock",
            )
            self.assertIsNone(
                gemini_audio_qa._infer_episode_format_from_manifest("missing", manifests)
            )


class PillarFallbackDailyAuditTests(unittest.TestCase):
    def test_daily_report_prompt_surfaces_pillar_fallback_and_curriculum_id(self):
        manifest = {
            "episode_id": "podcast_20261216_041803",
            "broadcast_date": "2026-12-16",
            "episode_format": "stock",
            "publish_status": "published",
            "public_topic": "最小権限の原則と認証情報の安全な隔離",
            "deterministic_checks": {
                "scheduled_format": "stock",
                "format_fallback_reason": None,
                "scheduled_pillar": "adopted_tech",
                "pillar": "orchestrator",
                "pillar_fallback_reason": "no_adopted_tech_stock",
                "curriculum_id": "orch-04",
                "audio_quality": {"passed": True, "duration_seconds": 360.0},
                "script_length": {"passed": True, "character_count": 2400},
                "degradations": [],
            },
            "gemini_qa_summary": {
                "status": "completed",
                "overall_score": 5,
                "requires_human_review": False,
                "issues": [],
            },
        }
        prompt = antigravity_review_notifier.build_daily_report_prompt(
            manifest,
            None,
            Path("/tmp/workspace"),
            "2026-12-16",
            delivery={"status": "reachable", "episode_present": True},
            workflow={"status": "reachable", "needed_recovery": False},
        )
        self.assertIn('"scheduled_pillar": "adopted_tech"', prompt)
        self.assertIn('"scheduled_pillar_label": "柱② 導入技術解説"', prompt)
        self.assertIn('"pillar": "orchestrator"', prompt)
        self.assertIn('"pillar_label": "柱① AI統括ナレッジ"', prompt)
        self.assertIn('"pillar_fallback_reason": "no_adopted_tech_stock"', prompt)
        self.assertIn("導入技術", prompt)
        self.assertIn('"curriculum_id": "orch-04"', prompt)
        self.assertIn("`pillar_fallback_reason_label`", prompt)


if __name__ == "__main__":
    unittest.main()
