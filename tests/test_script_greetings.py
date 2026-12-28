"""Tests for opening and closing greetings stability in podcast scripts."""

import re
import unittest
from script_generator import (
    check_script_greetings,
    ensure_script_greetings,
    OPENING_GREETING_PATTERNS,
    CLOSING_GREETING_PATTERNS,
)


class ScriptGreetingsTests(unittest.TestCase):
    def test_check_greetings_both_present(self):
        script = """
シュン：おはようございます、ai podcastsです。今日のテーマを整理します。
メイ：はい、最新の研究動向を見ていきましょう。
シュン：今回は以上です。それでは、また次回。
"""
        status = check_script_greetings(script)
        self.assertTrue(status["opening_present"])
        self.assertTrue(status["closing_present"])
        self.assertEqual(status["dialogue_line_count"], 3)

    def test_check_greetings_missing_opening(self):
        script = """
シュン：今日はNotionの学習メモ、「イテレーション」を復習します。
メイ：はい、反復改善の重要性を整理しましょう。
シュン：今回は以上です。それでは、また次回。
"""
        status = check_script_greetings(script)
        self.assertFalse(status["opening_present"])
        self.assertTrue(status["closing_present"])

    def test_check_greetings_missing_closing(self):
        # 2026-09-26 の実際の台本のようにまとめだけで終わるケース
        script = """
メイ：おはようございます。今日はNotionの学習メモ、「イテレーション」を復習します。
シュン：反復の価値はフィードバックを受け取れる点にあります。
メイ：移動中の一歩として、次に回す作業で検証対象を一つずつ言語化してみてください。
"""
        status = check_script_greetings(script)
        self.assertTrue(status["opening_present"])
        self.assertFalse(status["closing_present"])

    def test_no_double_addition_when_greetings_exist(self):
        script = """
シュン：おはようございます、ai podcastsです。今日のテーマを取り上げます。
メイ：よろしくお願いします。
シュン：今回は以上です。それでは、また次回。
"""
        result, info = ensure_script_greetings(
            script, topic="テストトピック", role_plan={"navigator": "シュン", "explainer": "メイ"}
        )
        self.assertTrue(info["opening_present"])
        self.assertTrue(info["closing_present"])
        self.assertFalse(info["opening_fallback_added"])
        self.assertFalse(info["closing_fallback_added"])
        self.assertEqual(result.strip(), script.strip())

    def test_opening_fallback_added_with_navigator(self):
        script = """
シュン：今日はNotionの学習メモを復習します。
メイ：はい、見ていきましょう。
シュン：今回は以上です。それでは、また次回。
"""
        # navigator がメイの場合
        result, info = ensure_script_greetings(
            script,
            topic="規格パーサと音声生成",
            role_plan={"navigator": "メイ", "explainer": "シュン"},
        )
        self.assertFalse(info["opening_present"])
        self.assertTrue(info["opening_fallback_added"])
        self.assertFalse(info["closing_fallback_added"])

        lines = [line.strip() for line in result.splitlines() if line.strip()]
        self.assertTrue(lines[0].startswith("メイ：おはようございます、ai podcastsです。"))
        self.assertIn("規格パーサと音声生成", lines[0])

    def test_closing_fallback_alternates_speaker(self):
        # 最終話者がメイの場合、closing はシュンになる
        script = """
シュン：おはようございます、ai podcastsです。
メイ：今日は新しい機能の使いどころを解説します。
メイ：日々の業務に合わせて検証してみてください。
"""
        result, info = ensure_script_greetings(
            script,
            topic="エージェント監査",
            role_plan={"navigator": "シュン", "explainer": "メイ"},
        )
        self.assertTrue(info["opening_present"])
        self.assertFalse(info["closing_present"])
        self.assertFalse(info["opening_fallback_added"])
        self.assertTrue(info["closing_fallback_added"])

        lines = [line.strip() for line in result.splitlines() if line.strip()]
        self.assertEqual(
            lines[-1],
            "シュン：今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。",
        )

        # 最終話者がシュンの場合、closing はメイになる
        script_kenji_last = """
メイ：おはようございます、ai podcastsです。
シュン：最後の一歩として、設定を確認しておきましょう。
"""
        result2, info2 = ensure_script_greetings(
            script_kenji_last,
            role_plan={"navigator": "メイ", "explainer": "シュン"},
        )
        self.assertTrue(info2["closing_fallback_added"])
        lines2 = [line.strip() for line in result2.splitlines() if line.strip()]
        self.assertEqual(
            lines2[-1],
            "メイ：今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。",
        )

    def test_both_greetings_missing(self):
        script = """
シュン：今日復習するキーワードはイテレーションです。
メイ：信頼できるフィードバックで更新していきましょう。
"""
        result, info = ensure_script_greetings(
            script,
            topic="自律エージェントの検証",
            role_plan={"navigator": "シュン", "explainer": "メイ"},
        )
        self.assertFalse(info["opening_present"])
        self.assertFalse(info["closing_present"])
        self.assertTrue(info["opening_fallback_added"])
        self.assertTrue(info["closing_fallback_added"])

        lines = [line.strip() for line in result.splitlines() if line.strip()]
        self.assertTrue(lines[0].startswith("シュン：おはようございます、ai podcastsです。"))
        self.assertEqual(
            lines[-1],
            "シュン：今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。",
        )

    def test_preserves_public_title_prefix(self):
        script = """【表示タイトル】イテレーションとAI監査
シュン：今日はNotionのメモを復習します。
メイ：見ていきましょう。
"""
        result, info = ensure_script_greetings(
            script,
            topic="イテレーションとAI監査",
            role_plan={"navigator": "シュン", "explainer": "メイ"},
        )
        lines = [line.strip() for line in result.splitlines() if line.strip()]
        self.assertEqual(lines[0], "【表示タイトル】イテレーションとAI監査")
        self.assertTrue(lines[1].startswith("シュン：おはようございます、ai podcastsです。"))
        self.assertEqual(
            lines[-1],
            "シュン：今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。",
        )

    def test_legacy_opening_is_corrected_without_changing_topic(self):
        for speaker in ("シュン", "メイ"):
            for opening in (
                "AI学習カーラジオ、おはようございます。",
                "aipodcast、おはようございます。",
                "AI Podcasts、おはようございます。",
                "おはようございます。AI学習カーラジオです。",
            ):
                with self.subTest(speaker=speaker, opening=opening):
                    script = (
                        f"【表示タイトル】AI開発の安全策\n"
                        f"{speaker}：{opening}今日はAI開発の安全策を見ていきます。\n"
                        "シュン：今回は以上です。それではまた次回。"
                    )
                    result, info = ensure_script_greetings(script)
                    self.assertIn(
                        f"{speaker}：おはようございます、ai podcastsです。"
                        "今日はAI開発の安全策を見ていきます。",
                        result,
                    )
                    self.assertTrue(result.startswith("【表示タイトル】AI開発の安全策\n"))
                    self.assertFalse(info["opening_fallback_added"])
                    self.assertFalse(info["closing_fallback_added"])
                    self.assertEqual(ensure_script_greetings(result)[0], result)

    def test_opening_correction_preserves_following_dialogue_line(self):
        script = (
            "メイ：aipodcast、おはようございます。\n"
            "シュン：今回は以上です。それではまた次回。"
        )
        result, _ = ensure_script_greetings(script)
        self.assertEqual(
            result,
            "メイ：おはようございます、ai podcastsです。\n"
            "シュン：今回は以上です。それではまた次回。",
        )

    def test_empty_and_whitespace_safety(self):
        for empty in ("", "   ", "\n\n"):
            result, info = ensure_script_greetings(empty)
            self.assertFalse(info["opening_fallback_added"])
            self.assertFalse(info["closing_fallback_added"])

    def test_preview_script_not_doubled(self):
        # script_generator のモックプレビュー台本
        preview = (
            "【表示タイトル】AIの最新情報を実務につなげる考え方\n"
            "シュン：皆さん、おはようございます！今日のナビゲーターです。\n"
            "メイ：おはようございます。今日は提供された情報をもとに、背景と使いどころを解説します。\n"
            "シュン：まず、今回の情報で押さえるべき点を教えてください。\n"
            "メイ：確認できる事実を整理し、適用できる条件と注意点を分けて見ていきます。\n"
            "シュン：条件を分けて考えると、実際に試す場面を判断しやすくなりますね。\n"
            "メイ：その視点で、今日も無理なく学びを実務へつなげていきましょう。\n"
            "シュン：それでは、いってらっしゃい！"
        )
        result, info = ensure_script_greetings(
            preview,
            topic="AIの最新情報を実務につなげる考え方",
            role_plan={"navigator": "シュン", "explainer": "メイ"},
        )
        self.assertTrue(info["opening_present"])
        self.assertTrue(info["closing_present"])
        self.assertFalse(info["opening_fallback_added"])
        self.assertFalse(info["closing_fallback_added"])

    def test_user_suggested_closing_phrase_recognized(self):
        script = """
シュン：おはようございます、ai podcastsです。
メイ：今日のまとめです。
シュン：今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。
"""
        result, info = ensure_script_greetings(
            script,
            topic="テスト",
            role_plan={"navigator": "シュン", "explainer": "メイ"},
        )
        self.assertTrue(info["closing_present"])
        self.assertFalse(info["closing_fallback_added"])
        lines = [line.strip() for line in result.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)

    def test_unlabeled_opening_line_becomes_navigator_line(self):
        # Sarashina は冒頭の挨拶を話者名なしで書くことがある（2026-10-14）。
        script = "【表示タイトル】見出し\n\nおはようございます、ai podcastsです。  \n\nメイ：今日の本題です。\n\nシュン：今回は以上です。それではまた次回お会いしましょう。"
        result, info = ensure_script_greetings(
            script, topic="見出し", role_plan={"navigator": "メイ", "explainer": "シュン"}
        )
        self.assertTrue(info["opening_present"])
        self.assertFalse(info["opening_fallback_added"])
        self.assertIn("メイ：おはようございます、ai podcastsです。\n", result)
        self.assertEqual(result.count("おはようございます"), 1)


if __name__ == "__main__":
    unittest.main()
