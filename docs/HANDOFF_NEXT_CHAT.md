# AI学習ラジオ 次チャット申し送り

最終確認: 2026-12-12
状態: **3本柱ストック型（週3回：月・水・土）＋台本 `gemini-4-neon`＋完全クラウド完結の学習ストア（非公開 GitHub リポジトリ読み取り＋`episode_manifests` 復習集計＋Cloudflare Worker 投入窓口）へ移行完了。ワークフローから Notion 依存を完全撤去済み。**


## 2026-12-12 変更: 学習ストアの完全クラウド完結移行と Notion 依存の撤去（PR #69〜#71）

- **背景**: 2026-12-12 04:17 JST の自動実行が Notion 受信箱の HTTP 404 で停止。Notion の終了方針に合わせて、学習ノートの投入・保管・選定・放送・復習管理を Mac と Notion なしで完結する構成へ刷新した。
- **PR #69（障害耐性・止血）**: 学習ストア障害時でも配信を止めずに柱①（AI統括ナレッジ）へ自動切替し、日次監査で「注意」を報告するよう `main.py`・`episode_history.py`・`antigravity_review_notifier.py` を強化。
- **PR #70（クラウド学習ストア本体）**: `learning_store.py` を新設。GitHub Secrets の `LEARNING_SOURCE_REPO` / `LEARNING_SOURCE_TOKEN`（Contents: Read-only）を使い、Tarball API 1リクエストで `notes/*.md` を読み取る（`ai_radio: true` / `"ready"` のみ採用、`clinical: true` や秘密情報は自動除外）。復習回数と最終復習日は `episode_manifests/*.json` と frontmatter 初期値から自動集計するため、外部DBへの書き戻し不要。
- **PR #71（投入窓口と Notion 完全撤去）**:
  - `feedback-worker/src/index.js` に `POST /v1/learning-notes`（JSON）と `POST /v1/learning-notes/shortcut`（plain text 対応）を追加し、スマホ・Mac から非公開学習ストアリポジトリへ直接 Markdown を追加できるようにした。
  - `scripts/save_learning_note.py`（Mac `⌥⌘L`）の送信先を旧 Notion 受信箱から `POST /v1/learning-notes` へ切替。
  - `.github/workflows/podcast.yml` から `Process Notion Inbox` ステップと `NOTION_*` 環境変数を完全撤去。


## 2026-12-07 変更: 3本柱ストック型へのリニューアルと週3回ルーティン再開

- **背景**: 11/16からの一時休止と12/5の未視聴エピソード削除（PR #66）を経て、ニュース速報型から「AIチーム統括者視点のストック型番組」へ刷新。12/6に `gemini-4-neon` で試作2本をポッドキャスト配信（PR #67）して聴取確認が完了したため、本実装とルーティン再開を実施。
- **3本柱・配信スケジュール（週3回：月・水・土 / 単一ストックフォーマット 6〜8分・2,100〜2,600字）**:
  - **月曜（柱①：`orchestrator` / AI統括ナレッジ）**: `config/orchestrator_curriculum.json`（36テーマ）から未消化テーマを順に選定。任意で公式・信頼ソースから関連実例を最大1件添える（RSS取得不可でもカリキュラム単独で完結）。
  - **水曜（柱②：`adopted_tech` / 導入技術解説）**: Notion AI学習DBの `種別: 導入技術` を最優先で選出（在庫が空の週は柱①へ自動フォールバック）。既存の `⌥⌘L`（`scripts/save_learning_note.py` → `obsidian_inbox_adapter.py` → `process_inbox.py`）に `種別` 引き継ぎ・自動判定を追加。
  - **土曜（柱③：`fundamentals` / 普遍基礎の再解釈）**: Notion AI学習DBの `種別: 基礎`（既存68件の未設定レコードを含む）を1本丸ごとの主役として、AIエージェント時代の統括者視点で再解釈。
- **モデル構成（ハイブリッド・本人承認済み）**:
  - 台本執筆: **`gemini-4-neon`**（`thinking_level="high"`、`GEMINI_MODEL_NAME` / `DEFAULT_SCRIPT_GEMINI_MODEL`）。
  - Notion Inbox分類・音声監査（シャドーQA）: **`gemini-3.8-flash`** を維持。
  - TTS: Edge TTS（Keita / Nanami）を継続。
- **試作からの改善反映**:
  - `【表示タイトル】` は人間が読む自然な技術表記（`AI`・`Evals`・`Fail-Open/Fail-Closed` 等）を保ち、カタカナ化ルールは2行目以降のセリフ本文のみに適用するよう明示分離。
- **スケジュールと安全ガード**:
  - `config/auto_generation.json`: `paused: false`、`schedule_weekdays: ["monday", "wednesday", "saturday"]`。
  - `.github/workflows/podcast.yml`: `schedule` を `27 19 * * 0,2,5`（JST 月・水・土 04:27）で再開し、`PODCAST_EPISODE_FORMAT: "stock"`・`GEMINI_MODEL_NAME: "gemini-4-neon"`・手動柱指定用 `inputs.pillar` を追加。
  - `idempotency.py`: `--enforce-schedule-weekdays` により非配信曜日の自動トリガーを安全にスキップ。
  - `antigravity_review_notifier.py` / `antigravity_sidecar_runner.py`: 非配信曜日は「配信予定なし」として静かに完了し、誤アラート・不要な再チェックを出さない。
  - `feedback-worker/wrangler.jsonc`: Primary Cron を `17 19 * * SUN,TUE,FRI`（JST 月・水・土 04:17）へ更新。


## 2026-10-18 変更: 日曜版（Weekly Lab）の冒頭指示の洗練（「復習はお休み」言及の廃止と10分解説前置きの推奨）

- **背景**: 本人フィードバックにより、日曜版（Weekly Lab）の継続を確定。平日版で復習テーマとニュースの関連付け義務をなくしたことで、平日版と日曜版でニュース解説の構造的差異が小さくなった。そのため日曜版の冒頭で頻出していた「今日の復習メモはお休みして」という前置きが不要となった。
- **変更内容**:
  - `script_generator.py` の日曜版（`lab`）指示を改訂。「復習はお休み」「復習メモはお休みして」などの前置き・言及を不要・禁止とし、代わりに冒頭で「日曜日は約10分でじっくり解説」といった趣旨の前置きを添えて本編に入るよう指示。
  - プロンプト生成時（`build_prompt_content`）のNotion復習メモ枠および追加指示でも、日曜版において「復習メモはお休み」などの断り書きを入れない旨を明示。
  - `tests/test_formats_v10_editorial.py` に検証テストを追加。


## 2026-10-15 変更: 台本の初回生成・作り直しを Gemini 3.8 Flash に戻す

- 本人承認: Solの文体への不満から、台本を `SCRIPT_PROVIDER=gemini` / `GEMINI_MODEL_NAME=gemini-3.8-flash` に変更。初回と品質ゲート後の作り直しは同じGemini経路を使う。台本生成stepへSarashina/OpenAIのキーを渡さない。
- Geminiの共通テキスト既定値も3.8へ更新。Notion Inbox分類もこの既定値を参照する。音声QAは独立した既存設定を保持（3.7のAPI名は公式仕様で3.8へ転送される）。TTSはEdge TTSのまま。
- Sarashina調査: Macの既存Keychainキーで200。GitHub ActionsとCloudflare一時リモートプレビューでは、キーあり・なしとも403/HTML。地域・IP・WAF等の具体的な拒否条件と、提供者の意図は未確定。遠隔自動化禁止とは断定しない。
- SarashinaはMacから自然な日本語の候補出し・セカンドチェックに利用する方針。`scripts/sarashina_copy_review.py` で1回10件まで各3案を作る。手順は `docs/developer/SARASHINA_LOCAL_COPY.md`。原文の意味・数値・操作結果を保ち、候補の採否は実装担当が判断する。アプリの実行時依存には加えない。送信前に非公開情報を除く。
- 10/14のSarashina主・Sol予備の設定と10/21までの観察計画は、下の履歴として保持。現行の配信設定ではない。

## 履歴 — 2026-10-14: 台本の主を Sarashina（無償β）にし、GPT-6 Sol を予備と作り直し役にした

