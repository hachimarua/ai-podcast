"""Tests for the 3-pillar stock podcast renewal, category intake, and 3x/week schedule."""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import antigravity_review_notifier
import antigravity_sidecar_runner
import api_client
import episode_formats
import episode_history
import gemini_models
import idempotency
import main as pipeline_main
import notion_helper
import obsidian_inbox_adapter
import podcast_generator
import process_inbox
import script_generator
import stock_pillars
from scripts import save_learning_note


def _sample_stock_script(title: str = "AI統括者の仕様書設計とEvals") -> str:
    lines = [
        f"{script_generator.PUBLIC_TITLE_PREFIX}{title}",
        "シュン：おはようございます、ai podcastsです。ナビゲーターのシュンです。",
        "メイ：解説担当のメイです。よろしくお願いします。",
        "シュン：今回はAIチームを統括する立場として押さえておきたい仕様書設計の最小単位を掘り下げます。ここが曖昧だと自律エージェントへの委譲でどんな手戻りが起きるのか見ていきましょう。",
        "メイ：結論から言うと、実装手順を細かく書くのではなく、目的と触ってよい境界と機械判定できる完了条件の三つを先に定義することが要になります。",
        "シュン：たとえば建築の現場でも、大工さんに釘を打つ角度まで指示するのではなく、図面と耐震基準と検査項目を先に渡して現場の自律判断に任せますよね。",
        "メイ：まさに同じ構造です。エージェントにテストや検証条件を先に渡しておけば、自律的に試行錯誤しながら品質を揃えてくれます。",
        "シュン：一方で実務でありがちな落とし穴として、完了条件が曖昧なまま大量の差分が返ってきたり、テストを通すために仕様側が勝手に緩められたりする失敗モードがあります。",
        "メイ：そこで統括者が検収するときは、コードの全行を読むのではなく、仕様の意図との一致、境界条件の扱い、戻せない副作用の有無の三点を確認します。",
        "シュン：さらに変更前の状態へすぐ戻せるロールバック経路があるかをチェックしておけば、仮に想定外が起きても安全に復旧できますね。",
        "メイ：細部の実装はエージェントと自動テストの反復に任せて、人間は境界とリスクの管理に集中するのが統括者の役割です。",
        "シュン：明日の指示出しで即使える判断基準を一つに絞ると、目的と禁止境界と機械判定できる完了条件の三点セットを渡してから委譲することですね。",
        "メイ：ぜひ次のタスク依頼から試してみてください。",
        "シュン：今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。",
    ]
    body = "\n".join(lines)
    # Pad naturally to comfortably pass stock hard_character_min (1200) without triggering repetition gate.
    filler_turns = [
        "メイ：補足として、既存リポジトリの前提や変更禁止ファイルを冒頭に一行添えるだけで、無関係なファイルへの波及を大きく減らせます。",
        "シュン：特に自動デプロイや外部連携を含む領域では、触ってよい範囲を明示する効果がそのまま安全マージンになりますね。",
        "メイ：はい。さらに一度の依頼を一つのプルリクエスト相当の粒度に区切ると、コンテキストの劣化を防ぎつつ人間の検収も数分で終わります。",
        "シュン：大きな改修を丸ごと頼むより、設計合意と小さな実装単位の積み上げに分ける方が結果的に速く安定しますね。",
        "メイ：例外や空データ時の挙動をテストケースとして先に指定しておくと、親切心でエラーを握りつぶす意図しないフェイルオープンも防げます。",
        "シュン：モデルやコストの観点でも、仕様が明確だと無駄な試行錯誤ループが減るため、思考トークンの消費も自然と安定します。",
        "メイ：最後に、作業完了の報告形式として確認済みの事実と未確認の項目を分けて出してもらうと、次の判断がぐっと速くなります。",
        "シュン：仕組み化できるチェックは自動テストへ寄せ、人間は境界と優先順位の判断に集中するのが長く続けるコツですね。",
    ]
    # Insert filler turns right before the closing line.
    return "\n".join(lines[:-2] + filler_turns + lines[-2:])


