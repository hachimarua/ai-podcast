import os
import re
import json
import base64
import asyncio
import edge_tts
import random
import subprocess
import shutil
import urllib.request
import urllib.error
import time
import tempfile
from mutagen.mp3 import MP3

# -----------------------------------------------------------------------------
# Microsoft Edge TTS 403 対策（上流 edge-tts PR #491 相当の暫定フォールバック）
# 2026年10月より speech.platform.bing.com への旧 WebSocket が 403 で遮断されるため、
# Edge の正規エンドポイント (api.msedgeservices.com) へ切り替える。
# 上流ライブラリが更新された際は本パッチを安全に撤去可能。
# -----------------------------------------------------------------------------
def _apply_edge_tts_endpoint_patch():
    try:
        import edge_tts.communicate
        import edge_tts.constants

        legacy_host = "speech.platform.bing.com"
        current_url = getattr(edge_tts.communicate, "WSS_URL", "")
        if legacy_host in current_url:
            trusted_token = getattr(edge_tts.constants, "TRUSTED_CLIENT_TOKEN", "6A5AA1D4EAFF4E9FB37E23D68491D6F4")
            patched_url = (
                "wss://api.msedgeservices.com/tts/cognitiveservices/websocket/v1"
                f"?Ocp-Apim-Subscription-Key={trusted_token}"
            )
            edge_tts.communicate.WSS_URL = patched_url
            edge_tts.constants.WSS_URL = patched_url
    except Exception as e:
        print(f"[Warning] Failed to apply edge-tts endpoint patch: {e}")

_apply_edge_tts_endpoint_patch()

# キャラクターと対応するEdgeニューラル音声の割り当て
VOICE_MAP = {
    "シュン": "ja-JP-KeitaNeural",   # 男性ボイス
    "メイ": "ja-JP-NanamiNeural"     # 女性ボイス
}

# Gemini 3.8 Flash TTS（Interactions API 2人対話ネイティブ合成）設定
GEMINI_INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GEMINI_TTS_MODEL = "gemini-3.8-flash-tts"
# 1リクエストごとに声の基準が選び直されるため、通常1話（2,000〜4,500字）は分割せず1リクエストで一括合成する
GEMINI_TTS_CHUNK_MAX_CHARS = 6000
GEMINI_VOICE_MAP = {
    "シュン": "Alnilam",
    "メイ": "Aoede",
}
# 長いペルソナ文や一貫性指示はかえって声質ブレを増やすため、短い口調指定に留める
GEMINI_SPEAKER_STYLES = {
    "シュン": "Warm, enthusiastic Japanese tech practitioner presenting practical ideas.",
    "メイ": "Clear, pragmatic Japanese tech practitioner raising sharp, friendly questions.",
}
# 静的サ行抑制EQ＋ラウドネス正規化（Gemini 3.8 Flash TTS の6〜10kHz刺さり対策）
GEMINI_VOICE_EQ_FILTER = (
    "highpass=f=80,lowshelf=f=200:g=-3,highshelf=f=5500:g=-7:t=q:w=0.7,"
    "lowpass=f=8000:p=2,lowpass=f=8000:p=2,loudnorm=I=-16:LRA=11:TP=-2"
)
# BGM合成後の瞬間ピーク超過（peak_too_high: > -0.1dB）を防ぐルックアヘッドリミッター
# limit=0.84 (約-1.5dB), level=0 (自動ゲインアップ無効) でMP3エンコード時のオーバーシュート余白を確保
BGM_MIX_LIMITER_FILTER = "alimiter=limit=0.84:attack=5:release=50:level=0"

TTS_RETRY_DELAYS_SECONDS = (3, 7, 15)


def _is_transient_tts_error(exc):
    if isinstance(exc, TimeoutError):
        return True
    message = str(exc).lower()
    if re.search(r"\b(429|500|502|503|504)\b", message):
        return True
    return any(
        marker in message
        for marker in (
            "connection reset",
            "cannot connect to host",
            "server disconnected",
            "timed out",
            "timeout",
            "temporarily unavailable",
            "too many requests",
            "invalid response status",
        )
    )