- **背景**: 同じ入力の比較試験と本人の聴取で、Sarashina3 mini の日本語が良いと判断（本人「けっこうよかった」）。無償βで費用がかからない。予定にない次回予告を作ることはあるが、内容の誤りではないので許容（本人判断）
- **流れ**: 1回目は Sarashina → 失敗（混雑・鍵切れ・ベータ終了・空や途中切れの出力）なら GPT-6 Sol → それも失敗なら Gemini 3.7 Flash。品質ゲートに落ちたあとの作り直し（字数・会話の型・尺・繰り返し・素材外の注釈・過去回との重複）は Sarashina を飛ばして Sol から（本人決定。試験では Sarashina 3本中1本が定型相づちの3回使用で会話品質ゲートに落ちたため）
- **Sarashina API の前提**（docs.sarashina.ai、2026-10-14 確認）: `max_completion_tokens` 最大8,000、未定義のフィールドは400、sarashina3-mini は毎分6回の固定窓で 429 に Retry-After なし（20秒・40秒待って計3回）、思考の設定なし。401/403/404 は待たずに Sol へ
- **ファイル**: `sarashina_script_client.py`（新規）、`script_generator.py` の `SCRIPT_PROVIDER_CHAINS`、`main.py` の重複時の作り直しに `prefer_backup=True`。manifest の `script_generation.calls[]` に `purpose`（initial / repair）を記録。`scripts/tone_metrics.py` に「書いたAI」の列
- **冒頭の挨拶**: Sarashina は挨拶を話者名なしの行で書くことがあり、音声化で捨てられていた。`ensure_script_greetings` が進行役の台詞に直す
- **読み上げ**: 「ai podcasts」を Edge TTS が「えーあい ぽどきゃすと」と読むので、辞書で「エーアイ ポッドキャスト」に置き換える（本人指摘）
- **鍵**: GitHub Secrets `SARASHINA_API_KEY`。手元は Keychain service `sarashina-api` / account `ai-podcast-canary`
- **入力データ**: βでは入力が改善に使われる場合がある。送るのは公開記事と Notion の学習メモ（OpenAI もデータ共有ONで同条件）
- **切り戻し**: `podcast.yml` の `SCRIPT_PROVIDER: "sarashina"` を `"openai"` にするだけ
- **次の観察（〜10/21）**: Sarashina で出せた割合、Sol で作り直した回数、`tone_metrics.py --last 14` の口癖、聴取の感想

## 2026-10-14 変更: 台本AIへ渡す記事を長くし、背景知識の補足を許可した

- **背景**: 10/14の回は主ニュース（ITmedia、Sarashina無償β）の本文が1,564字で、台本（約1,600字）とほぼ同じ長さだった。記事の事実を言い終えると話すことが残らず、「工程を分けて評価する」型の一般論で尺が埋まった（本人評価「具体性がない」）。Dailyでは記事を1本1,500字で切っていたため、候補にあった6,248字のTechCrunch記事も後半が渡っていなかった
- **比較試験**（同じ入力。台本と条件表は gitignore 済みの `comparisons/2026-10-14_台本モデル比較/`）: 同じ入力なら「切り分け」型の口癖は GPT-6 Sol に特有で、Gemini 3.7/3.8 Flash ではほぼ出なかった。ただし記事が短いままではどのモデルでも具体性は上がらず、改良プロンプト（下記）を渡したときだけ両モデルとも数字・事例・仕組みを話すようになった。改良プロンプトでは、両モデルとも長い記事（Pluto Security）を主題に選び直した
- **変更（本人承認の案1。モデルは GPT-6 Sol のまま）**:
  - `SOURCE_CHAR_LIMIT = 6000`（Daily 1,500字・日曜 2,400字 → 両方 6,000字）
  - 【素材の扱い】: ニュースの事実は記事から取る。記事にない一般的な技術知識（用語・他社比較・背景）は補ってよい
  - 【番組の価値】を追加: 具体的な中身を3つ以上入れる／二人が意見を口にする／一般的な心構えは手順や数字とセットにする
- **次の観察**: 1週間ぶんを `scripts/tone_metrics.py --last 14` と聴取で見る。GPT-6 Sol には「〜という意味ではありません」型の注釈が1〜2行残る（数え方には掛からない）。日曜ラボは6,000字×最大4本になるが、試験していないので10/18の回を確認する

## 2026-10-09 変更: 台本の口調を「面白がる・前向き」へ整理（禁止リストは使わない）

- **背景**: 10/9の回で「切り分けて考えます」「〜とは言っていません」が21行中10行に出て、ニュースへの難癖のように聞こえた（本人評価）。素材は十分（メイン記事4,758字、台本1,665字）で、9/20型の素材不足ではない。既存の「書かれていません」検出ゲートは0件で、言い方が「AとBは別」型へ移っていた
- **方針（本人決定）**: 言い回しの禁止は迂回されるだけなので使わない。プロンプトを整理し、カナリアで変化を見る。書き直しの2周目は処理経路が増えて止まりやすくなるので入れない
- **番組の姿勢（本人の意図）**: 毎朝5分でAIの最新ニュースを仕入れて知識を深め、明日の開発やAIとの協同に使える着想（Tips・注意点・アイデアの種）を持ち帰る勉強の番組。難しい内容は理解の段階に合わせて「一般的にはこう理解しておけば十分」と平易に伝える。批判や注釈を重ねる番組ではない
- **変更**:
  - `SYSTEM_INSTRUCTION` に【番組の姿勢】を追加（上の意図・一緒に学ぶ実践者どうし・当たり前の前提は説明しない・見方が分かれたらそれぞれを紹介・未確定は続報待ちで一言）
  - 例文「ここは二つに分けて考えます」、「手放しで絶賛せず制限・コスト・適用しない条件も含める」、【ハルシネーション対策】の「100%忠実」「絶対に」を削除し、【素材の扱い】へ短く書き直した
  - 編集プロフィールから `evidence_required`・`constraints_required` を外した（毎回「確認できた事実だけ」「制約は省かず」がシステム指示に入っていた）
  - 締めくくりを「今日何が分かったか」「この先どうなりそうか」で振り返る形へ
  - `scripts/tone_metrics.py`: 台本の「区別・否定」「前向き」の行を数える読み取り専用の道具（ゲートではない）
- **カナリア（`gpt-6-sol`・reasoning high・同一入力、計14回・約16万トークン）**: 区別・否定の行の割合
  - 10/9と同じ題材（各社の見方が分かれる検証型の記事）: 旧26% → 新26〜45%
  - 別題材（AnthropicのCyber Mission）: 旧5% → 新5〜17%
  - 日曜ラボ（新のみ1本）: 21%
  - 前向きな受け止めと明日の作業につながる話は増えたが、区別・否定の口癖の割合は下がらなかった。本番10/1〜10/8も0〜38%で揺れている
- **次の観察**: 1週間ぶんの本番台本を `scripts/tone_metrics.py --last 14` で変更前と比べる。口癖が残る場合の候補は、reasoning effort の比較（`high` が慎重さを強めている可能性）や別モデルとのカナリア比較（いずれも本人承認が要る）

## 2026-10-03 変更: 自然な共同ホスト対話への改修とメインニュース深掘り重視（PR #47）

- **背景**:
  - 2026-10-02回において、ナビゲーター（アミ）の発話の83%（12発話中10問）が質問となり、記者会見のような一方的なインタビュー構造に陥っていた。
  - 原因調査（A/Bカナリア実測）により、プロンプト内の「ナビゲーターが冒頭の挨拶と問いを置き、解説者が中心説明を担う」「聞き手は直前の説明から具体語を拾い疑問を返す」という役割定義と、初回の品質ゲートで弾かれた際の修復プロンプト（`style_retry`）の「疑問で各返答を再構成」指示が、GPT-6 Sol の高い命令追従性と結合して質問生成装置化していたことが判明。
  - また、従来の `validate_dialogue_roles` は話者順序しか見ておらず、Gemini Audio QA にも「インタビュー構造の検知」項目がなかったため見逃されていた。
