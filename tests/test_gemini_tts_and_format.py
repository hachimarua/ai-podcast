"""Unit tests for conversational stock format, practical news filtering, and Gemini TTS."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import audio_generator
import episode_formats
import script_generator
import stock_pillars


class PracticalNewsSelectionTests(unittest.TestCase):
    def test_pick_practical_news_excludes_research_papers_and_prefers_official_practical(self):
        items = [
            {
                "title": "New benchmark paper on latent reasoning",
                "source": "arXiv cs.AI",
                "lane": "research",
                "evidence_role": "research",
                "content": "Abstract: theoretical analysis of agent benchmarks.",
            },
            {
                "title": "AIエージェント論文サーベイまとめ",
                "source": "Tech Blog",
                "lane": "japan",
                "evidence_role": "reporting",
                "content": "最新論文の紹介。",
            },
            {
                "title": "Gemini Helium GA and minimal thinking level",
                "source": "Google AI Blog",
                "lane": "world",
                "evidence_role": "official",
                "content": "Developers can set thinking_level minimal for low-latency workflows.",
            },
        ]
        picked = stock_pillars.pick_practical_news(items, keywords=("agent",), max_items=1)
        self.assertEqual(len(picked), 1)
        self.assertEqual(picked[0]["title"], "Gemini Helium GA and minimal thinking level")


class ConversationalPillarPromptTests(unittest.TestCase):
    def test_each_pillar_has_distinct_format_and_no_rigid_four_act_template(self):
        spec = episode_formats.load_episode_formats().formats["stock"]
        inst_orch = script_generator.build_system_instruction("stock", spec, pillar="orchestrator")
        inst_tech = script_generator.build_system_instruction("stock", spec, pillar="adopted_tech")
        inst_fund = script_generator.build_system_instruction("stock", spec, pillar="fundamentals")

        self.assertIn("事故ケーススタディ型", inst_orch)
        self.assertIn("実践導入共有型", inst_tech)
        self.assertIn("歴史・実在プロダクト解剖型", inst_fund)
        for inst in (inst_orch, inst_tech, inst_fund):
            self.assertNotIn("【4幕構成テンプレート（必須）】", inst)
            self.assertNotIn("慎重・ツッコミ寄り", inst)
            self.assertNotIn("採用派 vs 懐疑派", inst)
            self.assertNotIn("ちょっと待ってください", inst)
            self.assertIn("持ち寄り勉強会形式", inst)
            self.assertIn("メタ発言はしない", inst)
            self.assertIn("シュン", inst)
            self.assertIn("メイ", inst)

    def test_stock_prompt_content_uses_collaborative_presenter_rotation_without_adversarial_roles(self):
        spec = episode_formats.load_episode_formats().formats["stock"]
        prompt = script_generator.build_prompt_content(
            [{"name": "テスト技術", "content": "導入の要点"}],
            [],
            [],
            episode_format="stock",
            spec=spec,
            pillar="adopted_tech",
            role_plan={"navigator": "シュン", "explainer": "メイ"},
        )
        self.assertIn("進行・対話相手はシュン", prompt)
        self.assertIn("持ち寄って紹介する担当（解説者）はメイ", prompt)
        self.assertIn("実践導入共有型", prompt)
        self.assertIn("メタ発言は不要", prompt)
        self.assertNotIn("採用派（シュン）vs 懐疑派（メイ）", prompt)
        self.assertNotIn("慎重・ツッコミ寄り", prompt)


class GeminiTtsSynthesisTests(unittest.TestCase):
    def test_split_turns_into_chunks_keeps_standard_episode_in_single_request(self):
        turns = [("シュン", "あ" * 1200), ("メイ", "い" * 1200)]
        chunks = audio_generator.split_turns_into_chunks(turns)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0][0][0], "シュン")
        self.assertEqual(chunks[0][1][0], "メイ")

    def test_split_turns_into_chunks_respects_max_chars(self):
        turns = [("シュン", "あ" * 600), ("メイ", "い" * 600), ("シュン", "う" * 600)]
        chunks = audio_generator.split_turns_into_chunks(turns, max_chars=1100)
        self.assertEqual(len(chunks), 3)
        self.assertEqual(chunks[0][0][0], "シュン")
        self.assertEqual(chunks[1][0][0], "メイ")

    def test_gemini_speaker_styles_are_concise_and_avoid_consistency_instructions(self):
        for speaker in ("シュン", "メイ"):
            style = audio_generator.GEMINI_SPEAKER_STYLES[speaker]
            self.assertLessEqual(len(style.split()), 14)
            self.assertNotIn("same pitch", style.lower())
            self.assertNotIn("consistent", style.lower())

    def test_choose_dialogue_role_plan_migrates_legacy_speaker_names(self):
        legacy_history = [{"dialogue_roles": {"navigator": "アミ", "explainer": "ケンジ"}}]
        plan = script_generator.choose_dialogue_role_plan(legacy_history, "2026-12-30")
        self.assertEqual(plan, {"navigator": "シュン", "explainer": "メイ"})

        legacy_today = {"dialogue_roles": {"navigator": "ケンジ", "explainer": "アミ"}}
        same_day = script_generator.choose_dialogue_role_plan([], "2026-12-30", existing_today=legacy_today)
        self.assertEqual(same_day, {"navigator": "シュン", "explainer": "メイ"})

    def test_synthesize_gemini_tts_chunk_sends_interactions_payload_and_writes_wav(self):
        fake_wav = b"RIFF0000WAVEfmt "
        fake_response_bytes = json.dumps(
            {"output_audio": {"data": base64.b64encode(fake_wav).decode("ascii")}}
        ).encode("utf-8")

        captured = {}

        class _FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return fake_response_bytes

        def fake_urlopen(req, timeout=240):
            captured["url"] = req.full_url
            captured["headers"] = dict(req.header_items())
            captured["body"] = json.loads(req.data.decode("utf-8"))
            return _FakeResp()

        with tempfile.TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "chunk.wav"
            with patch("audio_generator.urllib.request.urlopen", side_effect=fake_urlopen):
                ok = audio_generator.synthesize_gemini_tts_chunk(
                    [("シュン", "おはようございます、ai podcastsです"), ("メイ", "よろしくお願いします")],
                    str(out_wav),
                    "dummy-key",
                )
            self.assertTrue(ok)
            self.assertEqual(out_wav.read_bytes(), fake_wav)

        self.assertEqual(captured["url"], audio_generator.GEMINI_INTERACTIONS_URL)
        self.assertEqual(captured["body"]["model"], audio_generator.GEMINI_TTS_MODEL)
        self.assertEqual(captured["body"]["response_format"], {"type": "audio"})
        speakers = captured["body"]["generation_config"]["speech_config"]["speakers"]
        self.assertEqual(
            speakers,
            [{"speaker": "シュン", "voice": "Alnilam"}, {"speaker": "メイ", "voice": "Aoede"}],
        )

    def test_synthesize_podcast_falls_back_to_edge_when_gemini_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            script_path = Path(tmp) / "script.txt"
            script_path.write_text("シュン：テストです。\nメイ：はい。\n", encoding="utf-8")
            out_mp3 = Path(tmp) / "out.mp3"

            with (
                patch.dict(os.environ, {"TTS_PROVIDER": "gemini", "GEMINI_API_KEY": "dummy"}, clear=False),
                patch.object(audio_generator, "_synthesize_with_gemini_tts", side_effect=RuntimeError("boom")),
                patch.object(audio_generator, "_synthesize_with_edge_tts", new=AsyncMock(return_value=True)) as edge_mock,
            ):
                ok = asyncio.run(audio_generator.synthesize_podcast(str(script_path), str(out_mp3)))

            self.assertTrue(ok)
            edge_mock.assert_awaited_once()

    def test_mix_bgm_applies_post_mix_peak_limiter_without_auto_leveling(self):
        with tempfile.TemporaryDirectory() as tmp:
            speech_path = Path(tmp) / "speech.wav"
            speech_path.write_bytes(b"RIFF")
            out_path = Path(tmp) / "out.mp3"

            captured = {}

            def fake_run(cmd, **kwargs):
                captured["cmd"] = cmd
                return MagicMock(returncode=0, stdout="", stderr="")

            with (
                patch.object(audio_generator, "download_default_bgms"),
                patch.object(audio_generator, "_get_audio_duration", return_value=300.0),
                patch.object(audio_generator.subprocess, "run", side_effect=fake_run),
            ):
                ok = audio_generator.mix_bgm(str(speech_path), str(out_path))

        self.assertTrue(ok)
        filter_arg = captured["cmd"][captured["cmd"].index("-filter_complex") + 1]
        self.assertIn("amix=inputs=2:duration=first:dropout_transition=3:normalize=0,", filter_arg)
        self.assertIn("alimiter=limit=0.84:attack=5:release=50:level=0[a]", filter_arg)

    def test_workflow_sets_tts_provider_to_gemini(self):
        workflow = Path(".github/workflows/podcast.yml").read_text(encoding="utf-8")
        self.assertIn('TTS_PROVIDER: "gemini"', workflow)

    def test_relaunch_intro_instruction_is_included_only_when_env_is_true(self):
        spec = episode_formats.load_episode_formats().formats["stock"]
        with patch.dict(os.environ, {"PODCAST_RELAUNCH_INTRO": "false"}, clear=False):
            normal_prompt = script_generator.build_prompt_content(
                [], [], [], episode_format="stock", spec=spec, pillar="orchestrator"
            )
        self.assertNotIn("v2", normal_prompt)

        with patch.dict(os.environ, {"PODCAST_RELAUNCH_INTRO": "true"}, clear=False):
            debut_prompt = script_generator.build_prompt_content(
                [], [], [], episode_format="stock", spec=spec, pillar="orchestrator"
            )
        self.assertIn("v2", debut_prompt)
        self.assertIn("自己紹介", debut_prompt)


if __name__ == "__main__":
    unittest.main()