# デフォルトのBGMリスト (朝の5分ラジオに最適な高品質アコースティック・カフェ風・クラシック音源)
DEFAULT_BGM_LIST = [
    {
        "name": "clear_air.mp3",
        "url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Clear%20Air.mp3"
    },
    {
        "name": "porch_swing_days.mp3",
        "url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Porch%20Swing%20Days%20-%20slower.mp3"
    },
    {
        "name": "friday_morning.mp3",
        "url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Friday%20Morning.mp3"
    },
    {
        "name": "morning.mp3",
        "url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Morning.mp3"
    },
    {
        "name": "carefree.mp3",
        "url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Carefree.mp3"
    },
    {
        "name": "montauk_point.mp3",
        "url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Montauk%20Point.mp3"
    },
    {
        "name": "bossa_antigua.mp3",
        "url": "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Bossa%20Antigua.mp3"
    }
]

def download_default_bgms(bgm_dir):
    """デフォルトの高品質BGMをダウンロードしてbgm_dirに保存する"""
    os.makedirs(bgm_dir, exist_ok=True)
    
    # 以前の古いチープなループ音源(loop1~4)があればクリーンアップ削除
    old_loops = ["loop1.mp3", "loop2.mp3", "loop3.mp3", "loop4.mp3"]
    for old_file in old_loops:
        old_path = os.path.join(bgm_dir, old_file)
        if os.path.exists(old_path):
            try:
                os.remove(old_path)
                print(f"古いBGM素材を削除しました: {old_file}")
            except Exception as e:
                print(f"古いBGM素材の削除に失敗しました: {e}")

    # 既に新BGMファイルがあるかチェック
    existing_files = [f for f in os.listdir(bgm_dir) if f.endswith(".mp3")]
    if len(existing_files) >= len(DEFAULT_BGM_LIST):
        print(f"BGMフォルダ内に既に {len(existing_files)} 個の高品質ファイルが存在するため、ダウンロードをスキップします。")
        return
        
    print("朝のラジオにふさわしい高品質なアコースティックBGMをダウンロードしています...")
    for bgm_info in DEFAULT_BGM_LIST:
        dest_path = os.path.join(bgm_dir, bgm_info["name"])
        if os.path.exists(dest_path):
            continue
        url = bgm_info["url"]
        print(f" -> {bgm_info['name']} をダウンロード中...")
        
        # 最大3回のリトライ処理
        download_success = False
        for attempt in range(1, 4):
            try:
                req = urllib.request.Request(
                    url, 
                    headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}
                )
                with urllib.request.urlopen(req, timeout=15) as response, open(dest_path, 'wb') as out_file:
                    shutil.copyfileobj(response, out_file)
                print(f"    成功: {bgm_info['name']}")
                download_success = True
                break
            except Exception as e:
                print(f"    [Attempt {attempt}/3 Warning] {bgm_info['name']} のダウンロードに失敗: {e}")
                time.sleep(2)
        
        if not download_success:
            print(f"    [Error] {bgm_info['name']} の取得をスキップして続行します。")
            
        time.sleep(1)