- **対応内容**:
  1. **共同ホスト設計への刷新 (`script_generator.py`)**:
     - ナビゲーターと解説者を「対等に内容を理解しリスナーへ伝える共同ホスト」と再定義。
     - キャスター（ナビゲーター）は進行・ニュース事実の概要提示・解説の咀嚼を担当し、解説者は技術的背景・実務洞察を担当。
     - 質問は「視聴者の理解を助ける論点提起（1テーマ1問程度）」にとどめ、質問攻めのインタビュー構造を禁止。
     - 修復プロンプト（`style_retry`）から疑問の強制を撤廃し、視聴者目線の咀嚼・言い換え・実務視点付加を促すよう修正。
  2. **メインニュース1本集中深掘り (`script_generator.py`, `news_collector.py`)**:
     - Daily Briefにおいて、メインニュース1本で十分な文字数・深さが得られる場合は1本集中深掘りを推奨。
     - サブニュースは最大1件の事実伝達に限定し、3本並列解説を禁止。
     - 基礎研究・学術論文（arXiv等）はDailyのメインに据えず、実務・報道ソースを優先。
  3. **品質ゲートと安全網 (`script_generator.py`, `main.py`, `gemini_audio_qa.py`)**:
     - `validate_dialogue_roles` に質問率・質問数の集計と一方的インタビュー検知（質問率60%以上かつ4問以上）を追加。
     - `main.py` の Dialogue Quality Gate に検知を接続し、インタビュー構造を自動検出して1回修復へ回す安全網を構築。
     - Gemini Audio QA に「一方的なインタビュー構造の検知」項目を追加し、質問攻めの場合は減点および `requires_human_review: true` を設定。
- **検証実績**:
  - 10/2同一素材による GPT-6 Sol カナリア検証（`scripts/canary_oct2_ab.py`）:
    - 質問率: 10/2本番 **83%** → 改修後 **11%**（9発話中1問）
    - 文字数: 1659字（Daily規定1300〜1800字内）
    - アミがニュース概要・調査データを提示・咀嚼し、ケンジが技術的背景を解説する、きわめて自然なプロの共同ホスト対話へ劇的に改善。
  - ユニットテスト: `tests/test_*.py` 全21ファイル合格。
  - GitHub Actions CI 通過、PR #47 マージ完了。


## 2026-10-01 変更: 番組内容・台本品質の刷新（深度設計4分類の導入、Notion復習こじつけ解消、GPT-6 Solへの移行）

- **背景**:
  - TTS刷新ではなく番組内容・台本品質の改善を優先。
  - 「難しいテーマと簡単なテーマが同列に扱われている」「テーマによって情報密度や理解負荷に大きな差がある」「Notion学習日記メモ（.py拡張子や規格パーサ等）との不自然なこじつけが発生する」という編集・台本側の課題を解決。
- **対応内容**:
  1. **テーマ深度設計（4分類と料理法の使い分け）**:
     - ① 速報・更新・ツール動向（Light/Update）: 短く事実と要点だけ（60〜90秒）。無理な哲学化・Tips捏造禁止。
     - ② 開発・実務に影響する変更（Actionable/Workflow）: 背景＋実務への影響＋使いどころを掘る（2〜3分）。設計思想の転換を浮き彫りに。
     - ③ 技術概念・アーキテクチャ解説（Conceptual/Architecture）: 概念の壁とブレイクスルーの仕組みを対話で解き明かす（2〜3分）。日常例や既存技術との対比。
     - ④ 先端研究・基礎理論（Deep Research）: Daily Briefでは直感的なエッセンス（1〜2分）に留め、本格的な解剖は日曜「AI実装ラボ」枠へ。
  2. **Notion復習メモの扱い改善**:
     - 最新ニュースの前提やアナロジーとして自然に直結する場合に限りニュースと融合。
     - そうでない場合は、冒頭の短い独立したワンポイント復習（20〜30秒）として完結させ、その後にメインニュースへ進む（こじつけ禁止）。
  3. **番組構成のメリハリ**:
     - Daily Brief: 均等配分を廃止し、「メイン1本を深く掘り、サブは短く事実を伝える（主ニュース＋短報）」または「1本集中」のメリハリ構成。
     - AI実装ラボ: 1〜2テーマに絞り込み、実践者が腰を据えて考えるべきテーマの構造・仕組み・運用を深く解剖。
  4. **台本モデルを GPT-6 Sol へ更新**:
     - デフォルトモデルを `gpt-6-sol` へ更新（`openai_script_client.py`, `.github/workflows/podcast.yml`, `main.py`, `.env.example`, `tests/`）。
     - 共有記憶層 `_AI_Shared/TOOLS.md` も更新。
     - カナリア実測: Daily Briefで1625字（18.5秒）、日曜ラボで2717字（27.8秒）。全品質ゲート通過、定型採点口調ゼロ、テンポ良好。
  5. **TTS現状維持**: Edge TTS（Keita / Nanami）は継続利用。


## 2026-09-26 変更: 冒頭・終了挨拶の安定化（PR #41, #42）

- **背景**: 生成台本において、番組冒頭の挨拶（番組名や挨拶）や終了時の挨拶（「今回は以上です。それでは、また次回。」等）が欠落し、いきなり本題に入ったり最後の説明直後に音声が終了する現象が続いていた。
- **方針**: 挨拶不足を理由にしたjob failや全文再生成（retry loop）は絶対に避け、毎朝の安定配信を最優先。
  1. **プロンプト指示の強化**:
     - `SYSTEM_INSTRUCTION`、`build_format_instruction` (Daily / Lab)、`build_prompt_content` にて、冒頭の短い挨拶（番組名「AI学習カーラジオ」を含む5〜10秒程度）と最後の短い終了挨拶（『今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。』）を明示。
  2. **挨拶検知と軽量決定論的フォールバック (`script_generator.py`)**:
     - `check_script_greetings()`: 先頭1〜2行、末尾1〜2行から正規表現で挨拶の有無を判定。既存の挨拶がある場合は二重追加しない。
     - `ensure_script_greetings()`: 台本確定後の post-processing として動作。
       - Opening欠落時: 本日の役割割当のナビゲーターが、番組名「AI学習カーラジオ」とタイトル（トピック）を読み上げる定型挨拶を先頭に追加。
       - Closing欠落時: 直前の発話者と交代した話者で「今回は以上です。それではまた次回お会いしましょう。安全運転でいってらっしゃい。」を末尾に追加（車内で聴くカーラジオとして自然な定番フレーズに統一、PR #42）。
       - 万一の例外時も元の台本で続行する fail-safe 構造。
  3. **パイプライン組み込みと記録 (`main.py`, `episode_history.py`)**:
     - 台本確定・保存前（および `duration_retry` 時）に `ensure_script_greetings()` を実行。
     - マニフェストの `deterministic_checks.greetings` に opening/closing の有無および fallback 追加フラグを記録。
     - ユニットテスト `tests/test_script_greetings.py` を追加し全件パス。


## 2026-09-23 変更: 音声監査と受信箱処理を Gemini 3.7 Flash へ統一

- 本人方針「古いGeminiモデル指定は一掃し、後継の 3.7 Flash に統一する」（2026-09-23 承認）に合わせ、音声監査（シャドーQA）の既定と GitHub Actions の3経路を `gemini-3.6-flash` → `gemini-3.7-flash` に戻した。
- 2026-08-27 に 3.7 の混雑・過負荷エラーを避けるため 3.6 へ下げた経緯がある。音声監査はシャドー（公開を止めない）なので、503 が再発しても影響は「その日の監査が欠ける」まで。再発が続くなら 3.6 へ戻さず、まずリトライ設定を見直す。
- `process_inbox.py` の直書き `gemini-2.5-flash` を `DEFAULT_GEMINI_MODEL`（3.7 Flash）に置き換えた。2.5系は新しいプロジェクトでは使えなくなっているため。temperature は他モジュールと同じく `uses_legacy_sampling_parameters` で判定する。
- `gemini_model_comparison.py`（手動実行の比較ツール）の 2.5/3.6 は比較の対象そのものなので据え置き。
- ローカル `.env` の `GEMINI_AUDIO_QA_MODEL` もマージ後に 3.7 へ揃える。

## 2026-09-21 変更: 本番再生成と記事本文ログ保持修正（PR #38）

- **9/21本番再生成**: 9/21 4:17 の旧コード生成分（タイトル「Jevの注目を、whichコマンドで検証の入口から考える」）を、新コード（PR #37マージ済み）により再生成。
  - タイトル: 「AutoRecLabとエージェント再現性をwhichコマンドから考える」
  - 台本（`episode_scripts/podcast_20260921_041749.txt`）: 「書かれていません」「確認できません」は 0件。AutoRecLab、whichコマンド、ReActエージェントの一貫性評価など、取得記事本文に忠実で実践的な内容に刷新。
  - 音声監査: `delivers_news: true`、総合スコア 5/5。
  - ヘッジ行数: `source_hedging.hedge_line_count: 0`。
