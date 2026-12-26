import os
import sys
import asyncio
from datetime import datetime
from mutagen.mp3 import MP3
from dotenv import load_dotenv
from api_client import ExternalServiceError
from learning_store import (
    CloudLearningStoreConfigurationError,
    is_cloud_learning_store_configured,
    select_cloud_terms_for_review,
)
from notion_helper import (
    NotionConfigurationError,
    is_notion_configured,
    select_terms_for_review,
    update_term_review_status,
)
from news_collector import (
    LabSourceError,
    article_fetch_summary,
    collect_latest_news,
    match_news_with_words,
    select_news_for_broadcast,
    select_news_for_lab,
)
from script_generator import (
    check_script_greetings,
    choose_public_topic,
    choose_dialogue_role_plan,
    ensure_script_greetings,
    generate_radio_script,
    reset_script_generation_log,
    script_generation_summary,
    script_provider,
    split_generated_script_output,
    strip_template_markers,
    validate_dialogue_roles,
    validate_dialogue_register,
    validate_dialogue_style,
    validate_no_placeholders,
    validate_script_repetition,
    validate_source_hedging,
)
from audio_generator import synthesize_podcast
from podcast_generator import archive_today_podcast, generate_podcast_rss
from episode_history import (
    build_manifest,
    exclude_recent_news,
    load_recent_manifests,
    max_recent_similarity,
    write_manifest_atomic,
)
from audio_quality import AudioQualityError, require_audio_quality
from editorial_profile import get_approved_profile_version
from openai_script_client import openai_script_model
from sarashina_script_client import sarashina_script_model
from episode_formats import (
    EpisodeFormatError,
    JST,
    load_episode_formats,
    resolve_episode_format,
    validate_script_length,
)
from gemini_audio_qa import run_shadow_audio_qa, write_improvement_proposal
from gemini_models import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_SCRIPT_GEMINI_MODEL,
    normalize_gemini_model,
)
from stock_pillars import (
    PILLAR_LABELS,
    STOCK_HISTORY_WINDOW,
    choose_adopted_tech_fallback_pillar,
    extract_manifest_curriculum_id,
    extract_manifest_pillar,
    load_all_published_manifests,
    load_orchestrator_curriculum,
    pick_practical_news,
    pick_supporting_news,
    resolve_pillar,
    select_curriculum_topic,
)
from phase10_trial import (
    build_trial_report,
    match_news_for_trial_anchor,
    phase10_trial_anchor,
    phase10_trial_enabled,
    trial_paths,
    write_trial_report_atomic,
)


def terms_requiring_review_update(selected_terms, broadcast_date):
    """Return terms whose absolute review state is not yet reflected for this date."""
    return [
        term
        for term in selected_terms
        if str(term.get("last_reviewed") or "")[:10] != broadcast_date
    ]


def should_update_notion_review(existing_today, selected_terms, broadcast_date=None):
    """Compatibility predicate backed by the term's persisted review date."""
    if broadcast_date is None:
        return not existing_today and bool(selected_terms)
    return bool(terms_requiring_review_update(selected_terms, broadcast_date))


def split_and_clean_script_output(raw_script):
    """Split raw model output and strip literal ``[セリフ]`` format-example markers.

    Every retry path in the pipeline turns raw model output into a usable
    script through ``split_generated_script_output``; this wraps that call so
    the template-marker cleanup (see ``script_generator.strip_template_markers``)
    always runs before the length/quality gates, regardless of which retry
    path produced the raw text.
    """
    script, public_topic = split_generated_script_output(raw_script)
    if not script:
        return script, public_topic, 0
    cleaned_script, markers_removed = strip_template_markers(script)
    return cleaned_script, public_topic, markers_removed


def split_run_manifests(manifests, broadcast_date, *, history_limit=3):
    """Separate today's published episode from prior comparison history."""
    existing_today = next(
        (
            manifest
            for manifest in manifests
            if manifest.get("broadcast_date") == broadcast_date
            and manifest.get("publish_status") == "published"
        ),
        None,
    )
    history = [
        manifest
        for manifest in manifests
        if manifest.get("broadcast_date") != broadcast_date
    ][:history_limit]
    return existing_today, history


