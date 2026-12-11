#!/usr/bin/env python3
"""Save a study answer from any AI chat as a promoted Obsidian learning note.

The clipboard text is written into the vault's Learning directory with the
frontmatter that obsidian_inbox_adapter.py requires.  Nothing else in the vault
is read or modified.

A clipboard that opens with `# 用語名` is already in the final shape and is kept
verbatim (`format: structured`).  Plain prose from a side chat is accepted too
and marked `format: raw`, so the intake stage can name and organise it later.
An empty, oversized, or secret-bearing clipboard is refused here: judging what
is worth keeping happens downstream, where the whole text is available.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

DEFAULT_CLOUD_API_URL = "https://ai-radio-feedback.hachiotsssg.workers.dev/v1/learning-notes"
KEYCHAIN_SERVICES = (
    "ai-radio-feedback.LEARNING_NOTES_TOKEN",
    "ai-radio-feedback.FEEDBACK_TOKEN",
)
KEYCHAIN_ACCOUNT = "ai-radio-feedback"

DEFAULT_VAULT = Path.home() / "Documents" / "Obsidian" / "MainVault"
LEARNING_RELATIVE_PATH = Path("20_Dev_開発") / "Learning"
MAX_NOTE_CHARACTERS = 20_000
UNSAFE_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
FENCE_LINE = re.compile(r"^```[\w-]*$")
PROVISIONAL_TITLE_CHARACTERS = 40
FALLBACK_TITLE = "学習メモ"
LIST_MARKER = re.compile(r"^\s*(?:[-*+•・>]|\d+[.)])\s+")
INLINE_MARKUP = re.compile(r"[*_`#\[\]]+")
SENTENCE_BREAK = re.compile(r"[。．.!?！？:：、,]")
ADOPTED_TECH_TAG = re.compile(r"^(?:【導入技術】|\[導入技術\])\s*")
CATEGORY_META_LINE = re.compile(r"^\s*種別\s*[:：]\s*(基礎|導入技術)\s*$")
VALID_CATEGORIES = ("基礎", "導入技術")

# クリップボード誤爆で秘密情報がvault→Notion受信箱→LLMへ流れるのを、唯一の流入口である
# ここで止める。判定は「その文字列でしか成立しない形」だけに絞り、学習ノートの本文
# （APIキーの説明そのものなど）を巻き込まないようにする。
SECRET_PATTERNS = (
    ("Anthropic APIキー", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{24,}")),
    ("OpenAI APIキー", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}")),
    ("Google APIキー", re.compile(r"\bAIza[A-Za-z0-9_-]{30,}")),
    ("Notionトークン", re.compile(r"\b(?:ntn_|secret_)[A-Za-z0-9]{36,}")),
    ("GitHubトークン", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})")),
    ("Slackトークン", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}")),
    ("AWSアクセスキー", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("秘密鍵", re.compile(r"-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----")),
)

# `.env` を丸ごとコピーした場合の受け皿。値が実在のキーらしい長さのときだけ拾い、
# プレースホルダ（YOUR_..., <your-key> 等）は学習ノートとして通す。
ENV_ASSIGNMENT = re.compile(
    r"(?im)^[ \t]*(?:export[ \t]+)?[A-Z0-9_]*"
    r"(?:API_?KEY|ACCESS_?TOKEN|AUTH_?TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)"
    r"[A-Z0-9_]*[ \t]*[=:][ \t]*[\"\']?([A-Za-z0-9_\-\.]{24,})[\"\']?[ \t]*$"
)
ENV_PLACEHOLDER = re.compile(
    r"(?i)your|placeholder|example|sample|dummy|changeme|xxxx|_here\b|\.\.\."
)
# 定数名を代入しているだけの行を通すための逃がし。ここだけは大文字であることが
# 判定の根拠なので、上の (?i) とは意図的に分けている。
ENV_CONSTANT_NAME = re.compile(r"^[A-Z0-9_]+$")


def detect_secret(body: str) -> str | None:
    """Name the kind of secret found in the clipboard, or return ``None``.

    Only the label is returned. The matched text itself is never surfaced,
    because the caller prints the message and Hammerspoon shows it on screen.
    """
    for label, pattern in SECRET_PATTERNS:
        if pattern.search(body):
            return label
    for match in ENV_ASSIGNMENT.finditer(body):
        value = match.group(1)
        if ENV_PLACEHOLDER.search(value) or ENV_CONSTANT_NAME.match(value):
            continue
        return "環境変数ファイルの秘密値"
    return None


class SaveNoteError(RuntimeError):
    pass


def read_clipboard() -> str:
    result = subprocess.run(
        ["/usr/bin/pbpaste"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=15,
        check=False,
    )
    if result.returncode != 0:
        raise SaveNoteError("クリップボードを読めませんでした")
    return result.stdout


def strip_outer_fence(text: str) -> str:
    """Unwrap a whole answer that was copied as a single fenced code block."""
    lines = text.strip().splitlines()
    if len(lines) >= 2 and FENCE_LINE.match(lines[0].strip()) and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return text.strip()


def provisional_title(line: str) -> str:
    """Name a headingless note from its opening line, for the filename only."""
    text = INLINE_MARKUP.sub("", LIST_MARKER.sub("", line)).strip(" 　-–—:：")
    if not text:
        return FALLBACK_TITLE
    head = text[: PROVISIONAL_TITLE_CHARACTERS + 1]
    boundary = SENTENCE_BREAK.search(head)
    if boundary and boundary.start():
        return head[: boundary.start()]
    return text[:PROVISIONAL_TITLE_CHARACTERS].strip() or FALLBACK_TITLE


def derive_title(body: str) -> tuple[str, bool]:
    """Return the note title and whether the clipboard was already structured.

    `# 用語名` on the first line means the保存用ブロック shape, which downstream
    registers verbatim.  Anything else keeps a provisional title and is handed
    to the intake stage to be named properly.
    """
    for line in body.splitlines():
        if not line.strip():
            continue
        if line.startswith("# ") and line[2:].strip():
            return line[2:].strip()[:120], True
        return provisional_title(line), False
    raise SaveNoteError("クリップボードが空です")


def safe_stem(title: str) -> str:
    stem = UNSAFE_FILENAME_CHARS.sub("_", title).strip(" ._")
    return stem[:60] or "learning_note"


def detect_note_category(body: str, explicit_category: str | None = None) -> tuple[str | None, str]:
    """Extract optional category (`導入技術` / `基礎`) from flag, meta line, or H1 tag."""
    if explicit_category in VALID_CATEGORIES:
        return explicit_category, body

    lines = body.splitlines()
    detected: str | None = None
    cleaned_lines: list[str] = []
    seen_content = False
    for line in lines:
        stripped = line.strip()
        if not seen_content and not stripped:
            continue
        meta_match = CATEGORY_META_LINE.match(stripped)
        if not seen_content and meta_match:
            detected = meta_match.group(1)
            continue
        if not seen_content and line.startswith("# "):
            heading_text = line[2:].strip()
            if ADOPTED_TECH_TAG.match(heading_text):
                detected = "導入技術"
                heading_text = ADOPTED_TECH_TAG.sub("", heading_text).strip()
                cleaned_lines.append(f"# {heading_text}" if heading_text else line)
                seen_content = True
                continue
        seen_content = True
        cleaned_lines.append(line)
    return detected, "\n".join(cleaned_lines).strip()


def build_note(
    body: str, created: date, *, structured: bool, category: str | None = None
) -> str:
    category_line = f"category: {category}\n" if category in VALID_CATEGORIES else ""
    return (
        "---\n"
        "type: learning_note\n"
        "ai_radio: true\n"
        f"created: {created.isoformat()}\n"
        "source: clipboard\n"
        f"format: {'structured' if structured else 'raw'}\n"
        f"{category_line}"
        "---\n"
        f"{body.strip()}\n"
    )


def unique_path(directory: Path, stem: str) -> Path:
    candidate = directory / f"{stem}.md"
    if not candidate.exists():
        return candidate
    for suffix in range(2, 100):
        candidate = directory / f"{stem}-{suffix}.md"
        if not candidate.exists():
            return candidate
    raise SaveNoteError(f"同名ノートが多すぎます: {stem}")


def write_atomic(path: Path, text: str) -> None:
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False, prefix=".learning-note-"
    ) as handle:
        handle.write(text)
        temporary = Path(handle.name)
    os.replace(temporary, path)


def save_note(
    text: str,
    *,
    vault: Path,
    today: date | None = None,
    category: str | None = None,
) -> Path:
    today = today or date.today()
    body = strip_outer_fence(text)
    if not body:
        raise SaveNoteError("クリップボードが空です")
    if len(body) > MAX_NOTE_CHARACTERS:
        raise SaveNoteError(f"本文が{MAX_NOTE_CHARACTERS}文字を超えています")
    secret = detect_secret(body)
    if secret:
        raise SaveNoteError(f"{secret}らしき文字列を検出しました")

    learning_root = (vault.expanduser() / LEARNING_RELATIVE_PATH).resolve()
    if not learning_root.is_dir():
        raise SaveNoteError(f"Learningフォルダが見つかりません: {learning_root}")

    resolved_category, cleaned_body = detect_note_category(body, explicit_category=category)
    if not cleaned_body:
        raise SaveNoteError("クリップボードが空です")
    title, structured = derive_title(cleaned_body)
    path = unique_path(learning_root, f"{today.isoformat()}_{safe_stem(title)}")
    write_atomic(
        path,
        build_note(cleaned_body, today, structured=structured, category=resolved_category),
    )
    return path


def read_cloud_api_token() -> str:
    env_token = (
        os.getenv("LEARNING_NOTES_API_TOKEN")
        or os.getenv("LEARNING_NOTES_TOKEN")
        or os.getenv("FEEDBACK_TOKEN")
        or ""
    ).strip()
    if env_token:
        return env_token
    if sys.platform != "darwin":
        return ""
    for service in KEYCHAIN_SERVICES:
        result = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", service, "-a", KEYCHAIN_ACCOUNT, "-w"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return ""


def push_note_to_cloud(
    text: str,
    *,
    category: str | None = None,
    learned_at: date | None = None,
    api_url: str | None = None,
    token: str | None = None,
) -> dict:
    resolved_url = (api_url or os.getenv("LEARNING_NOTES_API_URL") or DEFAULT_CLOUD_API_URL).strip()
    resolved_token = (token if token is not None else read_cloud_api_token()).strip()
    if not resolved_token:
        raise SaveNoteError("クラウド学習APIのトークンが未設定です")
    payload: dict[str, object] = {
        "content": text,
        "source": "mac_clipboard",
    }
    if category in VALID_CATEGORIES:
        payload["category"] = category
    if learned_at is not None:
        payload["learned_at"] = learned_at.isoformat()
    req = urllib.request.Request(
        resolved_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {resolved_token}",
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "ai-podcast-mac-clipboard",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise SaveNoteError(f"クラウド学習ストア送信が失敗しました (HTTP {exc.code})") from exc
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as exc:
        raise SaveNoteError(f"クラウド学習ストアへ接続できませんでした ({type(exc).__name__})") from exc


def run_import(workspace: Path) -> str:
    python = workspace / "venv" / "bin" / "python"
    script = workspace / "obsidian_inbox_adapter.py"
    result = subprocess.run(
        [str(python), str(script)],
        cwd=workspace,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        raise SaveNoteError(f"取り込みが失敗しました (exit {result.returncode})")
    return result.stdout.strip()


def notify(message: str, title: str = "AI学習ラジオ") -> None:
    subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            "on run argv",
            "-e",
            "display notification (item 1 of argv) with title (item 2 of argv)",
            "-e",
            "end run",
            message,
            title,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )


def main() -> None:
    workspace_default = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser()
    parser.add_argument("--vault", type=Path, default=Path(os.getenv("OBSIDIAN_VAULT_PATH", DEFAULT_VAULT)))
    parser.add_argument("--workspace", type=Path, default=workspace_default)
    parser.add_argument("--stdin", action="store_true", help="クリップボードではなく標準入力から読む")
    parser.add_argument("--no-import", action="store_true", help="Notion受信箱への取り込みを行わない")
    parser.add_argument("--no-notify", action="store_true", help="通知を出さない")
    parser.add_argument(
        "--category",
        choices=VALID_CATEGORIES,
        default=None,
        help="学習DBの種別（基礎 / 導入技術）。省略時は本文先頭から自動判定",
    )
    args = parser.parse_args()

    try:
        text = sys.stdin.read() if args.stdin else read_clipboard()
        path = save_note(text, vault=args.vault, category=args.category)
    except SaveNoteError as exc:
        print(f"保存しませんでした: {exc}", file=sys.stderr)
        if not args.no_notify:
            notify(str(exc), "保存しませんでした")
        raise SystemExit(1) from exc

    print(f"保存しました: {path}")
    message = path.stem
    if not args.no_import:
        try:
            cloud_result = push_note_to_cloud(
                text,
                category=args.category,
                learned_at=date.today(),
            )
            print(f"imported=1 cloud_path={cloud_result.get('path', '')}")
            message = f"{path.stem} / クラウド学習ストアへ登録"
        except SaveNoteError as exc:
            print(f"クラウド送信は次回へ延期します: {exc}", file=sys.stderr)
            message = f"{path.stem} / クラウド送信は次回へ延期"
    if not args.no_notify:
        notify(message, "学習ノートを保存")


if __name__ == "__main__":
    main()