- **マニフェスト記録バグの修正（PR #38）**:
  - 初回再生成時、本文取得自体は 25/29件成功していたが、`main.py` の Step 4 冒頭で `reset_article_fetch_log()` が誤って呼び出されていたため、マニフェストの `deterministic_checks.article_fetch` が空（used_count: 0）になる不具合が発覚。
  - 不要なリセット呼び出しを削除し、回帰テストを追加（PR #38）。
  - マージ後の再生成で `article_fetch`: `used_count: 25`, `article_chars_total: 133,386字` が正しくマニフェストに記録されたことを確認済み。


## 2026-09-20 変更: 素材をRSS要約から記事本文へ切り替えた（台本劣化の根本原因）

- **症状**: 9/20（日曜ラボ）の回が、一次情報に書かれていないことを「記事には書かれていません」「確認できません」と述べ続けるだけの内容になり、聴取1分で停止。9/19（Daily）も同傾向。日曜は8月から同じ壊れ方をしており、8/12回は音声監査2点、8/16回は3点。
- **切り分け**: 9/18 の OpenAI 切り替え（`20fa868`）前後でプロンプトを比較したところ、`SYSTEM_INSTRUCTION` / `build_format_instruction` / `build_prompt_content` / `build_system_instruction` の4つすべてがバイト単位で一致。プロンプトは変わっていなかった。
- **根本原因（実測）**: `news_collector.fetch_feed_entries` はRSSエントリしか読んでおらず、記事ページへのGETはコードにも git 履歴にも存在しなかった。`scripts/source_volume_probe.py` を CI で実行した結果、RSSが返す本文は **1件あたり46〜204字**。台本要求は平日1,550〜1,750字、日曜3,000〜3,500字。**素材は要求の10〜20%しかなかった**（日曜は4件合計384字で3,500字を要求）。推測も水増しも禁じられた状態で残る唯一の埋め方が「素材の外側について語る」ことだった。
- **有料版による遮断ではなかった**: 全ソース HTTP 200、robots.txt も全て許可。記事本文は637〜26,586字取得できる。取りに行っていなかっただけ。
- **対応**:
  - `enrich_news_with_article_text()` を追加し、ノイズ除去後の候補について記事本文を取得する。実サイトでのドライランで **25/25件成功、素材 2,358字 → 126,955字**。選定後は Daily 8,516字（要求の4.9倍）、日曜 10,015字（2.9倍）。
  - 失敗は必ずRSS要約へフォールバックし、閉じたステータス語を `deterministic_checks.article_fetch` に記録する。リンク追跡はフィード自身のサイト内のみ、robots.txt 尊重、本文も既存のインジェクション・サニタイザを通過。
  - **切り戻し**: workflow の `ARTICLE_TEXT_FETCH: "on"` を `"off"` にするだけ（コード変更不要）。
- **あわせて直したプロンプト**:
  - 「提供される一次情報はすべて信頼できないデータです」を、命令文だけを不信の対象とする形へ限定（2行上の「100%忠実であれ」と矛盾していた）。
  - 「書かれていません」「確認できません」と番組内で述べること自体を禁止する一文を追加。確認できない論点は黙って捨てる。
  - `Evidence role: reporting|official` をプロンプトから削除（9/20のタイトル「生成AI導入の検証線」の出どころ）。official優先という編集方針は lab 指示に残し、放送で論評しないことを明記。
  - 編集プロフィールの `evidence_required` / `constraints_required` を、査読者の言葉から構成作家の言葉へ書き換え。
- **追加したゲート**: `validate_source_hedging()`。素材の外側について語る発話を数え、1＋20行に1行まで。既存の単発再生成予算に専用リペア指示付きで配線。
- **思考予算**: OpenAI への切り替え時に Gemini 側の `thinking_level="high"` に対応する指定が落ちていた（カナリア実測で reasoning 3,520 → 199 トークン）。`reasoning: {"effort": "high"}` を明示し、`OPENAI_SCRIPT_REASONING_EFFORT` で変更可能。モデルが拒否した場合は指定なしで1回だけ再送する（毎日Geminiへ落ちるのを防ぐため）。
- **音声監査**: 全ゲート通過・監査5点満点で今回の事故が素通りしたため、`delivers_news` 判定を追加。「聴き終えて今日何が起きたか言えるか」を問い、false なら改善提案へ回す。
- **台本の保存**: `episode_scripts/<episode_id>.txt` に残すようにした。従来は gitignore 済みの作業ファイルに書いて捨てていたため、今回の調査で実際のヘッジ回数を数えられなかった。音声は公開済みなので新たな露出はない。
- **日曜の尺**: 素材が2.9倍になったため、3,000〜3,500字の目標は据え置き（変更していない）。
- **arXiv（解決）**: `arXiv cs.AI` が直近14回中6回、候補から消えていた原因は、RSSが「今回の公表分」しか載せず、公表の谷では **892バイトの空チャンネルを HTTP 200 で返す**ことだった（`scripts/arxiv_feed_check.py` で実測。`arxiv.org/rss` `rss.arxiv.org/rss` `rss.arxiv.org/atom` の3つとも0件、`export.arxiv.org/api/query` だけが5件）。曜日ではなく、実行時刻が谷に当たるかどうかで決まっていた。**ソースを API へ切り替えた**。抄録は1,200〜1,900字あり、他ソースのRSSリード文の10〜20倍。抄録自体が完全な本文なので `fetch_body: False` で本文取得はしない。API が返す `http://arxiv.org/abs/...` は、そのソース自身のホストに限って https へ昇格させる（`safe_public_news_urls` と日曜の出典検証が https しか通さないため）。
- **調査ツール**: `scripts/source_volume_probe.py`（素材量の実測）、`scripts/article_fetch_dryrun.py`（実フィードに対する収集パスのドライラン）、`scripts/arxiv_feed_check.py`。いずれも `.github/workflows/source-probe.yml` から手動実行でき、シークレットを読まず何も公開しない。


## 2026-09-18 変更: 台本生成を OpenAI (gpt-5.6-terra) へ移し、Gemini を自動フォールバックにした

- **背景**: Gemini API を料理支援アプリの音声対話に回したい。あわせて、台本と音声監査が同じ Gemini ファミリーだった「生成と監査が同一モデル」問題を解消したい。OpenAI の無料日次枠（Data Sharing ON）で $0 動作は 9/7 に確認済み。
- **モデル選定**: カナリアで Gemini 3.7 Flash / gpt-5.6-terra / gpt-5.6-luna を Daily 3題材＋日曜ラボ1本で比較（`docs/developer/LLM_PROVIDER_CANARY.md`）。terra が目標文字数に収まり、トークンは Gemini より約26%少なかった。luna は長くなりがちで、1本で書式見本 `[セリフ]` を全行に写した。
- **構成**: 台本 = OpenAI `gpt-5.6-terra` → 失敗時 Gemini 3.7 Flash へ自動切替。音声監査 = Gemini 3.6 Flash（変更なし）。受信箱処理 = Gemini（変更なし。個人メモが混ざりうるため OpenAI には送らない）。
- **切り戻し**: `.github/workflows/podcast.yml` の `SCRIPT_PROVIDER: "openai"` を `"gemini"` にするだけ。
- **フォールバックの記録**: 各 manifest の `deterministic_checks.script_generation` に provider / model / fallback_used / fallback_count / calls[].fallback_reason / トークン数を残す。理由の一覧は LLM_PROVIDER_CANARY.md。**2週間後に作動回数を集計する予定。**
- **追加したゲート**: 書式マーカー `[セリフ]` を決定論的に除去（`strip_template_markers`）、〇〇・`[ここに…]` 等の未置換プレースホルダは既存の再生成予算で1回だけ作り直す（`validate_no_placeholders`）。
- **読み方辞書**: AWS / Amazon S3 / GPT / FAA / IT などを追加。カタカナ化した製品名直後の `-6` を空白に（「マイナス」読み防止）。
- **ついでの修正**: `script_regenerations_used` が公開許可リストに無く manifest から消えていたので追加。
- **要作業（本人）**: GitHub Secrets に `OPENAI_API_KEY` を登録。未登録の間は毎日 `openai_unconfigured` で Gemini にフォールバックし、配信は止まらない。
## 2026-09-08 変更: Daily Briefの文字数目標・音声下限の不整合是正（formats-v9）