def mix_bgm(speech_mp3_path, output_mp3_path):
    """
    合成された音声ファイルに、ランダムに選択したBGMを重ね合わせる。
    BGMの有効無効、音量は環境変数から取得。
    """
    enable_bgm = os.getenv("ENABLE_BGM", "true").lower() == "true"
    if not enable_bgm:
        print("BGM機能は無効に設定されています。ミキシングをスキップします。")
        shutil.copy2(speech_mp3_path, output_mp3_path)
        return True

    # bgmフォルダのパスを設定（スクリプトと同じディレクトリ）
    script_dir = os.path.dirname(os.path.abspath(__file__))
    bgm_dir = os.path.join(script_dir, "bgm")
    
    # BGMのダウンロード
    download_default_bgms(bgm_dir)
    
    # BGMファイルのリストを取得
    if not os.path.exists(bgm_dir):
        print("[Warning] bgmフォルダが存在しません。ミキシングをスキップします。")
        shutil.copy2(speech_mp3_path, output_mp3_path)
        return False
        
    bgm_files = [os.path.join(bgm_dir, f) for f in os.listdir(bgm_dir) if f.endswith((".mp3", ".ogg", ".wav"))]
    if not bgm_files:
        print("[Warning] bgmフォルダに音楽ファイルが見つかりません。ミキシングをスキップします。")
        shutil.copy2(speech_mp3_path, output_mp3_path)
        return False
        
    # ランダムにBGMを選択
    chosen_bgm = random.choice(bgm_files)
    print(f"使用するBGM: {os.path.basename(chosen_bgm)}")
    
    try:
        # 1. 音声（台本）の長さを取得（MP3・WAV双方に対応）
        duration = _get_audio_duration(speech_mp3_path)
        print(f"合成音声の長さ: {duration:.2f} 秒")
        
        # 2. フェードイン・フェードアウトの計算
        fade_in_duration = 2.0
        fade_out_duration = 3.0
        fade_out_start = max(0.0, duration - fade_out_duration)
        
        # 本格アコースティックBGMに適したバランス音量 (デフォルト 0.30)
        bgm_volume = float(os.getenv("BGM_VOLUME", "0.30"))
        
        # 3. ffmpegによるミキシング
        # loudnormで楽曲ごとの音圧差を均一化
        # volumeで指定音量にスケール
        # afadeでbgmを自然にフェードイン＆フェードアウト
        # amixのduration=firstで最初のインプット（speech）の長さに合わせる
        # 最後にalimiterで合成ピークを約-1.5dBに抑え、MP3変換後のpeak_too_highを防ぐ
        cmd = [
            "ffmpeg", "-y",
            "-i", speech_mp3_path,
            "-stream_loop", "-1",
            "-i", chosen_bgm,
            "-filter_complex", 
            f"[1:a]loudnorm=I=-20:LRA=11:TP=-1.5,volume={bgm_volume},"
            f"afade=t=in:st=0:d={fade_in_duration:.2f},"
            f"afade=t=out:st={fade_out_start:.2f}:d={fade_out_duration:.2f}[bgm_faded];"
            f"[0:a][bgm_faded]amix=inputs=2:duration=first:dropout_transition=3:normalize=0,"
            f"{BGM_MIX_LIMITER_FILTER}[a]",
            "-map", "[a]",
            "-c:a", "libmp3lame",
            "-q:a", "4",
            output_mp3_path
        ]
        
        print("FFmpegによるミキシング処理を実行中...")
        # stdout/stderrはデバッグ用にキャプチャするが、詳細なログ出力のためにバックグラウンドでは走らせない
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        
        if result.returncode == 0:
            print(f"BGMミキシングが正常に完了しました: {output_mp3_path}")
            return True
        else:
            print(f"[Error] FFmpeg mixing failed (exit code {result.returncode}):")
            print(result.stderr)
            print("フォールバックとしてBGM無しの音声を出力します。")
            shutil.copy2(speech_mp3_path, output_mp3_path)
            return False
            
    except Exception as e:
        print(f"[Error] Failed to mix BGM: {e}")
        print("フォールバックとしてBGM無しの音声を出力します。")
        shutil.copy2(speech_mp3_path, output_mp3_path)
        return False