class CurriculumAndPillarSelectionTests(unittest.TestCase):
    def test_curriculum_file_loads_36_unique_topics_without_private_paths(self):
        topics = stock_pillars.load_orchestrator_curriculum()
        self.assertGreaterEqual(len(topics), 30)
        ids = [t.id for t in topics]
        self.assertEqual(len(ids), len(set(ids)))
        raw = stock_pillars.CURRICULUM_PATH.read_text(encoding="utf-8")
        self.assertNotIn("/Users/", raw)

    def test_resolve_pillar_maps_monday_wednesday_saturday(self):
        mon = datetime(2026, 12, 7, 4, 20, tzinfo=episode_formats.JST)
        tue = datetime(2026, 12, 8, 4, 20, tzinfo=episode_formats.JST)
        wed = datetime(2026, 12, 9, 4, 20, tzinfo=episode_formats.JST)
        sat = datetime(2026, 12, 12, 4, 20, tzinfo=episode_formats.JST)

        self.assertEqual(stock_pillars.resolve_pillar(mon), "orchestrator")
        self.assertEqual(stock_pillars.resolve_pillar(wed), "adopted_tech")
        self.assertEqual(stock_pillars.resolve_pillar(sat), "fundamentals")
        self.assertEqual(stock_pillars.resolve_pillar(tue), "orchestrator")
        self.assertEqual(
            stock_pillars.resolve_pillar(tue, override="fundamentals"), "fundamentals"
        )
        self.assertEqual(
            stock_pillars.resolve_pillar(
                mon, override="fundamentals", existing_pillar="adopted_tech"
            ),
            "adopted_tech",
        )

    def test_curriculum_rotation_advances_through_unused_topics_and_wraps(self):
        topics = stock_pillars.load_orchestrator_curriculum()
        first = stock_pillars.select_curriculum_topic(topics, [])
        self.assertEqual(first.id, topics[0].id)

        used_first = [
            {
                "primary_topic": first.title,
                "deterministic_checks": {"curriculum_id": first.id},
            }
        ]
        second = stock_pillars.select_curriculum_topic(
            topics, used_first, recent_manifests=used_first
        )
        self.assertEqual(second.id, topics[1].id)

        all_used_once = [
            {"primary_topic": t.title, "deterministic_checks": {"curriculum_id": t.id}}
            for t in topics
        ]
        wrapped = stock_pillars.select_curriculum_topic(
            topics, all_used_once, recent_manifests=all_used_once[-3:]
        )
        self.assertEqual(wrapped.id, topics[0].id)

    def test_curriculum_selection_avoids_cross_pillar_concept_overlap_and_same_domain(self):
        topics = stock_pillars.load_orchestrator_curriculum()
        # Simulate 12/06 fundamentals Fail-Open/Fail-Closed + 12/09 orch-01 + 12/14 orch-02.
        # orch-03 ("親切な握りつぶし" / "意図しないフェイルオープン") overlaps Fail-Closed, so it must be deferred.
        recent_manifests = [
            {
                "broadcast_date": "2026-12-14",
                "publish_status": "published",
                "primary_topic": "見かけのグリーンを防ぐAI時代の回帰テスト設計",
                "deterministic_checks": {"pillar": "orchestrator", "curriculum_id": "orch-02"},
            },
            {
                "broadcast_date": "2026-12-12",
                "publish_status": "published",
                "primary_topic": "Queueの基本から学ぶAI自動化の詰まりと課金暴走の防ぎ方",
                "deterministic_checks": {"pillar": "fundamentals"},
            },
            {
                "broadcast_date": "2026-12-09",
                "publish_status": "published",
                "primary_topic": "AIエージェントに渡す仕様書の最小単位：目的・境界・完了条件",
                "deterministic_checks": {"pillar": "orchestrator", "curriculum_id": "orch-01"},
            },
            {
                "broadcast_date": "2026-12-06",
                "publish_status": "published",
                "primary_topic": "Fail-Open/Fail-ClosedとAI時代の失敗設計",
                "deterministic_checks": {"pillar": "fundamentals"},
            },
        ]
        chosen = stock_pillars.select_curriculum_topic(
            topics, recent_manifests, recent_manifests=recent_manifests
        )
        self.assertNotEqual(chosen.id, "orch-03")
        self.assertEqual(chosen.id, "orch-04")

        # Same-domain avoidance: if last orchestrator episode was orch-04 (セキュリティ境界),
        # and orch-10 (セキュリティ境界) vs orch-11 (モデル・コスト戦略) are tied, prefer non-same domain.
        subset = [t for t in topics if t.id in {"orch-04", "orch-10", "orch-11"}]
        after_sec = [
            {
                "broadcast_date": "2026-12-16",
                "publish_status": "published",
                "primary_topic": "最小権限の原則",
                "deterministic_checks": {"pillar": "orchestrator", "curriculum_id": "orch-04"},
            }
        ]
        next_topic = stock_pillars.select_curriculum_topic(
            subset, after_sec, recent_manifests=after_sec
        )
        self.assertEqual(next_topic.id, "orch-11")

    def test_choose_adopted_tech_fallback_pillar_alternates_after_orchestrator(self):
        self.assertEqual(stock_pillars.choose_adopted_tech_fallback_pillar([]), "orchestrator")
        after_orch = [
            {
                "publish_status": "published",
                "deterministic_checks": {"pillar": "orchestrator"},
            }
        ]
        self.assertEqual(
            stock_pillars.choose_adopted_tech_fallback_pillar(after_orch), "fundamentals"
        )
        after_fund = [
            {
                "publish_status": "published",
                "deterministic_checks": {"pillar": "fundamentals"},
            }
        ]
        self.assertEqual(
            stock_pillars.choose_adopted_tech_fallback_pillar(after_fund), "orchestrator"
        )

    def test_pick_supporting_news_returns_at_most_one_matching_article(self):
        items = [
            {"source": "Blog A", "title": "Unrelated coffee recipe", "content": "beans", "evidence_role": "reporting"},
            {"source": "Blog B", "title": "Agent Evals in Production", "content": "eval regression quality", "evidence_role": "reporting"},
            {"source": "Official", "title": "Eval harness guide", "content": "eval regression quality", "evidence_role": "official"},
        ]
        picked = stock_pillars.pick_supporting_news(("eval", "regression", "quality"), items, max_items=1)
        self.assertEqual(len(picked), 1)
        self.assertEqual(picked[0]["source"], "Official")
        self.assertEqual(stock_pillars.pick_supporting_news(("nonexistent",), items, max_items=1), [])