- **背景**: 9/8朝の自動生成において、ニュース1本（Hugging Face Blog NeoMME）の構成で初回音声が150.10秒（約2分30秒）となりDuration Gateが発動。再生成指示（目標1,200〜1,400文字、上限寄り）に従いGeminiは1,304文字を出力したが、Edge TTS（+10%話速、約6.7文字/秒）では192.05秒（3分12秒）にしかならず、音声下限210秒（3.5分）に18秒届かず `duration_too_short` で停止した。プロンプトの目標文字数（1,200〜1,400文字）の中央値（1,300文字）では物理的に210秒に届かないという構造的不整合があった。
- **対応**:
  - **Daily Brief の文字数・音声下限の整合（`formats-v9`）**:
    - `config/episode_formats.json` および `episode_formats.py` を更新し、`config_version` を `formats-v9` へ更新。
    - 目標文字数を従来の 1,200〜1,400文字から **1,400〜1,650文字**（上限寄り1,650文字前後）へ引き上げ、通常時に約225〜250秒（約3分45秒〜4分10秒）の安定した4分枠を狙わせる。
    - 音声許容下限（`min_duration_seconds`）を 210.0秒（3.5分）から **180.0秒（3.0分）** へ緩和。ニュース1本でコンパクトにまとまった高品質な回（今朝の192秒など）を無理な水増しなしで安全に通過させる。
    - ハード文字数制限（900〜2,000文字）は維持。
  - **テスト追従**: `tests/test_episode_formats.py` の daily アサーション（180.0秒、1,400〜1,650文字、下限3分案内プロンプト）を更新し全199件パスを確認。

## 2026-09-06 変更: 日曜版の尺指定ルール改定（可変エラスティック枠 formats-v8）、台本・音声の二重重複監査導入、9/6エピソード取り下げ

- **背景**: 日曜版（AI実装ラボ）において、情報量が少ないニュース（Google Pics 1件のみ）に対して従来の固定長尺（8〜12分・3,000〜3,300文字・音声下限435秒）を課した結果、同じ内容を3〜4回ループする水増し台本が生成され、音声監査（Gemini QA）も音質の良さからグリーン（全項目満点）で通過させてしまった。
- **対応**:
  - **尺指定ルールの見直し（可変エラスティック枠 / `formats-v8`）**:
    - `config/episode_formats.json` および `episode_formats.py` を更新。
    - 日曜Lab形式を目標「5〜10分」（文字数目安: 1,200〜2,600文字、ハード範囲: 900〜2,800文字、音声下限: 210秒/3.5分、上限: 600秒/10分）へ改定。
    - プロンプト指示を改訂し、「情報が少ない時は無理に引き伸ばさずコンパクト（1,200〜1,400文字前後）にまとめ、深掘りできる論点が豊富な場合のみ後ろへ広げること」「内容の水増し・反復は厳禁」と明記。
  - **台本重複・水増し防止ゲート（Step 4）**:
    - `script_generator.py` に `validate_script_repetition` を新設。発話間の3-gram Jaccard類似度を検査し、同一論点・セリフの離れたターンでの過度なループを決定論的に弾く。
    - `main.py` の対話品質ゲートに組み込み、重複検知時はプロンプトで反復禁止を促して1回だけ再生成（`repetition_retry`）。
  - **音声監査（Gemini Audio QA）の厳格化（Step 5）**:
    - `gemini_audio_qa.py` の `QA_PROMPT` を改訂。「最重要監査項目：内容の堂々巡り・水増し・反復ループの検知」を新設。
    - 音質が良くても中身のない水増し・堂々巡りがあれば `repetition`（warning/critical）とし、`has_internal_repetition=true`、`requires_human_review=true`（黄色信号）を出し、改善提案を起票するよう修正。
  - **9/6失敗エピソードの安全な非公開化（履歴保持）**:
    - `podcast_generator.py` で `publish_status != "published"` のエピソードを RSS `<item>` からスキップするよう改修。
    - `episode_manifests/podcast_20260906_073952.json` の `publish_status` を `"withdrawn"` に更新し、理由とサマリーを記録。
    - 音声MP3とマニフェストは削除せずリポジトリ内に保持したまま、`podcast.xml` から取り下げを完了。
  - **テスト追従**: `tests/test_episode_formats.py`、`tests/test_script_generator.py`、`tests/test_phase0_safety.py` のアサーションを更新し全件パスを確認。

## 2026-09-06 変更: 台本生成モデルをGemini 3.7 Flashへ戻す

- **背景**: 8/17に503一時退避として `gemini-3.1-pro-preview` に切り替えていたが、日曜版（AI実装ラボ / 8〜12分）生成時に4000文字超の冗長な出力となり、規定文字数（1600〜3600文字）超過ではじかれる事象が発生した。
- **対応**:
  - 台本生成の既定モデルを `gemini-3.7-flash` に復帰（`gemini_models.py` の `DEFAULT_GEMINI_MODEL`、`.github/workflows/podcast.yml` の `GEMINI_MODEL_NAME`、`.env.example`、`.env`）。
  - 音声監査（シャドーQA）は引き続き `gemini-3.6-flash` を維持。
  - テスト（`test_phase0_safety.py`）のアサーションを同期更新し全188件パスを確認。

## 2026-08-31 変更: 日次監査の判定時刻を08:30へ移動し、判定を保留・再確認できるようにした

- **背景**: 運用ステータス盤で AI Podcast line が赤（運転見合わせ）になるが、Podcast自体は正常に生成・公開されている日が続いていた（7/27・8/7・8/16・8/17・8/23・8/31）。原因は2つ。
  - **(1) 判定時刻に生成が間に合わない日がある**: 直近34日の実生成時刻を調べたところ、07:00以降の生成が4日（12%）。GitHub Actions の cron 遅延（予定04:27に対し実測 +95〜+414分）が原因で、Primary（Cloudflare Worker 04:17）が落ちた日にBackupの着地が数時間ばらつく。
  - **(2) スリープ復帰直後にoriginを読めない**: 判定時刻の07:00がユーザーの外出時刻と重なり、Wi-Fi が切れていく帯だった。8/31は wake_catchup が復帰直後に発火し、`git fetch` が失敗（FETCH_HEAD 0バイト・監査全体が2秒で完了）。`fetch_latest_manifest()` が黙って前日のローカルmanifestへ縮退し、当日分を「生成結果未確認」と誤判定した。
- **対応**:
  - `--daily-check-time` を `07:00` → `08:30` へ変更（`docs/developer/antigravity-sidecar/sidecar.json` と、デプロイ先の `~/.gemini/config/sidecars/ai-radio-review/sidecar.json`）。職場到着後の安定した回線で判定する。取りこぼしは実測 18%（06:45案）→ 6%（08:30）。
  - `antigravity_review_notifier.fetch_latest_manifest()` に `require_origin_for` を追加。当日分を判定する呼び出しでは、originを読めずローカルにも当日分が無い場合に `NotifierError` を投げ、**前日のmanifestで当日を判定しない**。保留した日は判定も音付き通知も書かない。
  - `antigravity_sidecar_runner` に `same_day_audit_is_unsettled()` / `recheck_same_day_audit()` を追加。当日の判定が未確定（判定なし・生成結果未確認・監査未完了）なら、判定時刻〜21:00の間、**30分間隔で当日分を確認し直す**。確定済みの日はローカルstateを読むだけでネットワークには出ない。起動時の再監査もこの経路へ統一した。
  - 既存の重複抑止（`is_upgrade` と `native_alerts` の report_key 単位のdedup）により、再確認しても会話・通知は増えない。改善したときだけ1件作られる。
  - `tests/test_phase0_safety.py` に5件追加（保留の判定・保留日に判定を書かないこと・未確定判定の定義・再確認の時間帯・確定済み日を触らないこと）。
- **確認**: 8/31 16:16 に sidecar が新設定で再起動し、`Same-day recovery audit report created` → 当日の判定が「生成結果未確認」から `podcast_20260831_041830` の「正常」へ自動回収された。運用ステータス盤も平常運転へ戻ることを確認。
- **関連**: Gravi-sentinel 側で、監査が結果を読めなかった状態を赤（運転見合わせ）ではなく黄（監視不良）で表す新状態を追加した。`config/board.json` の `expected_by` / `schedule` も08:30系へ揃えている。