def apply_pronunciation_dict(text):
    """テキスト内の特定の英単語を、Edge TTSが正しく読めるようにカタカナ等に置換する"""
    if not text:
        return ""
        
    # 置換用辞書 (大文字小文字を区別せずマッチさせるため、正規表現を作成)
    # 置換は上から順に適用されるため、長い語を短い語より必ず先に置く。
    # （"Google AI Blog" が "Google" に先を越されると「グーグル AI Blog」になる）
    replacements = {
        # --- 誤読しやすい日本語表現 ---
        r'深[掘堀]りしていきたい': '詳しく見ていきたい',
        r'深[掘堀]りしていきます': '詳しく見ていきます',
        r'深[掘堀]りします': '詳しく見ます',
        r'深[掘堀]りする': '詳しく見る',
        r'深[掘堀]り': '掘り下げ',
        r'(?i)(?<![A-Za-z])stateless(?![A-Za-z])': 'ステートレス',
        r'(?i)(?<![A-Za-z])idempotency(?![A-Za-z])': 'べき等性',
        r'冪等性': 'べき等性',

        # --- 番組名 ---
        # 英字のままだと Edge TTS が「えーあい ぽどきゃすと」と読む（2026-10-14 本人指摘）。
        r'(?i)(?<![A-Za-z])ai[\s　]*podcasts?(?![A-Za-z])': 'エーアイ ポッドキャスト',

        # --- 複合固有名詞（単体語より先に置くこと） ---
        # 配信元の名前は台本で必ず声に出るため、6フィードすべてを収録する。
        r'(?i)(?<![A-Za-z])Google[\s　]*AI[\s　]*Blog(?![A-Za-z])': 'グーグルエーアイブログ',
        r'(?i)(?<![A-Za-z])Google[\s　]*Cloud(?![A-Za-z])': 'グーグルクラウド',
        r'(?i)(?<![A-Za-z])Google[\s　]*Pics(?![A-Za-z])': 'グーグルピックス',
        r'(?i)(?<![A-Za-z])Google[\s　]*Workspace(?![A-Za-z])': 'グーグルワークスペース',
        r'(?i)(?<![A-Za-z])Hugging[\s　]*Face[\s　]*Blog(?![A-Za-z])': 'ハギングフェイスブログ',
        r'(?i)(?<![A-Za-z])ITmedia[\s　]*AI\+': 'アイティメディアエーアイプラス',
        r'(?i)(?<![A-Za-z])AI[\s　]*Watch(?![A-Za-z])': 'エーアイウォッチ',
        # arXiv の分野コード。単体の "arXiv" より先に潰さないと "cs.AI" が残る。
        r'(?i)(?<![A-Za-z])arXiv[\s　]*cs\.AI(?![A-Za-z])': 'アーカイブシーエスエーアイ',
        r'(?i)(?<![A-Za-z])TechCrunch[\s　]*AI(?![A-Za-z])': 'テッククランチエーアイ',
        r'(?i)(?<![A-Za-z])Cloudflare[\s　]*Workers(?![A-Za-z])': 'クラウドフレアワーカーズ',
        r'(?i)(?<![A-Za-z])Cloudflare[\s　]*D1(?![A-Za-z0-9])': 'クラウドフレアディーワン',
        r'(?i)(?<![A-Za-z])Vertex[\s　]*AI(?![A-Za-z])': 'バーテックスエーアイ',
        r'(?i)(?<![A-Za-z])GitHub[\s　]*Actions(?![A-Za-z])': 'ギットハブアクションズ',
        r'(?i)(?<![A-Za-z])Hugging[\s　]*Face(?![A-Za-z])': 'ハギングフェイス',
        # AWS関連の複合語。単体の "Amazon" より先に置かないと「アマゾン S3」のように壊れる。
        r'(?i)(?<![A-Za-z])Amazon[\s　]*Web[\s　]*Services(?![A-Za-z])': 'アマゾンウェブサービシズ',
        r'(?i)(?<![A-Za-z])Amazon[\s　]*Bedrock(?![A-Za-z])': 'アマゾンベッドロック',
        r'(?i)(?<![A-Za-z])Amazon[\s　]*S3(?![A-Za-z0-9])': 'アマゾンエススリー',

        # --- 企業・サービス（単体） ---
        r'(?i)Claude': 'クロード',
        r'(?i)Notion': 'ノーション',
        r'(?i)Gemini': 'ジェミニ',
        r'(?i)ChatGPT': 'チャットジーピーティー',
        r'(?i)OpenAI': 'オープンエーアイ',
        r'(?i)Anthropic': 'アンスロピック',
        r'(?i)(?<![A-Za-z])Google(?![A-Za-z])': 'グーグル',
        r'(?i)(?<![A-Za-z])Microsoft(?![A-Za-z])': 'マイクロソフト',
        r'(?i)(?<![A-Za-z])NVIDIA(?![A-Za-z])': 'エヌビディア',
        r'(?i)(?<![A-Za-z])Amazon(?![A-Za-z])': 'アマゾン',
        r'(?i)(?<![A-Za-z])Bedrock(?![A-Za-z])': 'ベッドロック',
        r'(?i)(?<![A-Za-z])Apple(?![A-Za-z])': 'アップル',
        r'(?i)(?<![A-Za-z])Meta(?![A-Za-z])': 'メタ',
        r'(?i)(?<![A-Za-z])xAI(?![A-Za-z])': 'エックスエーアイ',
        r'(?i)(?<![A-Za-z])Grok(?![A-Za-z])': 'グロック',
        r'(?i)(?<![A-Za-z])Mistral(?![A-Za-z])': 'ミストラル',
        r'(?i)(?<![A-Za-z])DeepSeek(?![A-Za-z])': 'ディープシーク',
        r'(?i)(?<![A-Za-z])DeepMind(?![A-Za-z])': 'ディープマインド',
        r'(?i)(?<![A-Za-z])Perplexity(?![A-Za-z])': 'パープレキシティ',
        r'(?i)(?<![A-Za-z])Astra(?![A-Za-z])': 'アストラ',
        r'(?i)(?<![A-Za-z])Crusoe(?![A-Za-z])': 'クルーソー',
        r'(?i)(?<![A-Za-z])TechCrunch(?![A-Za-z])': 'テッククランチ',
        r'(?i)(?<![A-Za-z])ITmedia(?![A-Za-z])': 'アイティメディア',
        r'(?i)(?<![A-Za-z])arXiv(?![A-Za-z])': 'アーカイブ',
        r'(?i)(?<![A-Za-z])GitHub(?![A-Za-z])': 'ギットハブ',
        r'(?i)(?<![A-Za-z])Cloudflare(?![A-Za-z])': 'クラウドフレア',
        r'(?i)(?<![A-Za-z])Obsidian(?![A-Za-z])': 'オブシディアン',
        r'(?i)(?<![A-Za-z])NotebookLM(?![A-Za-z])': 'ノートブックエルエム',
        r'(?i)(?<![A-Za-z])Copilot(?![A-Za-z])': 'コパイロット',
        r'(?i)(?<![A-Za-z])Codex(?![A-Za-z])': 'コーデックス',
        r'(?i)(?<![A-Za-z])Cursor(?![A-Za-z])': 'カーソル',
        r'(?i)(?<![A-Za-z])Llama(?![A-Za-z])': 'ラマ',
        r'(?i)(?<![A-Za-z])Whisper(?![A-Za-z])': 'ウィスパー',
        r'(?i)(?<![A-Za-z])Sora(?![A-Za-z])': 'ソラ',
        r'(?i)(?<![A-Za-z])Docker(?![A-Za-z])': 'ドッカー',
        r'(?i)(?<![A-Za-z])Python(?![A-Za-z])': 'パイソン',
        r'(?i)(?<![A-Za-z])TypeScript(?![A-Za-z])': 'タイプスクリプト',
        r'(?i)(?<![A-Za-z])JavaScript(?![A-Za-z])': 'ジャバスクリプト',
        # モデルの等級名。この番組では常に製品名の一部として現れる。
        r'(?i)(?<![A-Za-z])Flash(?![A-Za-z])': 'フラッシュ',

        # --- 略語（長いものから） ---
        r'(?i)LLMs': 'エルエルエムズ',
        r'(?i)LLM': 'エルエルエム',
        r'(?i)MCP': 'エムシーピー',
        r'(?i)(?<![A-Za-z])JSON(?![A-Za-z])': 'ジェイソン',
        r'(?i)APIs': 'エーピーアイズ',
        r'(?i)API': 'エーピーアイ',
        r'(?i)RAG': 'ラグ',
        r'(?i)(?<![A-Za-z])SQLite(?![A-Za-z])': 'エスキューライト',
        r'(?i)(?<![A-Za-z])SQL(?![A-Za-z])': 'エスキューエル',
        r'(?i)(?<![A-Za-z])SDK(?![A-Za-z])': 'エスディーケー',
        r'(?i)(?<![A-Za-z])CLI(?![A-Za-z])': 'シーエルアイ',
        r'(?i)(?<![A-Za-z])PWA(?![A-Za-z])': 'ピーダブリューエー',
        r'(?i)(?<![A-Za-z])GPU(?![A-Za-z])': 'ジーピーユー',
        r'(?i)(?<![A-Za-z])AWS(?![A-Za-z])': 'エーダブリューエス',
        r'(?i)(?<![A-Za-z])FAA(?![A-Za-z])': 'エフエーエー',
        # "ChatGPT" のエントリより後段（略語セクション）に置くことで、ChatGPT を壊さない。
        r'(?i)(?<![A-Za-z])GPT(?![A-Za-z])': 'ジーピーティー',
        # 文字・数字の両方を境界外に置き、S3X・XS3のような語中一致を防ぐ。
        r'(?i)(?<![A-Za-z0-9])S3(?![A-Za-z0-9])': 'エススリー',
        # 小文字の "it" を巻き込まないよう、大文字 IT のみを対象にする（大小文字区別なしにしない）。
        r'(?<![A-Za-z])IT(?![A-Za-z])': 'アイティー',

        # カタカナ化した製品名の直後の「-6」「-3.7」は「マイナス」と読まれうるので空白にする。
        # 他の置換がすべて終わった後で効くよう、固有名詞・略語より後ろに置く。
        r'(?<=[ァ-ヴー])-(?=[0-9])': ' ',

        # Edge TTSが「必須」や「案」の読みを崩すことがあるため、
        # TTS直前だけ読みを明示する。保存台本・表示文は変更しない。
        r'必須': 'ひっす',
        r'案': 'あん',
    }
    
    result = text
    for pattern, replacement in replacements.items():
        result = re.sub(pattern, replacement, result)
        
    return result

