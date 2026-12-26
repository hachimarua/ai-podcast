"""Tests for the cloud-native private GitHub learning store and manifest review aggregation."""

from __future__ import annotations

import asyncio
import io
import json
import os
import tarfile
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import api_client
import episode_formats
import episode_history
import learning_store
import main as pipeline_main
from tests.test_three_pillars_renewal import _sample_stock_script


def _build_tarball(files: dict[str, str], root_dir: str = "owner-notes-abc123") -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel_path, content in files.items():
            raw = content.encode("utf-8")
            info = tarfile.TarInfo(name=f"{root_dir}/{rel_path}")
            info.size = len(raw)
            tar.addfile(info, io.BytesIO(raw))
    return buf.getvalue()


class CloudLearningStoreUnitTests(unittest.TestCase):
    def test_parse_filters_clinical_non_radio_and_secrets(self):
        valid = (
            "---\n"
            'id: "3fb142da-1972-8176-9e09-c6a843752009"\n'
            'title: "RCE（遠隔コード実行）"\n'
            'category: "基礎"\n'
            "ai_radio: true\n"
            'learned_at: "2026-10-16"\n'
            "initial_review_count: 2\n"
            'initial_last_reviewed: "2026-10-23"\n'
            "---\n\n# RCE\n入力検証とサンドボックスで防ぐ。\n"
        )
        parsed = learning_store.parse_learning_note_markdown(valid, path="notes/rce.md")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["id"], "3fb142da-1972-8176-9e09-c6a843752009")
        self.assertEqual(parsed["name"], "RCE（遠隔コード実行）")
        self.assertEqual(parsed["category"], "基礎")
        self.assertEqual(parsed["review_count"], 2)
        self.assertEqual(parsed["last_reviewed"], "2026-10-23")
        self.assertEqual(parsed["source"], "cloud_github")

        ready_adopted = (
            "---\n"
            'id: "note-cas"\n'
            'title: "CASロック"\n'
            'category: "導入技術"\n'
            'ai_radio: "ready"\n'
            "---\n\n二重発火を防ぐ。\n"
        )
        parsed_adopted = learning_store.parse_learning_note_markdown(ready_adopted, path="notes/cas.md")
        self.assertIsNotNone(parsed_adopted)
        self.assertEqual(parsed_adopted["category"], "導入技術")

        clinical_note = "---\nai_radio: true\nclinical: true\ntitle: \"患者メモ\"\n---\n\n本文\n"
        self.assertIsNone(learning_store.parse_learning_note_markdown(clinical_note, path="notes/c.md"))

        disabled_note = "---\nai_radio: false\ntitle: \"下書き\"\n---\n\n本文\n"
        self.assertIsNone(learning_store.parse_learning_note_markdown(disabled_note, path="notes/d.md"))

        secret_note = "---\nai_radio: true\ntitle: \"秘密\"\n---\n\ngithub_pat_" + ("A" * 55) + "\n"
        self.assertIsNone(learning_store.parse_learning_note_markdown(secret_note, path="notes/s.md"))

    def test_load_terms_from_tarball_skips_readme_and_non_notes(self):
        tar_bytes = _build_tarball(
            {
                "README.md": "# Repo readme\n",
                "notes/README.md": "# Notes readme\n",
                "notes/_draft.md": "---\nai_radio: true\n---\n\nignored\n",
                "notes/2026-12-01_a.md": "---\nid: \"id-a\"\ntitle: \"Queue\"\nai_radio: true\n---\n\nFIFO構造。\n",
                "notes/2026-12-02_b.md": "---\nid: \"id-b\"\ntitle: \"CAS\"\ncategory: \"導入技術\"\nai_radio: true\n---\n\n排他制御。\n",
                "other/2026-12-03_c.md": "---\nid: \"id-c\"\ntitle: \"Other\"\nai_radio: true\n---\n\n別フォルダ。\n",
            }
        )
        terms = learning_store.load_terms_from_tarball_bytes(tar_bytes, notes_prefix="notes")
        self.assertEqual([t["id"] for t in terms], ["id-a", "id-b"])
        self.assertEqual(terms[1]["category"], "導入技術")

    def test_apply_manifest_review_history_preserves_baseline_and_counts_new_episodes(self):
        term_key = episode_history.stable_term_key("id-rce")
        terms = [
            {
                "id": "id-rce",
                "name": "RCE",
                "content": "解説",
                "category": "基礎",
                "initial_review_count": 2,
                "initial_last_reviewed": "2026-10-23",
            },
            {
                "id": "id-new",
                "name": "CASロック",
                "content": "解説",
                "category": "導入技術",
                "initial_review_count": 0,
                "initial_last_reviewed": None,
            },
        ]
        manifests = [
            # Pre-migration broadcast: must NOT be double-counted on top of initial_review_count=2
            {"broadcast_date": "2026-10-23", "publish_status": "published", "selected_term_keys": [term_key]},
            # Post-migration broadcast: MUST increment review_count to 3
            {"broadcast_date": "2026-12-12", "publish_status": "published", "selected_term_keys": [term_key]},
            # Withdrawn broadcast: ignored
            {"broadcast_date": "2026-12-15", "publish_status": "withdrawn", "selected_term_keys": [term_key]},
            # Brand new note broadcast
            {
                "broadcast_date": "2026-12-09",
                "publish_status": "published",
                "selected_term_keys": [episode_history.stable_term_key("id-new")],
            },
        ]
        enriched = learning_store.apply_manifest_review_history(terms, manifests)
        self.assertEqual(enriched[0]["review_count"], 3)
        self.assertEqual(enriched[0]["last_reviewed"], "2026-12-12")
        self.assertEqual(enriched[1]["review_count"], 1)
        self.assertEqual(enriched[1]["last_reviewed"], "2026-12-09")

    def test_fetch_sanitizes_private_repo_name_on_http_error(self):
        with patch.object(
            learning_store,
            "request_bytes",
            side_effect=api_client.ExternalServiceError(
                "External download returned HTTP 404: GET https://api.github.com/repos/example-owner/secret-private-repo/tarball/main"
            ),
        ):
            with self.assertRaises(api_client.ExternalServiceError) as ctx:
                learning_store.fetch_github_learning_terms(
                    repo="example-owner/secret-private-repo",
                    token="ghp_dummy_token_value",
                )
        self.assertIn("HTTP 404", str(ctx.exception))
        self.assertNotIn("secret-private-repo", str(ctx.exception))

    def test_select_cloud_terms_picks_least_reviewed_in_category(self):
        tar_bytes = _build_tarball(
            {
                "notes/a.md": "---\nid: \"id-1\"\ntitle: \"Alpha\"\ncategory: \"基礎\"\nai_radio: true\ninitial_review_count: 3\ninitial_last_reviewed: \"2026-11-01\"\n---\n\n内容A\n",
                "notes/b.md": "---\nid: \"id-2\"\ntitle: \"Beta\"\ncategory: \"基礎\"\nai_radio: true\ninitial_review_count: 1\ninitial_last_reviewed: \"2026-10-01\"\n---\n\n内容B\n",
                "notes/c.md": "---\nid: \"id-3\"\ntitle: \"Gamma\"\ncategory: \"導入技術\"\nai_radio: true\n---\n\n内容C\n",
            }
        )
        with (
            patch.dict(
                os.environ,
                {
                    "LEARNING_SOURCE_REPO": "example-owner/example-notes",
                    "LEARNING_SOURCE_TOKEN": "test-token",
                },
                clear=False,
            ),
            patch.object(learning_store, "request_bytes", return_value=tar_bytes),
        ):
            picked_fund = learning_store.select_cloud_terms_for_review(
                1,
                category="基礎",
                recent_manifests=[],
                all_manifests=[],
            )
            picked_adopted = learning_store.select_cloud_terms_for_review(
                1,
                category="導入技術",
                recent_manifests=[],
                all_manifests=[],
            )
        self.assertEqual([t["id"] for t in picked_fund], ["id-2"])
        self.assertEqual([t["id"] for t in picked_adopted], ["id-3"])

    def test_select_cloud_terms_skips_cross_pillar_recent_concept_overlap(self):
        tar_bytes = _build_tarball(
            {
                "notes/a.md": "---\nid: \"id-fc\"\ntitle: \"Fail-Open/Fail-Closed\"\ncategory: \"基礎\"\nai_radio: true\ninitial_review_count: 0\n---\n\n障害設計。\n",
                "notes/b.md": "---\nid: \"id-ser\"\ntitle: \"シリアライゼーション\"\ncategory: \"基礎\"\nai_radio: true\ninitial_review_count: 1\n---\n\n直列化。\n",
            }
        )
        recent_manifests = [
            {
                "broadcast_date": "2026-12-06",
                "publish_status": "published",
                "primary_topic": "Fail-Open/Fail-ClosedとAI時代の失敗設計",
                "selected_term_keys": [],
            }
        ]
        with (
            patch.dict(
                os.environ,
                {
                    "LEARNING_SOURCE_REPO": "example-owner/example-notes",
                    "LEARNING_SOURCE_TOKEN": "test-token",
                },
                clear=False,
            ),
            patch.object(learning_store, "request_bytes", return_value=tar_bytes),
        ):
            picked = learning_store.select_cloud_terms_for_review(
                1,
                category="基礎",
                recent_manifests=recent_manifests,
                all_manifests=recent_manifests,
            )
        self.assertEqual([t["id"] for t in picked], ["id-ser"])