## 2026-08-30 変更: 日次監査における番組形式フォールバック（日曜Weekly Lab→Daily等）の明示的報告

- **背景**: 日曜日のWeekly Lab（8〜12分・10分目安の深掘り版）において、公式一次ソースの実践的テーマが不足した際に安全にDaily Brief（通常4〜6分版）へフォールバックする設計となっているが、日次監査プロンプトにフォールバック情報が含まれておらず、ユーザーへ「設定が無視されたのか正常な挙動なのか」が伝わらない問題があった。
- **対応**:
  - `antigravity_review_notifier.py` で `FORMAT_NAMES` および `FORMAT_FALLBACK_REASONS` 辞書を新設。
  - `build_daily_report_prompt` の `audit_data` に `scheduled_format`、`scheduled_format_label`、`episode_format_label`、`format_fallback_reason`、`format_fallback_reason_label` を追加。
  - プロンプトの報告ルールに、予定形式と異なる場合（フォールバック発生時）に「条件を満たすテーマ不足による正常な安全フォールバックであること」と理由を必ず明記する指示を追加。
  - `tests/test_phase0_safety.py` にテストケースを追加。

## 2026-08-29 変更: Cloudflare Worker（Primary定時トリガー）の本番デプロイとToken設定完了

- **背景**: 8/28にPR #21で実装されたCloudflare WorkerによるPrimary定時トリガー（04:17 JST）が、Cloudflare本番環境へのデプロイ未実施およびSecret未設定のため未発火となっていた。
- **対応**:
  - `ai-radio-feedback` WorkerにSecret `GITHUB_DISPATCH_TOKEN` を設定完了。
  - `wrangler deploy` を実行し、本番環境に Cron トリガー `17 19 * * *`（JST 04:17）をデプロイ完了。
  - 8/29分のエピソード（`podcast_20260829_064503.mp3`）を手動実行で正常生成・公開完了。

## 2026-08-28 変更: 音声監査の2段階リカバリ機構（短時間リトライ ＋ 評価エンリッチ/再監査昇格）

- **背景**: 早朝のGemini API一時過負荷（503）や瞬断により、Gemini 3.6 Flashによる音声監査が `status: "unavailable"`（監査未完了）にフォールバックする問題への根本対策を実施した。
- **第1段階（パイプライン内短時間リトライ）**: `gemini_audio_qa.py` 内で、API例外発生時に最大2回（待機10秒、30秒）の自動リトライと詳細な警告ログ出力を追加。一時的な瞬断から即時復旧する。
- **第2段階（評価エンリッチ＆監査結果の自動昇格）**:
  - `antigravity_review_notifier.py` で、マニフェストが `unavailable` の場合でも `quality_reports/evaluations/{episode_id}.json` から最新の完了評価を自動補完（`enrich_manifest_with_evaluation`）するように改修。
  - Sidecarおよび日次通知において、同日エピソードが「監査未完了」から「正常/注意」に昇格した際にレポートを自動更新・再通知する仕組みを導入。
  - `antigravity_sidecar_runner.py` の起動時再チェック（`recheck_same_day_audit_on_startup`）を「生成結果未確認」だけでなく「監査未完了」にも対応させ、06:01/06:16/06:31等のオフセット時刻での再チェック時に自動復旧できるようにした。

## 2026-08-28 変更: 配信トリガー二重化（Cloudflare Primary + GitHub Actions Backup）と日次冪等性ガード

- **背景**: GitHub Actions内蔵cronの未発火・遅延（8/26〜8/28連続）対策として、Cloudflare WorkersとGitHub Actionsのトリガーを二重化し、日次の冪等性チェック（二重生成防止）を導入した。
- **Primary Trigger (Cloudflare Worker)**: `feedback-worker`（`ai-radio-feedback`）に `triggers.crons: ["17 19 * * *"]`（04:17 JST）を追加。`scheduled` ハンドラで GitHub API（`POST /repos/hachimarua/ai-podcast/actions/workflows/podcast.yml/dispatches`）を叩く。WorkerにはSecret `GITHUB_DISPATCH_TOKEN`（PAT）が必要。
- **Backup Trigger (GitHub Actions)**: `.github/workflows/podcast.yml` の `schedule.cron` を `27 19 * * *`（04:27 JST = 19:27 UTC、Cloudflareの10分後）へ移行。
- **日次冪等性ガード（Idempotency Guard）**:
  - `idempotency.py` を新設。JST当日の `episode_manifests/*.json` を検索し、既に `broadcast_date == JST今日` かつ `publish_status == 'published'` のエピソードが存在する場合は、`podcast.yml` 冒頭で検知して `skip=true` を出力。
  - 後続のNotion Inbox処理・台本生成・TTS・コミット＆プッシュを安全にスキップして正常終了（exit 0）する。
  - 手動強制再生成が必要な場合は `workflow_dispatch` の `force: true` オプションでバイパス可能。

## 2026-08-27 変更: 品質改善Proposalへの具体的指摘文（evidence/suggested_changes）の保持

- `quality_reports/pending/*.json` において、Geminiモデルが生成した具体的な指摘内容（`evidence`）および改善案（`suggested_changes`）を、`safe_public_text` による安全ガード（パス・キー漏洩防止・文字数制限）を通した上で保持するよう改修した。
- これにより、Sidecar通知やProposal確認時にタイムスタンプだけでなく「具体的にどこでどういう発音/問題があったか」を人が確認・判断できるようにした。
- 公開集計ファイル（`evaluations/*.json`）および `episode_manifests/*.json` の閉じたスキーマ（固定enum・スコアのみ）は安全のため従来どおり維持する。

## 2026-08-27 変更: 音声監査をGemini 3.6 Flashへ切替（混雑・過負荷対策）

- Gemini 3.7 Flashの混雑・一時的過負荷エラーを回避するため、音声監査（シャドーQA）の既定モデルおよびGitHub Actionsの3つの実行経路を `gemini-3.6-flash` に変更した。
- `gemini_models.py` の `DEFAULT_AUDIO_QA_MODEL`、`.github/workflows/podcast.yml`、`.env.example`、テスト（`test_phase0_safety.py`）を同期して更新。
- 台本生成は引き続き `gemini-3.1-pro-preview` を維持する。

## 2026-08-27 変更: GitHub Actions cron実行時刻を4:17 JSTへ変更（遅延対策）

- GitHub Actions の `schedule`（cron）が毎時00分（JST 04:00 / UTC 19:00）に世界中で集中し、スケジューラーのキュー遅延・未発火が発生したため、端数分の `17 19 * * *`（JST 04:17 / UTC 19:17）へ変更した。
- 変更対象: `.github/workflows/podcast.yml`。
- 今後の観察: 毎朝4:17以降の発火安定性を確認する。依然としてGitHub側の遅延が生じる場合は、Cloudflare WorkersのCron TriggerからGitHub API（workflow_dispatch）を叩く外部トリガー方式への移行を検討する。

## 2026-08-26 変更: 音声監査をGemini 3.7 Flashへ切替

- 音声監査（シャドーQA）の既定値とGitHub Actionsの3つの実行経路を `gemini-3.7-flash` に統一した。
- 台本生成は従来どおり `gemini-3.1-pro-preview` のままとし、音声監査とのモデル選択を分離する。
- Gemini 3.6/3.7 Flashでは旧来の `temperature` を送らない。音声監査と履歴bootstrapの両方で、3.x Flashだけ生成設定を分岐する。
- 既存のManifestに記録された過去回のモデル名は履歴として保持し、次回実行から新モデルを記録する。
- `gemini_model_comparison.py` の2.5対3.6比較は本番変更なしの診断用として残す。

### 再開時の優先順位

1. `git status --short --branch`、`git log`、最新Manifestと品質Proposalを確認する。
2. 新しい `pending` Proposalがあれば、人手確認用の正規経路で判断する。公開済みであることだけを理由に完了扱いしない。
3. Siri/Watch導線を扱う場合は、受付Worker・D1・ショートカットの再実装ではなく、現行状態と実機試験結果の確認から始める。
4. 下記の過去スナップショットは、現行コード・Git・運用証拠と一致する範囲だけ利用する。

## 2026-08-12 変更: 日曜LabをWeekly Labへ再定義