async def generate_line_audio(text, voice, output_path, speech_rate="+10%"):
    """1行のセリフの音声を生成"""
    sanitized_text = text.strip()
    if not sanitized_text:
        return False
        
    # 発音辞書の適用 (Claude などの誤読対策)
    sanitized_text = apply_pronunciation_dict(sanitized_text)
        
    # 文末に句読点を必ず付与することで、合成音声の末尾に自然な「間（余韻）」を作らせる
    if not sanitized_text.endswith(("。", "！", "？", "!", "?")):
        sanitized_text += "。"
        
    if speech_rate not in {"+10%", "+0%"}:
        raise ValueError("speech_rate must be +10% or +0%")
    for attempt in range(1, len(TTS_RETRY_DELAYS_SECONDS) + 2):
        try:
            communicate = edge_tts.Communicate(sanitized_text, voice, rate=speech_rate)
            await communicate.save(output_path)
            return True
        except Exception as exc:
            if attempt > len(TTS_RETRY_DELAYS_SECONDS) or not _is_transient_tts_error(exc):
                raise
            delay_seconds = TTS_RETRY_DELAYS_SECONDS[attempt - 1]
            print(
                f"[TTS Retry] 一時的な音声合成エラーのため、"
                f"{delay_seconds}秒後に再試行します ({attempt}/{len(TTS_RETRY_DELAYS_SECONDS)}): {exc}"
            )
            await asyncio.sleep(delay_seconds)
    return False