class CloudStorePipelineIntegrationTests(unittest.TestCase):
    def test_saturday_stock_uses_cloud_store_and_skips_notion_writeback(self):
        saturday = datetime(2026, 12, 12, 4, 20, tzinfo=episode_formats.JST)
        tar_bytes = _build_tarball(
            {
                "notes/2026-08-30_fail_open.md": (
                    "---\n"
                    'id: "3cc142da-1972-81d7-8065-cce484974d95"\n'
                    'title: "Fail-Open/Fail-Closed"\n'
                    'category: "基礎"\n'
                    "ai_radio: true\n"
                    "initial_review_count: 2\n"
                    'initial_last_reviewed: "2026-10-08"\n'
                    "---\n\n安全性と可用性のバランス。\n"
                )
            }
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifests_dir = root / "episode_manifests"
            episodes_dir = root / "episodes"
            manifests_dir.mkdir()
            episodes_dir.mkdir()
            fake_mp3 = episodes_dir / "podcast_20261212_042000.mp3"

            async def fake_synth(script_path, output_path, speech_rate="+10%"):
                Path(output_path).write_bytes(b"fake-mp3-data")
                return True

            def fake_archive(now=None):
                fake_mp3.write_bytes(b"fake-mp3-data")
                return fake_mp3.name

            fake_mp3_info = MagicMock()
            fake_mp3_info.info.length = 350.0
            audio_ok = {
                "passed": True,
                "issues": [],
                "warnings": [],
                "duration_seconds": 350.0,
                "target_duration_seconds": 360.0,
                "duration_headroom_seconds": 190.0,
                "long_duration_warning": False,
                "mean_volume_db": -17.0,
                "max_volume_db": -1.0,
                "long_silence_seconds": 0.0,
                "long_silence_ratio": 0.0,
                "file_size_bytes": 13,
            }
            notion_updates = []

            class FixedDateTime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return saturday if tz is None else saturday.astimezone(tz)

            env_patch = {
                "GITHUB_ACTIONS": "true",
                "PODCAST_EPISODE_FORMAT": "stock",
                "PODCAST_PILLAR": "auto",
                "GEMINI_MODEL_NAME": "",
                "LEARNING_SOURCE_REPO": "example-owner/example-notes",
                "LEARNING_SOURCE_TOKEN": "test-token",
                "NOTION_INBOX_OUTCOME": "success",
            }
            with (
                patch.dict(os.environ, env_patch, clear=False),
                patch.object(pipeline_main, "__file__", str(root / "main.py")),
                patch.object(pipeline_main, "datetime", FixedDateTime),
                patch.object(learning_store, "request_bytes", return_value=tar_bytes),
                patch.object(pipeline_main, "collect_latest_news", return_value=[]),
                patch.object(pipeline_main, "generate_radio_script", return_value=_sample_stock_script("Fail-OpenとFail-Closed")),
                patch.object(pipeline_main, "synthesize_podcast", new=AsyncMock(side_effect=fake_synth)),
                patch.object(pipeline_main, "require_audio_quality", return_value=audio_ok),
                patch.object(pipeline_main, "run_shadow_audio_qa", return_value={"status": "disabled", "issues": []}),
                patch.object(pipeline_main, "archive_today_podcast", side_effect=fake_archive),
                patch.object(pipeline_main, "MP3", return_value=fake_mp3_info),
                patch.object(pipeline_main, "generate_podcast_rss"),
                patch.object(pipeline_main, "update_term_review_status", side_effect=lambda *a: notion_updates.append(a)),
            ):
                asyncio.run(pipeline_main.async_main())

            manifest = json.loads(next(manifests_dir.glob("*.json")).read_text(encoding="utf-8"))
            self.assertEqual(manifest["deterministic_checks"]["pillar"], "fundamentals")
            self.assertEqual(
                manifest["selected_term_keys"],
                [episode_history.stable_term_key("3cc142da-1972-81d7-8065-cce484974d95")],
            )
            self.assertEqual(notion_updates, [])


if __name__ == "__main__":
    unittest.main()