過去の「同一Notionアンカー必須」「複数ソース必須」という設計記述を、今回の実運用判断で更新した。月〜土のDaily Briefは変更しない。日曜はNotion復習を休み、直近ニュースからバイブコーダーに実用性の高い1テーマを深掘りするWeekly Labとする。

- 信頼済みホワイトリスト上の公式ソース1件だけでLab選択を成立させる。関連する2件目以降は任意。
- Notion用語との一致、複数ソース、同一アンカーはLab成立の必須条件にしない。
- reporting-only、またはホワイトリスト外で自称officialの候補は採用しない。
- 公式かつ実用的なテーマが見つからない場合だけDaily Briefへフォールバックする。
- Labは選択用語を空配列（`selected_terms=[]`）で実行する。2026-08-12の非公開runで7分16秒の自然な音声が450秒下限だけで落ちたため、目標8〜12分は維持しつつ公開下限を7分15秒（435秒）へ狭く調整した。
- LabのGemini台本再生成は、文字量・会話・尺の全ゲートを通算して最大1回とする。
- 既存の非公開Phase 10 trialは固定アンカーを維持し、この変更の対象外とする。
- `weekly_lab_trial` は直近Dailyで使った記事も含めて最新の公式テーマを選ぶ非公開試聴専用入力で、RSS・Notion・公開Manifest・commit/pushを更新しない。

## 2026-07-18 変更: 音声監査モデルをFlash化（APIコスト対策・Claude Code実装）

Gemini API無料枠（$10/月）の圧迫対策として、B案「モデル最適化」を採用した。
消費の主因は (1) Pro previewでの台本生成＋リトライ、(2) 完成MP3を丸ごとPro previewに入力する毎日のシャドー音声監査、の2つ。TTSはEdge TTSで無料のため関係ない。

**決定事項（ユーザー承認済み）**

- 音声監査（シャドーQA）は `gemini-2.5-flash` に切り替える。`gemini-3.5-flash` 系は503が頻出するため採用しない。
- 台本生成は品質優先で `gemini-3.1-pro-preview` を維持する（変更なし）。
- Antigravityサブスク枠（agy）への移行は不採用。Mac常時起動が必要になり、IDE開発とクォータを食い合い、出力の制御性も落ちるため。

**変更ファイル**

- `gemini_models.py` — 監査専用の既定値 `DEFAULT_AUDIO_QA_MODEL = "gemini-2.5-flash"` を追加（台本生成用 `DEFAULT_GEMINI_MODEL` とは分離）
- `gemini_audio_qa.py` — `run_shadow_audio_qa` のフォールバック既定を Pro preview から `DEFAULT_AUDIO_QA_MODEL` へ変更（従来は環境変数未設定時にProへ落ちていた。毎朝の本番実行がまさにこの経路だった）
- `bootstrap_episode_history.py` — `--model` の既定フォールバックを同様に変更
- `.github/workflows/podcast.yml` — `GEMINI_AUDIO_QA_MODEL` を3箇所とも `gemini-2.5-flash` に統一（Run Podcast Pipeline stepには従来未設定だったため明示追加）

**運用・検証（次の1週間）**

- 監査スコアの妥当性を確認する: `episode_manifests/*.json` の `gemini_qa_summary.overall_score` と `quality_reports/evaluations/` を、7/18以前のPro監査時と比較し、スコア傾向や指摘の質が大きく変わらないかを見る。
- 問題があれば `GEMINI_AUDIO_QA_MODEL` 環境変数で即ロールバック可能（コード変更不要。workflowの値を戻すだけ）。
- 保留中の追加削減策（未実施・要ユーザー相談): 監査の週1サンプリング化、台本リトライ上限の引き締め、従量課金の有効化。
- 注意: workflow_dispatchでのテスト実行は本番同様にAPIを消費する。開発中のテストは `ALLOW_MOCK_DATA` を活用する。

## 新しいチャットで最初に読む順番

1. この申し送り
2. [Phase 7 編集品質ロードマップ](./developer/PHASE7_EDITORIAL_ROADMAP.md)
3. [放送監査・改善・フィードバック導線](./visuals/operations-and-feedback.md)
4. 必要な場合だけ[既存配信基盤の実装ロードマップ](./developer/IMPLEMENTATION_ROADMAP.md)

古いカスタム指示ではなく、最新の `AGENTS.md` と共有記憶層を前提にする。共有記憶層の私的情報は公開リポジトリへ直接コピーしない。

## 今回の改善目的

- 5分に収めるため、AIニュースの説明が一言だけになる問題を減らす。
- 「プロンプトを書きましょう」など、既に実践済みの初心者向けTipsを減らす。
- 「知らなかった」「実際に試した」と感じられる実践者向け内容へ引き上げる。
- この仕組みを、将来の臨床知識・抄読会ポッドキャストにも展開できるプロトタイプにする。

## 2026-07時点の設計スナップショット

- 配信は1日1本を維持する。
- 通常は `Daily Brief` 4〜6分とする。
- 週1回、通常回と置き換えて `AI実装ラボ` を試す。目標は8〜12分、聞きやすさを優先して話速は `+10%`、品質ゲートの最低尺は7分30秒とする。
- Dailyは主ニュース1件を深掘りし、Tipsは価値がある場合だけ採用する。
- Labは1テーマを複数ソースで確認し、具体的手順、期待結果、適用しない条件まで扱う。
- 番組用編集プロフィールは、共有記憶層から公開可能な項目だけをホワイトリスト方式で抽出する。
- 編集QAの初期導入はシャドー評価とし、それだけで公開を止めない。

## 監査・役割分担

- GitHub Actions: 毎朝の生成・公開と決定論的チェック。
- 軽量モデル: 新規性、密度、実践性、根拠、非重複性のシャドー監査。
- Sidecar: 1日1回、未処理の改善Proposalだけを確認する。
- Gemini / Antigravity: 日常的な小修正、検証、commit・pushの主担当。
- Codex: 毎日の監査には常駐しない。公開・個人情報境界、Workflow、権限、Secrets、依存関係などの高リスク変更と節目レビューを担当する。
- ユーザー: 新規性と実践価値の最終評価。

Codexの節目レビュー候補は、番組用プロフィール初回承認、AI実装ラボ公開前、2週間パイロット後。

## Apple Watchフィードバック導線

文字盤には新しいComplicationやボタンを追加しない。既に利用している長押しSiriから音声ショートカットを起動する。

暫定案:

- 「AIラジオ 初耳」
- 「AIラジオ 知ってた」
- 「AIラジオ 試した」

記録する最小項目は `episode_id`、`reaction`、時刻。メール、自由記述、毎日の回答要求は設けない。無入力は低評価と推定せず、評価データ不足として扱う。

Apple公式ではショートカット名をSiriへ言って起動する。一言一句の一致は明記されていないが同義語も保証されないため、固定名3本で実機試験し、失敗が確認された語だけ別名入口を追加する。

### 2026-07-15時点の重要な実装状態

- 3本の名称と導線設計はユーザー承認済み。**反応受付API、保存先、3本のショートカットは2026-07-15に本番反映・作成済み**。
- ユーザーがApple WatchのSiriへ「AIラジオ 初耳」と話したところ、「すみません、私には理解できません」と返った。
- 当初はMacのiCloud同期済みショートカットが0件だったが、現在は `AIラジオ 初耳 / 知ってた / 試した` の3名称を `shortcuts list`で確認済み。
- 2026-07-15の番組への反応は `初耳` だったが、受付先がないためデータとしては未保存。この会話上の報告だけを根拠とし、後から自動データへ捏造して追加しない。
- `https://ai-radio-feedback.<your-subdomain>.workers.dev` と専用D1 `ai-radio-feedback`を作成し、migration、Bearer認証、ローカル統合試験、本番非破壊疎通まで完了した。本番D1は0件で、会話上の`初耳`や試験反応を後付けしていない。
- macOSの補助アクセスをユーザー許可後、Shortcutsアプリで3本を作成した。各ショートカットは専用URL、POST、Bearer認証、短い確認文の読み上げで構成する。
- Mac実行で`new / known / tried`の3種と`tried`→直近`new`の紐付けを本番D1で確認した。試験4件は削除し、本番D1を0件へ戻した。
- 2026-07-15の会話上の`初耳`は後付け登録していない。残る作業はApple Watchへの同期確認とSiri実機試験。
- 次セッションでは、もう一度「実装してよいか」を聞き直さず、最新状態を監査してから実装計画の最小確認へ進む。