async def async_main():
    print("==================================================")
    print("   AI News & Notion Learning System - Full Pipeline")
    print("==================================================")
    
    base_dir = os.path.dirname(os.path.abspath(__file__))
    manifests_dir = os.path.join(base_dir, "episode_manifests")
    recent_manifests = load_recent_manifests(manifests_dir, limit=4)
    run_now_jst = datetime.now(JST)
    trial_mode = phase10_trial_enabled()
    trial_anchor = phase10_trial_anchor() if trial_mode else None
    trial_artifacts = trial_paths(base_dir, run_now_jst) if trial_mode else None
    broadcast_date = run_now_jst.strftime("%Y-%m-%d")
    existing_today, history_manifests = split_run_manifests(
        recent_manifests, broadcast_date
    )
    if trial_mode and not trial_anchor:
        # A non-public Weekly Lab preview may deliberately revisit a story that
        # appeared in a recent Daily episode, because its purpose is to test the
        # deeper Sunday treatment.  Nothing from this run is published.
        history_manifests = []
        print("Weekly Lab非公開試聴: 直近Dailyで使用済みの記事も候補に含めます。")
    formats_config = load_episode_formats()
    editorial_profile_version = get_approved_profile_version()
    scheduled_format = (
        "lab"
        if trial_mode
        else resolve_episode_format(
            formats_config,
            now_jst=run_now_jst,
            existing_format=(existing_today or {}).get("episode_format"),
        )
    )
    episode_format = scheduled_format
    format_spec = formats_config.formats[episode_format]
    format_fallback_reason = None
    # 配信を止めずに品質を一段落として通したときの記録。日次監査で「注意」として報告される。
    degradations: list[dict] = []
    if os.getenv("NOTION_INBOX_OUTCOME", "").strip().lower() == "failure":
        print(
            "[Warning] Notion受信箱ステップが失敗しましたが、既存ストックを使って配信を継続します。"
        )
        degradations.append(
            {
                "stage": "notion_inbox",
                "reason": "notion_inbox_failed",
                "action": "continued_without_inbox",
            }
        )
    print(
        f"番組形式: {format_spec.display_name} ({format_spec.duration_label}) "
        f"/ config={formats_config.config_version}"
    )
    if trial_mode:
        print("Phase 10非公開トライアル: RSS・episodes・Notionは更新しません。")
    recent_topics = [
        manifest.get("primary_topic", "")
        for manifest in history_manifests
        if manifest.get("primary_topic")
    ]
    dialogue_role_plan = choose_dialogue_role_plan(
        history_manifests,
        broadcast_date,
        existing_today=existing_today,
    )
    print(
        "本日の役割ローテーション: "
        f"ナビゲーター={dialogue_role_plan['navigator']} / "
        f"解説者={dialogue_role_plan['explainer']}"
    )
    
    # 1〜3. 番組形式に応じて素材を選定
    scheduled_pillar = None
    pillar = None
    pillar_fallback_reason = None
    curriculum_topic = None
    selected_terms = []
    all_news = []
    broadcast_news = []
    news_selection = {}

    if episode_format == "stock":
        scheduled_pillar = resolve_pillar(
            run_now_jst,
            override=os.getenv("PODCAST_PILLAR", "auto"),
            existing_pillar=extract_manifest_pillar(existing_today),
        )
        pillar = scheduled_pillar
        print(f"\n[Step 1] 3本柱ストック番組の選定を開始します（予定柱: {PILLAR_LABELS[pillar]}）...")
        all_published_manifests = load_all_published_manifests(manifests_dir)
        stock_history_manifests = sorted(
            (
                manifest
                for manifest in all_published_manifests
                if manifest.get("broadcast_date") != broadcast_date
            ),
            key=lambda item: (
                str(item.get("broadcast_date") or ""),
                str(item.get("generated_at") or ""),
                str(item.get("episode_id") or ""),
            ),
            reverse=True,
        )[:STOCK_HISTORY_WINDOW]
        recent_topics = [
            manifest.get("primary_topic", "")
            for manifest in stock_history_manifests[:6]
            if manifest.get("primary_topic")
        ]

        def _fetch_learning_terms(requested_cat: str):
            if is_cloud_learning_store_configured():
                return select_cloud_terms_for_review(
                    format_spec.max_review_terms,
                    recent_manifests=stock_history_manifests,
                    all_manifests=all_published_manifests,
                    preferred_term_keys=(existing_today or {}).get("selected_term_keys"),
                    category=requested_cat,
                )
            return select_terms_for_review(
                format_spec.max_review_terms,
                recent_manifests=stock_history_manifests,
                preferred_term_keys=(existing_today or {}).get("selected_term_keys"),
                category=requested_cat,
            )

        if pillar in ("adopted_tech", "fundamentals"):
            requested_category = "導入技術" if pillar == "adopted_tech" else "基礎"
            try:
                selected_terms = _fetch_learning_terms(requested_category)
            except (
                ExternalServiceError,
                NotionConfigurationError,
                CloudLearningStoreConfigurationError,
            ) as exc:
                selected_terms = []
                pillar_fallback_reason = "learning_source_unavailable"
                pillar = "orchestrator"
                degradations.append(
                    {
                        "stage": "learning_source",
                        "reason": "learning_source_unavailable",
                        "action": "fallback_to_orchestrator",
                    }
                )
                print(
                    f"[Pillar Fallback] 学習ストアの取得に失敗したため柱①（AI統括ナレッジ）へ切り替えます ({type(exc).__name__})。"
                )
            else:
                if not selected_terms:
                    pillar_fallback_reason = (
                        "no_adopted_tech_stock"
                        if pillar == "adopted_tech"
                        else "no_fundamentals_stock"
                    )
                    if (
                        pillar == "adopted_tech"
                        and choose_adopted_tech_fallback_pillar(stock_history_manifests)
                        == "fundamentals"
                    ):
                        try:
                            fallback_terms = _fetch_learning_terms("基礎")
                        except (
                            ExternalServiceError,
                            NotionConfigurationError,
                            CloudLearningStoreConfigurationError,
                        ):
                            fallback_terms = []
                        if fallback_terms:
                            selected_terms = fallback_terms
                            pillar = "fundamentals"
                            print(
                                "[Pillar Fallback] 選出可能な「導入技術」項目がなく、直近回が柱①のため柱③（普遍基礎の再解釈）へ切り替えます。"
                            )
                        else:
                            pillar = "orchestrator"
                            print(
                                f"[Pillar Fallback] 選出可能な「{requested_category}」および「基礎」項目がないため、柱①（AI統括ナレッジ）へ切り替えます。"
                            )
                    else:
                        pillar = "orchestrator"
                        print(
                            f"[Pillar Fallback] 選出可能な「{requested_category}」項目がないため、柱①（AI統括ナレッジ）へ切り替えます。"
                        )

        if pillar == "orchestrator":
            curriculum = load_orchestrator_curriculum()
            curriculum_topic = select_curriculum_topic(
                curriculum,
                all_published_manifests,
                recent_manifests=stock_history_manifests,
                preferred_curriculum_id=extract_manifest_curriculum_id(existing_today),
            )
            print(f"【本日のカリキュラムテーマ】: [{curriculum_topic.id}] {curriculum_topic.title}")
        else:
            print(f"【本日の主役テーマ（{PILLAR_LABELS[pillar]}）】: {selected_terms[0]['name']}")

        print("\n[Step 2] 実用AIニュースを任意取得しています（研究論文は除外・失敗しても続行）...")
        try:
            collected = collect_latest_news(
                max_entries_per_feed=3,
                episode_format="daily",
            )
            all_news, _ = exclude_recent_news(collected, history_manifests)
            news_keywords = (
                curriculum_topic.keywords
                if curriculum_topic is not None
                else ([selected_terms[0].get("name", "")] if selected_terms else ())
            )
            broadcast_news = pick_practical_news(
                all_news,
                keywords=news_keywords,
                max_items=format_spec.max_news_items,
            )
        except Exception as exc:
            print(f"[Info] 実用ニュースの取得をスキップし、本編テーマ単独で構成します ({type(exc).__name__})。")
            broadcast_news = []
        if broadcast_news:
            print(f" -> 実用ニュースを1件添えます: [{broadcast_news[0]['source']}] {broadcast_news[0]['title']}")
        else:
            print(" -> 該当する実用ニュースなし。本編テーマ単独で深く議論します。")

        selected_matched = []
        selected_general = list(broadcast_news)
    else:
        # 1. Notion(またはモック)から復習用語を抽出
        print("\n[Step 1] Notionから復習用語を抽出しています...")
        if trial_anchor:
            selected_terms = []
            print(
                f"Phase 10固定テーマ {trial_anchor} を使用するため、"
                "Notionの復習項目は読み込みません。"
            )
        elif episode_format == "lab":
            selected_terms = []
            print(
                "日曜のWeekly AI Reviewは復習を休み、今週のAIニュースから"
                "知っておく価値の高い内容を自由に編集します。"
            )
        else:
            selected_terms = select_terms_for_review(
                format_spec.max_review_terms,
                recent_manifests=history_manifests,
                preferred_term_keys=(existing_today or {}).get("selected_term_keys"),
            )
        if not trial_anchor and episode_format != "lab":
            if not selected_terms:
                print("過去3回または直近3日と重ならない復習項目がないため、最新ニュース特集へ切り替えます。")
            else:
                print(f"【本日の復習用語】: {len(selected_terms)}件を採用しました。")
            
        # 2. ホワイトリストソースからニュースを収集
        print("\n[Step 2] 信頼できるソース(ホワイトリスト)から最新ニュースを収集しています...")
        all_news = collect_latest_news(
            max_entries_per_feed=10 if trial_anchor else 5,
            episode_format=episode_format,
        )
        all_news, recent_news_removed = exclude_recent_news(all_news, history_manifests)
        print(
            f"新規ニュース {len(all_news)} 件を採用候補にしました。"
            f"過去3回で使用済みの {recent_news_removed} 件は除外しました。"
        )
        if not all_news and not selected_terms:
            raise RuntimeError(
                "No fresh Notion terms or news remain after the past-three-episodes filter"
            )
        
        # 3. ニュースと用語のマッチング
        print("\n[Step 3] ニュースと復習用語の関連性をチェックしています...")
        if trial_anchor:
            matched, unmatched = match_news_for_trial_anchor(all_news, trial_anchor)
        else:
            matched, unmatched = match_news_with_words(all_news, selected_terms)
        print(f"関連ニュース: {len(matched)} 件 / その他のニュース: {len(unmatched)} 件")
        
        for m in matched:
            print(f" -> 関連あり: [{m['source']}] {m['title']}")

        if episode_format == "lab":
            try:
                lab_candidates = matched if trial_anchor else matched + unmatched
                broadcast_news, news_selection = select_news_for_lab(
                    lab_candidates,
                    history_manifests,
                    max_items=format_spec.max_news_items,
                )
            except LabSourceError as exc:
                if trial_mode or (
                    existing_today and existing_today.get("episode_format") == "lab"
                ):
                    raise
                format_fallback_reason = "insufficient_weekly_lab_topic"
                print(f"[Format Fallback] {exc}; Daily Briefへ切り替えます。")
                episode_format = "daily"
                format_spec = formats_config.formats[episode_format]
                broadcast_news, news_selection = select_news_for_broadcast(
                    matched,
                    unmatched,
                    history_manifests,
                    max_items=format_spec.max_news_items,
                )
        else:
            broadcast_news, news_selection = select_news_for_broadcast(
                matched,
                unmatched,
                history_manifests,
                max_items=format_spec.max_news_items,
            )
        if not broadcast_news:
            raise RuntimeError("No news candidates remain for the current broadcast")
        selected_matched = [item for item in broadcast_news if item["_matched_for_review"]]
        selected_general = [item for item in broadcast_news if not item["_matched_for_review"]]
        print(f"本日のニュース構成（{format_spec.display_name} 1本）:")
        for item in broadcast_news:
            print(
                f" -> [{item['lane']}] [{item['source']}] {item['title']}"
                f" ({item['_selection_reason']})"
            )
        
    # 4. Gemini APIを用いて日本語対話ラジオ台本を生成
    print("\n[Step 4] LLMを呼び出し、対話型ラジオ台本を生成しています...")
    default_script_model = (
        DEFAULT_SCRIPT_GEMINI_MODEL if episode_format == "stock" else DEFAULT_GEMINI_MODEL
    )
    model_name = normalize_gemini_model(
        os.getenv("GEMINI_MODEL_NAME"), default=default_script_model
    )
    reset_script_generation_log()
    if script_provider() == "sarashina":
        print(
            f"台本プロバイダ: Sarashina ({sarashina_script_model()})"
            f" / 予備・作り直し: OpenAI ({openai_script_model()}) → Gemini ({model_name})"
        )
    elif script_provider() == "openai":
        print(
            f"台本プロバイダ: OpenAI ({openai_script_model()})"
            f" / フォールバック: Gemini ({model_name})"
        )
    else:
        print(f"台本プロバイダ: Gemini ({model_name})")
    # コストを活かした品質修復は、台本・会話・尺をまたいで合計1回に制限する。
    # 2回目も明らかに不合格なら、低品質音声を公開せずCIを停止する。
    script_regeneration_limit = 1
    script_regenerations_used = 0
    # モデルがフォーマット例の "[セリフ]" を書き写した件数。累積で監査に残す。
    template_markers_removed = 0

    stock_script_kwargs = (
        {"pillar": pillar, "curriculum_topic": curriculum_topic}
        if episode_format == "stock"
        else {}
    )
    raw_script = generate_radio_script(
        selected_terms,
        selected_matched,
        selected_general,
        model_name=model_name,
        avoid_topics=recent_topics,
        episode_format=episode_format,
        spec=format_spec,
        role_plan=dialogue_role_plan,
        **stock_script_kwargs,
    )
    script, generated_public_topic, markers_removed = split_and_clean_script_output(raw_script)
    template_markers_removed += markers_removed

    if not script:
        print("[Error] 台本の生成に失敗しました。")
        sys.exit(1)
        
    duplicate_threshold = float(os.getenv("DUPLICATE_SIMILARITY_THRESHOLD", "0.82"))
    if not 0.0 <= duplicate_threshold <= 1.0:
        raise ValueError("DUPLICATE_SIMILARITY_THRESHOLD must be between 0 and 1")
    first_similarity = max_recent_similarity(script, history_manifests)
    used_news_only_fallback = False

    if first_similarity >= duplicate_threshold:
        if episode_format in {"lab", "stock"}:
            raise RuntimeError(
                f"{episode_format.capitalize()} script is too similar to a recent episode ({first_similarity:.2f}); "
                "automatic news-only conversion is not allowed"
            )
        if script_regenerations_used >= script_regeneration_limit:
            raise RuntimeError(
                "Generated script exceeded the duplicate threshold after the single "
                "script-regeneration allowance was used"
            )
        print(
            f"[Duplicate Gate] 過去3回との類似度 {first_similarity:.2f}。"
            "復習項目を外した最新ニュース特集として1回だけ再生成します。"
        )
        script_regenerations_used += 1
        broadcast_news, news_selection = select_news_for_broadcast(
            [], all_news, history_manifests, max_items=format_spec.max_news_items
        )
        raw_script = generate_radio_script(
            [],
            [],
            broadcast_news,
            model_name=model_name,
            avoid_topics=recent_topics,
            episode_format=episode_format,
            spec=format_spec,
            role_plan=dialogue_role_plan,
            # 作り直しは他のゲートと同じく予備の台本AIへ回す（Sarashina を飛ばす）。
            prefer_backup=True,
        )
        script, generated_public_topic, markers_removed = split_and_clean_script_output(raw_script)
        template_markers_removed += markers_removed
        if not script:
            raise RuntimeError("Duplicate fallback script generation failed")
        selected_terms = []
        selected_matched = []
        selected_general = broadcast_news
        used_news_only_fallback = True

    final_similarity = max_recent_similarity(script, history_manifests)
    if final_similarity >= duplicate_threshold:
        raise RuntimeError(
            f"Generated script is too similar to a recent episode ({final_similarity:.2f}); publication stopped"
        )

    try:
        script_length = validate_script_length(script, format_spec)
    except EpisodeFormatError as length_error:
        if script_regenerations_used >= script_regeneration_limit:
            raise RuntimeError(
                "Generated script failed the length gate after the single "
                "script-regeneration allowance was used"
            ) from length_error
        print(
            f"[Length Gate] 台本が規定文字数外のため({length_error})、"
            "同じ出典のまま1回だけ再生成します。"
        )
        script_regenerations_used += 1
        raw_script = generate_radio_script(
            selected_terms,
            selected_matched,
            selected_general,
            model_name=model_name,
            avoid_topics=recent_topics,
            episode_format=episode_format,
            spec=format_spec,
            length_retry=True,
            role_plan=dialogue_role_plan,
            **stock_script_kwargs,
        )
        retry_script, retry_public_topic, markers_removed = split_and_clean_script_output(raw_script)
        template_markers_removed += markers_removed

        length_rejection = None
        if not retry_script:
            length_rejection = "retry_generation_failed"
        else:
            retry_similarity = max_recent_similarity(retry_script, history_manifests)
            if retry_similarity >= duplicate_threshold:
                length_rejection = "retry_too_similar"
            else:
                try:
                    script_length = validate_script_length(retry_script, format_spec)
                except EpisodeFormatError:
                    length_rejection = "retry_length_rejected"

        if length_rejection:
            raise RuntimeError(
                f"Length retry did not produce an acceptable script ({length_rejection})"
            ) from length_error
        script = retry_script
        generated_public_topic = retry_public_topic
        final_similarity = retry_similarity

    try:
        dialogue_style = validate_dialogue_style(script)
        dialogue_register = validate_dialogue_register(script)
        script_repetition = validate_script_repetition(script)
        placeholder_check = validate_no_placeholders(script)
        source_hedging = validate_source_hedging(script)
        dialogue_roles = validate_dialogue_roles(script, dialogue_role_plan, enforce=False)
        if dialogue_roles.get("interview_structure_detected"):
            raise EpisodeFormatError(
                f"one-sided interview structure ({dialogue_role_plan['navigator']} asked "
                f"{dialogue_roles['navigator_question_count']}/{dialogue_roles['navigator_line_count']} questions)"
            )
    except EpisodeFormatError as quality_error:
        if script_regenerations_used >= script_regeneration_limit:
            raise RuntimeError(
                "Generated script failed the dialogue quality gate after the single "
                "script-regeneration allowance was used"
            ) from quality_error
        is_interview_error = "one-sided interview structure" in str(quality_error)
        is_repetition_error = "repetitive dialogue or looping content" in str(quality_error)
        is_placeholder_error = "unresolved template placeholders" in str(quality_error)
        is_hedging_error = "narrates missing source information" in str(quality_error)
        if is_hedging_error:
            retry_msg = "一次情報に書かれていないことの読み上げ"
        elif is_repetition_error:
            retry_msg = "同じ話題や説明のループ・水増し"
        elif is_placeholder_error:
            retry_msg = "未置換のテンプレートプレースホルダー"
        elif is_interview_error:
            retry_msg = "一方的な質問攻め（インタビュー構造）"
        else:
            retry_msg = "定型的な応答または話者間の敬語レベル"
        print(
            f"[Dialogue Quality Gate] {retry_msg}に問題があるため、"
            "同じ出典のまま1回だけ再生成します。"
        )
        script_regenerations_used += 1
        raw_script = generate_radio_script(
            selected_terms,
            selected_matched,
            selected_general,
            model_name=model_name,
            avoid_topics=recent_topics,
            episode_format=episode_format,
            spec=format_spec,
            style_retry=not (is_repetition_error or is_hedging_error),
            repetition_retry=is_repetition_error,
            hedging_retry=is_hedging_error,
            role_plan=dialogue_role_plan,
            **stock_script_kwargs,
        )
        retry_script, retry_public_topic, markers_removed = split_and_clean_script_output(raw_script)
        template_markers_removed += markers_removed
        if not retry_script:
            raise RuntimeError("Dialogue quality retry script generation failed") from quality_error
        retry_similarity = max_recent_similarity(retry_script, history_manifests)
        if retry_similarity >= duplicate_threshold:
            raise RuntimeError(
                f"Dialogue quality retry script is too similar to a recent episode ({retry_similarity:.2f})"
            ) from quality_error
        retry_length = validate_script_length(retry_script, format_spec)
        retry_roles = validate_dialogue_roles(retry_script, dialogue_role_plan, enforce=False)
        retry_style = validate_dialogue_style(retry_script)
        retry_register = validate_dialogue_register(retry_script)
        retry_repetition = validate_script_repetition(retry_script)
        retry_placeholder_check = validate_no_placeholders(retry_script)
        retry_source_hedging = validate_source_hedging(retry_script)
        script = retry_script
        generated_public_topic = retry_public_topic
        final_similarity = retry_similarity
        script_length = retry_length
        dialogue_roles = retry_roles
        dialogue_style = retry_style
        dialogue_register = retry_register
        script_repetition = retry_repetition
        placeholder_check = retry_placeholder_check
        source_hedging = retry_source_hedging

    # 冒頭・終了挨拶の安定化（欠落時のみ軽量fallbackを追加し、ジョブを止めない）
    fallback_topic_title = (
        curriculum_topic.title
        if curriculum_topic is not None
        else (
            selected_terms[0].get("name", "")
            if episode_format == "stock" and selected_terms
            else (broadcast_news[0].get("title") if broadcast_news else "")
        )
    )
    script_topic = generated_public_topic or fallback_topic_title
    try:
        script, greetings_info = ensure_script_greetings(
            script,
            topic=script_topic,
            role_plan=dialogue_role_plan,
        )
        if greetings_info["opening_fallback_added"]:
            print("[Warning] Opening greeting was missing; added fallback opening.")
        if greetings_info["closing_fallback_added"]:
            print("[Warning] Closing greeting was missing; added fallback closing.")
    except Exception as exc:
        print(f"[Warning] Failed to ensure script greetings: {exc}; proceeding with current script.")
        greetings_info = {
            "opening_present": True,
            "closing_present": True,
            "opening_fallback_added": False,
            "closing_fallback_added": False,
        }

    # 台本の保存
    if trial_mode:
        trial_artifacts["directory"].mkdir(parents=True, exist_ok=False)
        script_path = str(trial_artifacts["script"])
    else:
        script_path = os.path.join(base_dir, "todays_script.txt")
    with open(script_path, "w", encoding="utf-8") as f:
        f.write(script)
    print(f"台本を保存しました: {script_path}")
    
    # 5. 音声合成 (TTS) による対話音声の生成
    tts_provider_label = os.getenv("TTS_PROVIDER", "gemini").strip().lower()
    print(f"\n[Step 5] TTS ({tts_provider_label}) を使用して対話型音声ファイル(MP3)を合成しています...")
    output_mp3_path = (
        str(trial_artifacts["audio"])
        if trial_mode
        else os.path.join(base_dir, "todays_podcast.mp3")
    )
    
    # 音声合成を実行 (非同期処理)
    synthesis_success = await synthesize_podcast(
        script_path, output_mp3_path, speech_rate=format_spec.speech_rate
    )
    if not synthesis_success:
        print("[Error] 音声合成に失敗しました。パイプラインを中断します。")
        sys.exit(1)

    try:
        audio_quality = require_audio_quality(
            output_mp3_path, format_spec.audio_thresholds.to_runtime()
        )
    except AudioQualityError as exc:
        if str(exc) != "Generated audio failed deterministic checks: duration_too_short":
            raise
        if script_regenerations_used >= script_regeneration_limit:
            raise RuntimeError(
                "Generated audio is below the duration floor after the single "
                "script-regeneration allowance was used"
            ) from exc
        print(
            "[Duration Gate] 音声が配信許容下限に届かなかったため、"
            "同じ出典のまま目標尺へ近づける再構成を1回だけ行います。"
        )
        script_regenerations_used += 1
        raw_script = generate_radio_script(
            selected_terms,
            selected_matched,
            selected_general,
            model_name=model_name,
            avoid_topics=recent_topics,
            episode_format=episode_format,
            spec=format_spec,
            duration_retry=True,
            role_plan=dialogue_role_plan,
            **stock_script_kwargs,
        )
        script, generated_public_topic, markers_removed = split_and_clean_script_output(raw_script)
        template_markers_removed += markers_removed
        if not script:
            raise RuntimeError("Duration retry script generation failed")
        final_similarity = max_recent_similarity(script, history_manifests)
        if final_similarity >= duplicate_threshold:
            raise RuntimeError(
                f"Duration retry script is too similar to a recent episode ({final_similarity:.2f}); "
                "publication stopped"
            )
        try:
            script_length = validate_script_length(script, format_spec)
        except EpisodeFormatError as duration_length_error:
            raise RuntimeError(
                "Duration retry script exceeded the script-length gate; "
                "additional generation is blocked"
            ) from duration_length_error
        dialogue_style = validate_dialogue_style(script)
        dialogue_register = validate_dialogue_register(script)
        # 再生成予算は使い切っているので、残っていれば公開せず止める。
        placeholder_check = validate_no_placeholders(script)
        source_hedging = validate_source_hedging(script)
        print(
            f"[Duration Gate] 再生成台本: {script_length['character_count']}文字"
        )
        try:
            script, retry_greetings = ensure_script_greetings(
                script,
                topic=generated_public_topic or script_topic,
                role_plan=dialogue_role_plan,
            )
            greetings_info = retry_greetings
            if greetings_info["opening_fallback_added"]:
                print("[Warning] Opening greeting was missing; added fallback opening.")
            if greetings_info["closing_fallback_added"]:
                print("[Warning] Closing greeting was missing; added fallback closing.")
        except Exception as exc:
            print(f"[Warning] Failed to ensure script greetings: {exc}; proceeding with current script.")
        with open(script_path, "w", encoding="utf-8") as f:
            f.write(script)
        synthesis_success = await synthesize_podcast(
            script_path, output_mp3_path, speech_rate=format_spec.speech_rate
        )
        if not synthesis_success:
            raise RuntimeError("Duration retry audio synthesis failed")
        audio_quality = require_audio_quality(
            output_mp3_path, format_spec.audio_thresholds.to_runtime()
        )
    print(
        "音声品質ゲート通過: "
        f"{audio_quality['duration_seconds']:.1f}秒, "
        f"平均{audio_quality['mean_volume_db']:.1f}dB, "
        f"最大{audio_quality['max_volume_db']:.1f}dB"
    )
    dialogue_role_check = validate_dialogue_roles(
        script, dialogue_role_plan, enforce=False
    )
    if not dialogue_role_check["passed"]:
        print("[Dialogue Role Audit] 割当どおりの話者構成を確認できませんでした。")
    gemini_qa = run_shadow_audio_qa(output_mp3_path)
    print(f"Gemini音声シャドー監査: {gemini_qa.get('status')}")
        
    # 6. ポッドキャストXML(RSSフィード)の生成とアーカイブ保存 (GitHub Actions上でのみ本番アーカイブを更新)
    print("\n[Step 6] ポッドキャストRSSフィードを生成し、アーカイブを更新しています...")
    if trial_mode:
        original_topic = (
            broadcast_news[0].get("title", "最新AIニュース")
            if broadcast_news
            else "最新AIニュース"
        )
        public_topic = choose_public_topic(original_topic, generated_public_topic)
        report = build_trial_report(
            trial_id=trial_artifacts["directory"].name,
            generated_at=run_now_jst.isoformat(),
            editorial_profile_version=editorial_profile_version,
            format_config_version=formats_config.config_version,
            public_topic=public_topic,
            news_urls=[item.get("link", "") for item in broadcast_news],
            script=script,
            audio_path=output_mp3_path,
            deterministic_checks={
                "recent_episode_count": len(history_manifests),
                "initial_script_similarity": round(first_similarity, 4),
                "final_script_similarity": round(final_similarity, 4),
                "duplicate_threshold": duplicate_threshold,
                "used_news_only_fallback": used_news_only_fallback,
                "news_selection": news_selection,
                "audio_quality": audio_quality,
                "script_length": script_length,
                "script_regenerations_used": script_regenerations_used,
                "dialogue_style": dialogue_style,
                "dialogue_register": dialogue_register,
                "script_repetition": script_repetition,
                "template_markers_removed": template_markers_removed,
                "placeholder_check": placeholder_check,
                "dialogue_roles": dialogue_role_plan,
                "dialogue_role_check": dialogue_role_check,
                "scheduled_format": scheduled_format,
                "format_fallback_reason": format_fallback_reason,
                "format_config_version": formats_config.config_version,
                "degradations": degradations,
                "greetings": greetings_info,
            },
            qa_result=gemini_qa,
        )
        report_path = write_trial_report_atomic(trial_artifacts["report"], report)
        print(f"Phase 10非公開トライアルを保存しました: {report_path.parent}")
    elif os.getenv("GITHUB_ACTIONS") == "true":
        archived_filename = archive_today_podcast(now=run_now_jst)
        if archived_filename:
            episode_id = os.path.splitext(archived_filename)[0]
            archived_path = os.path.join(base_dir, "episodes", archived_filename)
            duration_seconds = int(MP3(archived_path).info.length)
            original_topic = (
                curriculum_topic.title
                if episode_format == "stock" and curriculum_topic is not None
                else (
                    selected_terms[0].get("name", "AI学習トピック")
                    if episode_format == "stock" and selected_terms
                    else (
                        broadcast_news[0].get("title", "最新AIニュース")
                        if broadcast_news
                        else "最新AIニュース"
                    )
                )
            )
            public_topic = choose_public_topic(original_topic, generated_public_topic)
            primary_topic = public_topic
            used_news = broadcast_news
            checks_payload = {
                "recent_episode_count": len(history_manifests),
                "initial_script_similarity": round(first_similarity, 4),
                "final_script_similarity": round(final_similarity, 4),
                "duplicate_threshold": duplicate_threshold,
                "used_news_only_fallback": used_news_only_fallback,
                "news_selection": news_selection,
                "audio_quality": audio_quality,
                "script_length": script_length,
                "script_regenerations_used": script_regenerations_used,
                "dialogue_style": dialogue_style,
                "dialogue_register": dialogue_register,
                "script_repetition": script_repetition,
                "template_markers_removed": template_markers_removed,
                "placeholder_check": placeholder_check,
                "source_hedging": source_hedging,
                "dialogue_roles": dialogue_role_plan,
                "dialogue_role_check": dialogue_role_check,
                "scheduled_format": scheduled_format,
                "format_fallback_reason": format_fallback_reason,
                "format_config_version": formats_config.config_version,
                "degradations": degradations,
                "greetings": greetings_info,
                "script_generation": script_generation_summary(),
                "article_fetch": article_fetch_summary(),
            }
            if episode_format == "stock":
                checks_payload.update(
                    {
                        "pillar": pillar,
                        "scheduled_pillar": scheduled_pillar,
                        "pillar_fallback_reason": pillar_fallback_reason,
                        "curriculum_id": curriculum_topic.id if curriculum_topic else None,
                    }
                )
            manifest = build_manifest(
                episode_id=episode_id,
                broadcast_date=broadcast_date,
                selected_terms=selected_terms,
                primary_topic=primary_topic,
                news_urls=[item.get("link", "") for item in used_news],
                script=script,
                audio_path=archived_path,
                duration_seconds=duration_seconds,
                deterministic_checks=checks_payload,
                publish_status="published",
                gemini_qa_summary=gemini_qa,
                episode_format=episode_format,
                editorial_profile_version=editorial_profile_version,
                public_topic=public_topic,
            )
            manifest_path = write_manifest_atomic(manifest, manifests_dir)
            print(f"Episode manifest saved: {manifest_path}")
            # 台本を manifest の隣に残す。音声は既に公開済みなので新たな露出はなく、
            # 品質を後から調べるときに本文が無いと何も分からない
            # （2026-09-20 の調査では台本が残っておらず、実回数を数えられなかった）。
            scripts_dir = os.path.join(base_dir, "episode_scripts")
            os.makedirs(scripts_dir, exist_ok=True)
            script_archive_path = os.path.join(scripts_dir, f"{episode_id}.txt")
            with open(script_archive_path, "w", encoding="utf-8") as handle:
                handle.write(script)
            print(f"Episode script saved: {script_archive_path}")
            proposal_path = write_improvement_proposal(
                qa_result=gemini_qa,
                episode_id=episode_id,
                broadcast_date=broadcast_date,
                reports_dir=os.path.join(base_dir, "quality_reports"),
            )
            if proposal_path:
                print(f"Audio improvement proposal saved: {proposal_path}")
            generate_podcast_rss()
        else:
            print("[Error] 音声ファイルのアーカイブに失敗しました。")
            sys.exit(1)
    else:
        print("ローカル環境での実行を検知しました。配信RSSとepisodes/へのアーカイブは更新せず、todays_podcast.mp3 の生成のみに留めます。")
    
    # 7. 復習履歴のアップデート (クラウド学習ストア時は episode_manifests から自動集計するため不要)
    print("\n[Step 7] 復習履歴の更新を確認しています...")
    using_cloud_store = is_cloud_learning_store_configured() or any(
        term.get("source") == "cloud_github" for term in selected_terms
    )
    pending_review_terms = terms_requiring_review_update(
        selected_terms, broadcast_date
    )
    if trial_mode:
        print("Phase 10非公開トライアルのため、復習履歴は更新しません。")
    elif using_cloud_store:
        print("クラウド学習ストア利用中のため、復習履歴は episode_manifests から自動集計します（外部DBへの書き戻し不要）。")
    elif not selected_terms:
        print("ニュース特集として生成したため、Notionの復習履歴は更新しません。")
    elif not pending_review_terms:
        print("当日の復習履歴は反映済みのため、Notionを再更新しません。")
    elif should_update_notion_review(
        existing_today, selected_terms, broadcast_date=broadcast_date
    ):
        for term in pending_review_terms:
            update_term_review_status(term["id"], term["review_count"])
        if is_notion_configured():
            print("Notion DBの更新がすべて正常に完了しました！")
        else:
            print("ローカルモックDB(notion_mock_db.json)の更新が完了しました。")
        
    print("\n==================================================")
    print(" 全自動AIニュース学習音声化処理が正常に完了しました！")
    print("==================================================")

def main():
    load_dotenv()
    try:
        # 非同期メイン関数を実行
        asyncio.run(async_main())
    except Exception as exc:
        print(f"[Fatal] Pipeline stopped safely: {type(exc).__name__}: {exc}")
        raise SystemExit(1) from exc

if __name__ == "__main__":
    main()