def parse_script_file(script_path):
    """台本ファイルをパースして (話者, セリフ) のリストを返す"""
    parsed_lines = []
    if not os.path.exists(script_path):
        print(f"[Error] Script file not found: {script_path}")
        return parsed_lines
        
    # 全角・半角のコロンに対応する正規表現
    pattern = re.compile(r"^(シュン|メイ)\s*[:：]\s*(.*)$")
    
    with open(script_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            match = pattern.match(line)
            if match:
                speaker = match.group(1)
                text = match.group(2).strip()
                if text:
                    parsed_lines.append((speaker, text))
                
    return parsed_lines


def concatenate_mp3_files(input_paths, output_path):
    """Concatenate MP3 segments through FFmpeg instead of raw byte appends."""
    if not input_paths:
        return False
    list_path = os.path.join(os.path.dirname(output_path), "concat-list.txt")
    with open(list_path, "w", encoding="utf-8") as handle:
        for path in input_paths:
            escaped = os.path.abspath(path).replace("'", "'\\''")
            handle.write(f"file '{escaped}'\n")
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", list_path,
            "-c", "copy", output_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        print(f"[Error] FFmpeg concat failed: {result.stderr[-1000:]}")
        return False
    return os.path.isfile(output_path) and os.path.getsize(output_path) > 0

def _get_audio_duration(audio_path):
    """MP3・WAV などの音声尺（秒）を取得する。"""
    try:
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                audio_path,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=30,
            check=True,
        )
        return float(probe.stdout.strip())
    except Exception:
        audio = MP3(audio_path)
        return float(audio.info.length)


def split_turns_into_chunks(parsed_lines, max_chars=GEMINI_TTS_CHUNK_MAX_CHARS):
    """通常1話は1リクエストで一括合成し、極端な長文のみ max_chars 単位でチャンク分割する。"""
    chunks = []
    current = []
    cur_len = 0
    for speaker, text in parsed_lines:
        if current and cur_len + len(text) > max_chars:
            chunks.append(current)
            current = []
            cur_len = 0
        current.append((speaker, text))
        cur_len += len(text)
    if current:
        chunks.append(current)
    return chunks


def _extract_gemini_tts_audio_b64(response_payload):
    if not isinstance(response_payload, dict):
        return None
    output_audio = response_payload.get("output_audio")
    if isinstance(output_audio, dict) and output_audio.get("data"):
        return output_audio.get("data")
    for step in response_payload.get("steps") or []:
        if not isinstance(step, dict):
            continue
        for item in step.get("content") or []:
            if isinstance(item, dict) and item.get("data"):
                return item.get("data")
    return None