## 2026-07時点で残っていた論点

### 1. 番組構成

- Labは週1回、通常回と置き換えて2週間試す方向でユーザー合意済み。
- Dailyは主ニュース1件、関連する場合だけ2件目、復習項目最大1件、Tips任意として実装済み。
- Labは同一テーマ、異なるURL・配信元2件以上、信頼済み公式ソース1件以上、復習項目最大1件として実装済み。
- ユーザー試聴の結果、初期曜日は日曜日、話速は `+10%` に決定した。2026-07-19から2週間試す。

### 2. フィードバック入力

- 3つの音声ショートカットへ分ける推奨案でユーザー合意済み。
- ショートカット本体と受付基盤は実装済み。MacのiCloud同期対象一覧と本番D1への疎通まで確認した。
- `初耳` を当日最新回へ自動対応させる。
- 数日後の `試した` を、直近で `初耳` と記録した項目へ対応させてよいか。
- 受付基盤の推奨初期案は、既存Cloudflare契約を使いつつ、凪とはWorker・D1データを分離したAIラジオ専用の最小構成。新しい外部サービスは増やさない。
- 反応入力そのものが新しい負担にならないか。実入力なしの短期試験が必要か。

### 3. 評価指標

- 「知らなかった 週3回」「試した 週1回」を、2週間パイロットの観察指標として使うか。
- 入力件数が少ない場合に、番組品質と入力導線の問題をどう切り分けるか。
- `known`（音声名は `知ってた`）をTipsの重複・初歩化判定へどう反映するか。

### 4. 共有記憶層強化（このプロジェクトから分離済み）

- 図解台帳、アーキテクチャ、ロードマップの横断管理は別プロジェクト・別チャットで扱う。
- AIニュース側には各プロジェクトの横断台帳を実装しない。
- このリポジトリでは `docs/README.md` と `docs/visuals/` を正本として維持する。

### 5. 外部事例の確認

- 2026-07-14に公式・一次資料中心の限定調査を実施した。
- Daily 4〜6分、週1 Lab 8〜12分、Siri 3反応は現案維持でよい。
- 編集QAは、固有名詞・日付・数値・機能可否・引用・URLの公開前ゲートと、新規性・密度・自然さ等のシャドー評価へ二層化する。
- 2週間パイロットでは、取得可能な場合だけ30秒到達・最終区間到達を補助指標にする。Apple Podcasts Analyticsはリスナー数条件があるため主指標にしない。

## 実装ゲート

2026-07-14にユーザーから実装GOを受領し、同日にプロフィール内容と公開ツール一覧の承認も受領した。`config/editorial_profile.json` は `approval_status: approved` とし、Phase 8の実装ゲートを解除した。

## Phase 10非公開試験結果（2026-07-14）

- GitHub Actionsの手動入力 `phase10_trial` を追加した。試験時はLabへ固定し、Notion受信箱処理、RSS、`episodes/`、公開Manifest、Notion復習履歴、commit・pushをすべてスキップする。
- 合格1本目: run `29313679559`。8分15秒、台本3,283字、決定論的音声品質合格、Gemini音声QA 5/5、指摘なし。
- 診断用2本目: run `29315130502`。8分33秒、台本3,211字、決定論的音声品質合格。Geminiが `JSON` の読み上げ位置と一致する発音指摘を3件出したため公開候補から除外した。
- 発音修正版: run `29315560527`。8分15秒、台本2,987字、決定論的音声品質合格、Gemini音声QA 5/5、指摘なし。
- Edge TTSのLab話速は有効な標準値 `+0%` とした。Lab台本が文字数範囲外なら、同じ出典のまま目標2,000〜2,800字へ1回だけ再生成し、それでも外れれば停止する。機械的な切り詰めはしない。
- `JSON` はTTS直前だけ「ジェイソン」へ正規化する。保存台本と出典内容は変更しない。
- 3本の音声は `.gitignore` 対象の `phase10_trials/` にローカル保存した。GitHub上の一時Artifactは保存確認後に削除した。
- 2026-07-14のユーザー試聴で、論文の説明、新規性、実践パターンは良好と評価された。
- 話速は `+0%` より `+10%` が聞きやすいとの評価を受け、Labも `+10%` へ戻した。目標尺は8〜12分のまま、7分30秒以上を技術的な合格範囲とする。
- 「深掘り」が「深く釣り」のように聞こえる誤読を恒常的な要注意事項とした。台本では「詳しく見ていく」「掘り下げる」を使い、TTS辞書もフォールバック変換する。
- 「半分は正しい」「その認識で合っている」「そのとおり」など、相手を採点する定型的な返答をプロンプトの推奨例から除去した。具体語の言い換え、疑問、対比で返すよう指示し、定型冒頭が反復した場合は同じ出典で1回だけ再生成する。
- `weekly_lab.enabled` は `true`。初回は2026-07-19（日）4:00 JSTで、その後は日曜の通常回をLabへ置き換える。
- 上記の話速・最低尺・自然会話ゲートを含む形式設定は `formats-v2` として記録した。2026-07-15のDaily短尺障害対応で、Dailyの目標文字数と再試行条件を更新した `formats-v3` へ移行した。
- 反映後の非公開確認run `29331284236` は7分49秒、台本3,197字、音声品質合格、Gemini音声QA全項目5/5、指摘なし。32発話中の定型的な返答冒頭は0件で、TTS入力には「深掘り」表記が残らないことを確認した。
- 2026-07-15の定期run `29364888540` はDaily音声が215秒で最低240秒に届かず安全停止した。短尺時は同じ出典で長めの台本を1回だけ再生成し、Geminiの429/500/502/503/504は最大3回だけ再試行する。Daily目標文字数は1,200〜1,400字、許容範囲は900〜2,000字とした。修正版run `29371087255` は247.6秒、音声品質合格、Gemini音声QA全項目5/5で公開まで完了した。

## 2026-08-12時点で記録されていたGit状態

- 設計資料の基準コミット: `690d073 docs: add editorial roadmap and visual index`
- Phase 7、Phase 8、Phase 10非公開試験機能と試験中に判明した修正は、`main` へcommit・push済み。
- Phase 8では `episode_formats.py` と `config/episode_formats.json` を追加し、1回の実行で形式を固定して台本、文字量、音声品質、Manifest、RSSへ一貫して渡す。
- 同日再実行では当日回を重複比較から除外し、過去3回は維持する。Notionの復習回数は再加算しない。
- 公開Manifest/RSS/Actionsログ/品質レポートへNotion原文・生ID・編集プロフィール本文・モデル生成の自由記述QAを出さない。既存の公開品質レポートも閉じた分類・点数・時刻だけへ移行済み。
- 全100件の単体・統合テストが成功している。
- `weekly_lab.enabled` は `true`、曜日は `sunday`。土曜・月曜はDaily、日曜だけLabとなることを固定日時で確認済み。
- GitHub Actionsによる日次放送コミットで `origin/main` が進む可能性があるため、実装開始前にfetch・rebaseと未コミット変更の確認を行う。

## 新しいチャットへ貼る開始文

```text
AI学習ラジオの運用・改善について、現行状態から再開したいです。

まず、この順番で資料を読んでください。
1. docs/HANDOFF_NEXT_CHAT.md
2. docs/developer/PHASE7_EDITORIAL_ROADMAP.md
3. docs/visuals/operations-and-feedback.md

古い記述だけから次の作業を決めず、最初に現行mainのGit履歴、作業ツリー、最新Manifest、品質Proposalを確認してください。最新のAGENTS.mdと共有記憶層は入口として使い、repoの証拠を現在状態の基準にしてください。

Phase 7〜10、Siriフィードバック受付Worker・D1、3本のショートカットは実装済みです。これらを「次に実装する機能」として扱わないでください。

2026-08-20の最新回は公開済みです。音声QAの発音警告は、人が確認して問題なしと判断し、`disagreed`で記録済みです。新しいpendingがないかは、再開時に改めて確認してください。

Apple Watch/Siri導線へ進む場合は、2026-07-15以降の実機試験結果がないかを先に確認し、未確認の場合だけ同期・認識試験を再開してください。会話上だけの反応を後付け登録しないでください。
```