class NotionCategoryAndIntakeTests(unittest.TestCase):
    def test_select_terms_filters_by_category_and_treats_unset_as_fundamentals(self):
        terms = [
            {"id": "t1", "name": "Fail-Open", "review_count": 0, "last_reviewed": None},
            {"id": "t2", "name": "Cloudflare D1 CAS Lock", "review_count": 0, "last_reviewed": None, "category": "導入技術"},
            {"id": "t3", "name": "Queue", "review_count": 1, "last_reviewed": None, "category": "基礎"},
        ]
        with (
            patch.object(notion_helper, "fetch_notion_terms", return_value=terms),
            patch.object(notion_helper, "is_notion_configured", return_value=False),
        ):
            adopted = notion_helper.select_terms_for_review(1, category="導入技術")
            fundamentals = notion_helper.select_terms_for_review(2, category="基礎")

        self.assertEqual([t["id"] for t in adopted], ["t2"])
        self.assertEqual([t["id"] for t in fundamentals], ["t1", "t3"])

    def test_save_note_obsidian_adapter_and_inbox_roundtrip_category(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            (vault / "20_Dev_開発" / "Learning").mkdir(parents=True)
            clip = "# 【導入技術】CASロックによる排他制御\n\n並列実行の二重発火を防ぐ設計。"
            saved = save_learning_note.save_note(clip, vault=vault, today=date(2026, 12, 7))
            raw_md = saved.read_text(encoding="utf-8")
            self.assertIn("category: 導入技術", raw_md)
            self.assertIn("# CASロックによる排他制御", raw_md)

            notes = obsidian_inbox_adapter.scan_promoted_notes(vault)
            self.assertEqual(len(notes), 1)
            self.assertIn("種別: 導入技術", notes[0].content)
            self.assertEqual(
                process_inbox.extract_promoted_category(notes[0].content),
                "導入技術",
            )
            study_date, body = process_inbox.split_promoted_note(notes[0].content)
            self.assertEqual(study_date, "2026-12-07")
            self.assertNotIn("種別:", body)
            self.assertIn("並列実行の二重発火", body)


class StockPromptAndRssTests(unittest.TestCase):
    def test_stock_prompt_separates_title_notation_from_spoken_katakana(self):
        spec = episode_formats.load_episode_formats().formats["stock"]
        sys_inst = script_generator.build_system_instruction("stock", spec, pillar="orchestrator")
        self.assertIn("タイトル表記とセリフ読み上げ表記の分離", sys_inst)
        self.assertIn("出演キャラクターと対話設計（持ち寄り勉強会形式）", sys_inst)
        self.assertIn("事故ケーススタディ型", sys_inst)

        topics = stock_pillars.load_orchestrator_curriculum()
        prompt = script_generator.build_prompt_content(
            [],
            [],
            [],
            episode_format="stock",
            spec=spec,
            pillar="orchestrator",
            curriculum_topic=topics[0],
        )
        self.assertIn(topics[0].title, prompt)
        self.assertIn("カタカナ化せず", prompt)

    def test_rss_metadata_labels_each_pillar_and_preserves_legacy_formats(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            manifests = base / "episode_manifests"
            manifests.mkdir()
            for ep_id, fmt, pillar, topic in [
                ("podcast_20261207_041700", "stock", "orchestrator", "仕様書設計の最小単位"),
                ("podcast_20261209_041700", "stock", "adopted_tech", "CASロックの仕組み"),
                ("podcast_20261212_041700", "stock", "fundamentals", "Fail-OpenとFail-Closed"),
                ("podcast_20261110_041844", "daily", None, "旧Daily回"),
            ]:
                payload = {
                    "episode_id": ep_id,
                    "episode_format": fmt,
                    "public_topic": topic,
                    "publish_status": "published",
                    "deterministic_checks": {"pillar": pillar} if pillar else {},
                }
                (manifests / f"{ep_id}.json").write_text(
                    json.dumps(payload, ensure_ascii=False), encoding="utf-8"
                )

            m1 = podcast_generator._manifest_episode_metadata(str(base), "podcast_20261207_041700.mp3")
            m2 = podcast_generator._manifest_episode_metadata(str(base), "podcast_20261209_041700.mp3")
            m3 = podcast_generator._manifest_episode_metadata(str(base), "podcast_20261212_041700.mp3")
            m4 = podcast_generator._manifest_episode_metadata(str(base), "podcast_20261110_041844.mp3")

            self.assertEqual(m1["title"], "AI統括ナレッジ｜仕様書設計の最小単位")
            self.assertEqual(m2["title"], "導入技術解説｜CASロックの仕組み")
            self.assertEqual(m3["title"], "普遍基礎の再解釈｜Fail-OpenとFail-Closed")
            self.assertEqual(m4["title"], "Daily Brief｜旧Daily回")

    def test_archive_today_podcast_creates_new_guid_when_existing_today_is_withdrawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            episodes_dir = base / "episodes"
            manifests_dir = base / "episode_manifests"
            episodes_dir.mkdir()
            manifests_dir.mkdir()
            (base / "todays_podcast.mp3").write_bytes(b"new-audio")
            old_mp3 = episodes_dir / "podcast_20261216_041803.mp3"
            old_mp3.write_bytes(b"withdrawn-audio")
            (manifests_dir / "podcast_20261216_041803.json").write_text(
                json.dumps({"episode_id": "podcast_20261216_041803", "publish_status": "withdrawn"}),
                encoding="utf-8",
            )
            fake_now = datetime(2026, 12, 16, 11, 30, 0, tzinfo=episode_formats.JST)
            with patch.object(podcast_generator, "__file__", str(base / "podcast_generator.py")):
                archived = podcast_generator.archive_today_podcast(now=fake_now)

            self.assertEqual(archived, "podcast_20261216_113000.mp3")
            self.assertEqual(old_mp3.read_bytes(), b"withdrawn-audio")
            self.assertEqual((episodes_dir / "podcast_20261216_113000.mp3").read_bytes(), b"new-audio")


class ScheduleAndNotifierWeeklyTests(unittest.TestCase):
    def test_idempotency_enforces_three_day_schedule_when_flagged(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = tmp_path / "auto_generation.json"
            cfg.write_text(
                json.dumps({"paused": False, "schedule_weekdays": ["monday", "wednesday", "saturday"]}),
                encoding="utf-8",
            )
            gh_out = tmp_path / "out.txt"
            # 2026-12-08 is Tuesday (off-schedule)
            rc = idempotency.main(
                [
                    "--manifests-dir", str(tmp_path / "m"),
                    "--episodes-dir", str(tmp_path / "e"),
                    "--feed-path", str(tmp_path / "feed.xml"),
                    "--date", "2026-12-08",
                    "--pause-config", str(cfg),
                    "--enforce-schedule-weekdays",
                    "--github-output", str(gh_out),
                ]
            )
            self.assertEqual(rc, 0)
            output = gh_out.read_text(encoding="utf-8")
            self.assertIn("skip=true", output)
            self.assertIn("off_schedule=true", output)

            # 2026-12-09 is Wednesday (scheduled)
            gh_out2 = tmp_path / "out2.txt"
            rc2 = idempotency.main(
                [
                    "--manifests-dir", str(tmp_path / "m"),
                    "--episodes-dir", str(tmp_path / "e"),
                    "--feed-path", str(tmp_path / "feed.xml"),
                    "--date", "2026-12-09",
                    "--pause-config", str(cfg),
                    "--enforce-schedule-weekdays",
                    "--github-output", str(gh_out2),
                ]
            )
            self.assertEqual(rc2, 0)
            self.assertIn("skip=false", gh_out2.read_text(encoding="utf-8"))

    def test_notifier_silences_missing_alerts_on_off_schedule_weekdays(self):
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp) / "workspace"
            (workspace / ".git").mkdir(parents=True)
            (workspace / "config").mkdir(parents=True)
            (workspace / "config" / "auto_generation.json").write_text(
                json.dumps({"paused": False, "schedule_weekdays": ["monday", "wednesday", "saturday"]}),
                encoding="utf-8",
            )
            state_path = Path(tmp) / "state" / "notifier.json"
            native_calls = []
            with (
                patch.object(antigravity_review_notifier, "fetch_latest_manifest", return_value=None),
                patch.object(
                    antigravity_review_notifier,
                    "_run",
                    side_effect=antigravity_review_notifier.NotifierError("no git"),
                ),
            ):
                # 2026-12-08 is Tuesday (off-schedule)
                created = antigravity_review_notifier.notify_daily_report(
                    workspace,
                    state_path,
                    report_date="2026-12-08",
                    native_notifier=lambda t, m: native_calls.append((t, m)),
                )

            self.assertEqual(created, 0)
            self.assertEqual(native_calls, [])
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["daily_reports"]["off_schedule:2026-12-08"]["verdict"], "配信予定なし")
            self.assertFalse(
                antigravity_sidecar_runner.same_day_audit_is_unsettled(
                    state_path, datetime(2026, 12, 8, 12, 0).astimezone()
                )
            )

    def test_workflow_and_auto_generation_config_match_renewal_plan(self):
        cfg = json.loads(Path("config/auto_generation.json").read_text(encoding="utf-8"))
        self.assertFalse(cfg["paused"])
        self.assertEqual(cfg["schedule_weekdays"], ["monday", "wednesday", "saturday"])

        workflow = Path(".github/workflows/podcast.yml").read_text(encoding="utf-8")
        self.assertIn("- cron: '27 19 * * 0,2,5'", workflow)
        self.assertIn('PODCAST_EPISODE_FORMAT: "stock"', workflow)
        self.assertIn('GEMINI_MODEL_NAME: "gemini-4-neon"', workflow)
        self.assertIn('GEMINI_AUDIO_QA_MODEL: "gemini-helium"', workflow)
        self.assertIn("--enforce-schedule-weekdays", workflow)
        self.assertIn("LEARNING_SOURCE_REPO: ${{ secrets.LEARNING_SOURCE_REPO }}", workflow)
        self.assertIn("LEARNING_SOURCE_TOKEN: ${{ secrets.LEARNING_SOURCE_TOKEN }}", workflow)
        self.assertNotIn("process_inbox.py", workflow)
        self.assertNotIn("NOTION_API_KEY", workflow)
        self.assertEqual(gemini_models.DEFAULT_SCRIPT_GEMINI_MODEL, "gemini-4-neon")
        self.assertEqual(gemini_models.DEFAULT_GEMINI_MODEL, "gemini-helium")
        self.assertFalse(gemini_models.uses_legacy_sampling_parameters("gemini-4-neon"))
        self.assertFalse(gemini_models.uses_legacy_sampling_parameters("gemini-helium"))


class StockPipelineIntegrationTests(unittest.TestCase):
    def _run_stock_pipeline(
        self,
        *,
        fixed_dt: datetime,
        notion_terms: list[dict],
        rss_raises: bool = False,
        select_terms_raises: Exception | None = None,
        extra_env: dict[str, str] | None = None,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifests_dir = root / "episode_manifests"
            episodes_dir = root / "episodes"
            manifests_dir.mkdir()
            episodes_dir.mkdir()
            fake_mp3 = episodes_dir / f"podcast_{fixed_dt.strftime('%Y%m%d_%H%M%S')}.mp3"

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
            captured_script_calls = []

            def fake_generate(*args, **kwargs):
                captured_script_calls.append({"args": args, "kwargs": kwargs})
                return _sample_stock_script()

            news_side_effect = RuntimeError("rss outage") if rss_raises else []
            updated_terms = []

            class FixedDateTime(datetime):
                @classmethod
                def now(cls, tz=None):
                    return fixed_dt if tz is None else fixed_dt.astimezone(tz)

            env_patch = {
                "GITHUB_ACTIONS": "true",
                "PODCAST_EPISODE_FORMAT": "stock",
                "PODCAST_PILLAR": "auto",
                "GEMINI_MODEL_NAME": "",
                "NOTION_INBOX_OUTCOME": "success",
            }
            if extra_env:
                env_patch.update(extra_env)
            if select_terms_raises is not None:
                terms_side_effect = select_terms_raises
            else:
                terms_side_effect = lambda count, **kw: [
                    t for t in notion_terms
                    if kw.get("category") is None or notion_helper.normalize_term_category(t.get("category")) == notion_helper.normalize_term_category(kw.get("category"))
                ][:count]
            with (
                patch.dict(os.environ, env_patch, clear=False),
                patch.object(pipeline_main, "__file__", str(root / "main.py")),
                patch.object(pipeline_main, "datetime", FixedDateTime),
                patch.object(pipeline_main, "select_terms_for_review", side_effect=terms_side_effect),
                patch.object(pipeline_main, "collect_latest_news", side_effect=(news_side_effect if rss_raises else lambda **kw: [])),
                patch.object(pipeline_main, "generate_radio_script", side_effect=fake_generate),
                patch.object(pipeline_main, "synthesize_podcast", new=AsyncMock(side_effect=fake_synth)),
                patch.object(pipeline_main, "require_audio_quality", return_value=audio_ok),
                patch.object(pipeline_main, "run_shadow_audio_qa", return_value={"status": "disabled", "issues": []}),
                patch.object(pipeline_main, "archive_today_podcast", side_effect=fake_archive),
                patch.object(pipeline_main, "MP3", return_value=fake_mp3_info),
                patch.object(pipeline_main, "generate_podcast_rss"),
                patch.object(pipeline_main, "update_term_review_status", side_effect=lambda pid, cnt: updated_terms.append((pid, cnt))),
            ):
                asyncio.run(pipeline_main.async_main())

            manifest_files = list(manifests_dir.glob("*.json"))
            self.assertEqual(len(manifest_files), 1)
            manifest = json.loads(manifest_files[0].read_text(encoding="utf-8"))
            return manifest, captured_script_calls, updated_terms

    def test_monday_orchestrator_succeeds_even_if_rss_fails_and_uses_neon(self):
        monday = datetime(2026, 12, 7, 4, 20, tzinfo=episode_formats.JST)
        manifest, calls, updated = self._run_stock_pipeline(
            fixed_dt=monday, notion_terms=[], rss_raises=True
        )
        self.assertEqual(manifest["episode_format"], "stock")
        self.assertEqual(manifest["deterministic_checks"]["pillar"], "orchestrator")
        self.assertEqual(manifest["deterministic_checks"]["curriculum_id"], "orch-01")
        self.assertEqual(calls[0]["kwargs"]["model_name"], "gemini-4-neon")
        self.assertEqual(updated, [])

    def test_wednesday_falls_back_to_orchestrator_when_no_adopted_tech_stock(self):
        wednesday = datetime(2026, 12, 9, 4, 20, tzinfo=episode_formats.JST)
        only_fundamentals = [
            {"id": "p1", "name": "Queue", "content": "FIFO", "review_count": 0, "last_reviewed": None, "category": "基礎"}
        ]
        manifest, _, updated = self._run_stock_pipeline(
            fixed_dt=wednesday, notion_terms=only_fundamentals
        )
        self.assertEqual(manifest["deterministic_checks"]["scheduled_pillar"], "adopted_tech")
        self.assertEqual(manifest["deterministic_checks"]["pillar"], "orchestrator")
        self.assertEqual(manifest["deterministic_checks"]["pillar_fallback_reason"], "no_adopted_tech_stock")
        self.assertEqual(updated, [])

    def test_wednesday_falls_back_to_fundamentals_after_monday_orchestrator(self):
        wednesday = datetime(2026, 12, 16, 11, 30, tzinfo=episode_formats.JST)
        only_fundamentals = [
            {
                "id": "p-ser",
                "name": "シリアライゼーション",
                "content": "データを保存・転送できる形式へ変換する仕組み。",
                "review_count": 0,
                "last_reviewed": None,
                "category": "基礎",
            }
        ]
        prior_manifest = {
            "schema_version": 1,
            "episode_id": "podcast_20261214_041751",
            "broadcast_date": "2026-12-14",
            "generated_at": "2026-12-13T19:20:00+00:00",
            "publish_status": "published",
            "episode_format": "stock",
            "primary_topic": "見かけのグリーンを防ぐAI時代の回帰テスト設計",
            "deterministic_checks": {"pillar": "orchestrator", "curriculum_id": "orch-02"},
        }
        with patch.object(
            pipeline_main, "load_all_published_manifests", return_value=[prior_manifest]
        ):
            manifest, _, updated = self._run_stock_pipeline(
                fixed_dt=wednesday, notion_terms=only_fundamentals
            )
        self.assertEqual(manifest["deterministic_checks"]["scheduled_pillar"], "adopted_tech")
        self.assertEqual(manifest["deterministic_checks"]["pillar"], "fundamentals")
        self.assertEqual(
            manifest["deterministic_checks"]["pillar_fallback_reason"],
            "no_adopted_tech_stock",
        )
        self.assertEqual(updated, [("p-ser", 0)])

    def test_wednesday_uses_adopted_tech_and_updates_notion_when_available(self):
        wednesday = datetime(2026, 12, 9, 4, 20, tzinfo=episode_formats.JST)
        terms = [
            {"id": "p2", "name": "CASロック", "content": "排他制御の要点", "review_count": 0, "last_reviewed": None, "category": "導入技術"}
        ]
        manifest, _, updated = self._run_stock_pipeline(
            fixed_dt=wednesday, notion_terms=terms
        )
        self.assertEqual(manifest["deterministic_checks"]["pillar"], "adopted_tech")
        self.assertIsNone(manifest["deterministic_checks"].get("pillar_fallback_reason"))
        self.assertEqual(updated, [("p2", 0)])

    def test_saturday_uses_fundamentals_and_updates_notion(self):
        saturday = datetime(2026, 12, 12, 4, 20, tzinfo=episode_formats.JST)
        terms = [
            {"id": "p3", "name": "Fail-Open/Fail-Closed", "content": "障害時の倒れ方", "review_count": 1, "last_reviewed": "2026-10-01"}
        ]
        manifest, _, updated = self._run_stock_pipeline(
            fixed_dt=saturday, notion_terms=terms
        )
        self.assertEqual(manifest["deterministic_checks"]["pillar"], "fundamentals")
        self.assertEqual(updated, [("p3", 1)])

    def test_notion_inbox_failure_continues_broadcast_and_records_degradation(self):
        monday = datetime(2026, 12, 7, 4, 20, tzinfo=episode_formats.JST)
        manifest, _, _ = self._run_stock_pipeline(
            fixed_dt=monday,
            notion_terms=[],
            extra_env={"NOTION_INBOX_OUTCOME": "failure"},
        )
        degradations = manifest["deterministic_checks"]["degradations"]
        self.assertEqual(
            degradations,
            [
                {
                    "stage": "notion_inbox",
                    "reason": "notion_inbox_failed",
                    "action": "continued_without_inbox",
                }
            ],
        )

    def test_saturday_learning_source_error_falls_back_to_orchestrator_with_audit_warning(self):
        saturday = datetime(2026, 12, 12, 4, 20, tzinfo=episode_formats.JST)
        manifest, _, updated = self._run_stock_pipeline(
            fixed_dt=saturday,
            notion_terms=[],
            select_terms_raises=api_client.ExternalServiceError(
                "External service returned HTTP 404: POST https://api.notion.com/v1/databases/xxx/query"
            ),
            extra_env={"NOTION_INBOX_OUTCOME": "failure"},
        )
        checks = manifest["deterministic_checks"]
        self.assertEqual(checks["scheduled_pillar"], "fundamentals")
        self.assertEqual(checks["pillar"], "orchestrator")
        self.assertEqual(checks["pillar_fallback_reason"], "learning_source_unavailable")
        self.assertEqual(updated, [])
        self.assertEqual(len(checks["degradations"]), 2)
        manifest["gemini_qa_summary"] = {"status": "completed", "issues": []}
        self.assertEqual(
            antigravity_review_notifier.classify_daily_audit(manifest, "2026-12-12"),
            "注意",
        )
        described = antigravity_review_notifier.describe_degradations(checks["degradations"])
        self.assertEqual(described[0]["stage_label"], "Notion受信箱の取り込み")
        self.assertEqual(described[1]["stage_label"], "学習ストアからのテーマ取得")
        self.assertIn("柱①", described[1]["action_label"])

    def test_process_inbox_formats_404_error_hint(self):
        err = api_client.ExternalServiceError(
            "External service returned HTTP 404: POST https://api.notion.com/v1/databases/***/query"
        )
        hint = process_inbox.format_inbox_error_hint(err)
        self.assertIn("HTTP 404", hint)
        self.assertIn("NOTION_INBOX_DATABASE_ID", hint)
        self.assertEqual(process_inbox.format_inbox_error_hint(RuntimeError("other")), "")


if __name__ == "__main__":
    unittest.main()