def synthesize_gemini_tts_chunk(turns, output_wav_path, api_key, *, timeout=240):
    """Gemini 3.8 Flash TTS (Interactions API) で1チャンク分の2人対話音声を合成する。"""
    content_items = []
    unique_speakers = []
    for speaker, text in turns:
        if speaker not in unique_speakers:
            unique_speakers.append(speaker)
        spoken = apply_pronunciation_dict(text.strip())
        if not spoken:
            continue
        if not spoken.endswith(("。", "！", "？", "!", "?")):
            spoken += "。"
        content_items.append(
            {
                "type": "text",
                "text": spoken,
                "annotations": [
                    {
                        "type": "speech_metadata",
                        "speaker": speaker,
                        "style": GEMINI_SPEAKER_STYLES.get(speaker, GEMINI_SPEAKER_STYLES["シュン"]),
                    }
                ],
            }
        )

    if not content_items:
        return False

    if len(unique_speakers) > 1:
        speech_config = {
            "speakers": [
                {"speaker": spk, "voice": GEMINI_VOICE_MAP.get(spk, "Alnilam")}
                for spk in unique_speakers
            ]
        }
    else:
        spk = unique_speakers[0]
        speech_config = [{"voice": GEMINI_VOICE_MAP.get(spk, "Alnilam")}]

    payload = {
        "model": os.getenv("GEMINI_TTS_MODEL", GEMINI_TTS_MODEL).strip() or GEMINI_TTS_MODEL,
        "input": [{"type": "user_input", "content": content_items}],
        "response_format": {"type": "audio"},
        "generation_config": {"speech_config": speech_config},
    }
    data_bytes = json.dumps(payload).encode("utf-8")

    for attempt in range(1, len(TTS_RETRY_DELAYS_SECONDS) + 2):
        req = urllib.request.Request(
            GEMINI_INTERACTIONS_URL,
            data=data_bytes,
            headers={
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            audio_b64 = _extract_gemini_tts_audio_b64(res)
            if not audio_b64:
                raise RuntimeError("Gemini TTS returned empty audio payload")
            with open(output_wav_path, "wb") as handle:
                handle.write(base64.b64decode(audio_b64))
            return os.path.isfile(output_wav_path) and os.path.getsize(output_wav_path) > 0
        except urllib.error.HTTPError as exc:
            transient = exc.code in (429, 500, 502, 503, 504)
            if attempt > len(TTS_RETRY_DELAYS_SECONDS) or not transient:
                raise
            delay = TTS_RETRY_DELAYS_SECONDS[attempt - 1]
            print(
                f"[Gemini TTS Retry] 一時エラー (HTTP {exc.code}) のため {delay} 秒後に再試行します "
                f"({attempt}/{len(TTS_RETRY_DELAYS_SECONDS)})"
            )
            time.sleep(delay)
        except Exception as exc:
            if attempt > len(TTS_RETRY_DELAYS_SECONDS) or not _is_transient_tts_error(exc):
                raise
            delay = TTS_RETRY_DELAYS_SECONDS[attempt - 1]
            print(
                f"[Gemini TTS Retry] 通信エラーのため {delay} 秒後に再試行します "
                f"({attempt}/{len(TTS_RETRY_DELAYS_SECONDS)}): {exc}"
            )
            time.sleep(delay)
    return False


def _apply_gemini_voice_eq(input_wav_path, output_wav_path):
    """Gemini TTS のサ行の刺さりを抑え、音量を -16 LUFS 基準へ整える。"""
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-i", input_wav_path,
            "-af", GEMINI_VOICE_EQ_FILTER,
            output_wav_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        print(f"[Error] FFmpeg EQ failed: {result.stderr[-1000:]}")
        return False
    return os.path.isfile(output_wav_path) and os.path.getsize(output_wav_path) > 0


def _synthesize_with_gemini_tts(parsed_lines, output_mp3_path, api_key):
    """Gemini 3.8 Flash TTS（通常1話一括合成＋サ行EQ＋現行BGM）で MP3 を生成する。"""
    chunks = split_turns_into_chunks(parsed_lines)
    if len(chunks) == 1:
        print(f"Gemini TTS ({GEMINI_TTS_MODEL}) で1話一括合成します...")
    else:
        print(f"Gemini TTS ({GEMINI_TTS_MODEL}) で {len(chunks)} チャンクに分割合成します...")
    with tempfile.TemporaryDirectory(prefix="podcast-gemini-tts-") as temp_dir:
        chunk_wavs = []
        for idx, chunk in enumerate(chunks, 1):
            wav_path = os.path.join(temp_dir, f"chunk_{idx}.wav")
            print(f" -> Chunk {idx}/{len(chunks)} ({len(chunk)} 発話) を合成中...")
            ok = synthesize_gemini_tts_chunk(chunk, wav_path, api_key)
            if not ok:
                return False
            chunk_wavs.append(wav_path)

        combined_wav = os.path.join(temp_dir, "speech-combined.wav")
        if len(chunk_wavs) == 1:
            shutil.copy2(chunk_wavs[0], combined_wav)
        elif not concatenate_mp3_files(chunk_wavs, combined_wav):
            return False

        eq_wav = os.path.join(temp_dir, "speech-eq.wav")
        if not _apply_gemini_voice_eq(combined_wav, eq_wav):
            return False

        print("\nBGMミキシング処理を開始します...")
        mix_success = mix_bgm(eq_wav, output_mp3_path)
        if not mix_success and output_mp3_path.endswith(".mp3"):
            # mix_bgm のフォールバックが WAV をコピーした場合は MP3 へ変換する
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name", "-of", "default=noprint_wrappers=1:nokey=1", output_mp3_path],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            if probe.returncode == 0 and probe.stdout.strip() != "mp3":
                converted = os.path.join(temp_dir, "speech-fallback.mp3")
                subprocess.run(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", eq_wav, "-c:a", "libmp3lame", "-q:a", "4", converted],
                    check=True,
                )
                shutil.copy2(converted, output_mp3_path)
        print(f"ポッドキャスト音声の生成が完了しました: {output_mp3_path}")
        return True


async def _synthesize_with_edge_tts(parsed_lines, output_mp3_path, speech_rate="+10%"):
    with tempfile.TemporaryDirectory(prefix="podcast-audio-") as temp_dir:
        temp_files = []
        print("Edge TTS で音声の個別生成を開始します...")
        for idx, (speaker, text) in enumerate(parsed_lines):
            voice = VOICE_MAP.get(speaker)
            if not voice:
                print(f"[Warning] Unknown speaker '{speaker}', skipping.")
                continue

            temp_line_path = os.path.join(temp_dir, f"line_{idx}.mp3")
            print(f" -> [{speaker}] を生成中... ({idx+1}/{len(parsed_lines)})")
            success = await generate_line_audio(
                text, voice, temp_line_path, speech_rate=speech_rate
            )
            if success:
                temp_files.append(temp_line_path)
                # 連続リクエストによるレートリミットを予防するため、ごく短い間隔を置く
                await asyncio.sleep(0.2)

        print("\n音声ファイルの結合処理を行っています...")
        temp_combined_path = os.path.join(temp_dir, "speech-combined.mp3")
        if not concatenate_mp3_files(temp_files, temp_combined_path):
            return False

        print("\nBGMミキシング処理を開始します...")
        mix_success = mix_bgm(temp_combined_path, output_mp3_path)

        if mix_success:
            print(f"ポッドキャスト音声の生成が完了しました: {output_mp3_path}")
            return True
        print("[Warning] BGMミキシング処理で問題が発生しましたが、音声自体は出力されました。")
        return True


def resolve_tts_provider():
    provider = os.getenv("TTS_PROVIDER", "gemini").strip().lower()
    return provider if provider in {"gemini", "edge"} else "gemini"


async def synthesize_podcast(script_path, output_mp3_path, speech_rate="+10%"):
    """台本から音声ファイルを生成し、FFmpegで結合してポッドキャストMP3を出力"""
    parsed_lines = parse_script_file(script_path)
    if not parsed_lines:
        print("[Error] No valid script lines found to synthesize.")
        return False

    print(f"台本の解析完了: {len(parsed_lines)} 行のセリフが見つかりました。")
    provider = resolve_tts_provider()
    allow_edge_fallback = os.getenv("TTS_ALLOW_EDGE_FALLBACK", "true").strip().lower() != "false"

    if provider == "gemini":
        api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
        if api_key:
            try:
                ok = await asyncio.to_thread(
                    _synthesize_with_gemini_tts, parsed_lines, output_mp3_path, api_key
                )
                if ok:
                    return True
            except Exception as exc:
                print(f"[Warning] Gemini TTS 合成に失敗しました ({type(exc).__name__}: {exc})")
        else:
            print("[Warning] GEMINI_API_KEY が未設定のため Gemini TTS を使用できません。")

        if not allow_edge_fallback:
            print("[Error] Edge TTS フォールバックが無効のため中断します。")
            return False
        print("[TTS Fallback] Edge TTS へフォールバックして音声合成を続行します。")

    try:
        return await _synthesize_with_edge_tts(
            parsed_lines, output_mp3_path, speech_rate=speech_rate
        )
    except Exception as e:
        print(f"[Error] Audio synthesis failed in synthesize_podcast: {e}")
        return False

if __name__ == "__main__":
    script_dir = os.path.dirname(__file__)
    test_script_path = os.path.join(script_dir, "todays_script.txt")
    output_mp3 = os.path.join(script_dir, "todays_podcast.mp3")
    
    print("音声合成のテストを開始します。")
    asyncio.run(synthesize_podcast(test_script_path, output_mp3))
