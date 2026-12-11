const ALLOWED_REACTIONS = new Set(["new", "known", "tried"]);
const REACTION_MESSAGES = {
  new: "初耳で記録しました",
  known: "知ってたで記録しました",
  tried: "試したで記録しました",
};
const MAX_BODY_BYTES = 4096;
const MAX_LEARNING_NOTE_BODY_BYTES = 32768;
const MAX_LEARNING_NOTE_CHARS = 20000;
const LEARNING_REPO_PATTERN = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const VALID_LEARNING_CATEGORIES = new Set(["基礎", "導入技術"]);
const LEARNING_SECRET_PATTERNS = [
  ["anthropic_api_key", /\bsk-ant-[A-Za-z0-9_-]{24,}/],
  ["openai_api_key", /\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{24,}/],
  ["google_api_key", /\bAIza[A-Za-z0-9_-]{30,}/],
  ["notion_token", /\b(?:ntn_|secret_)[A-Za-z0-9]{36,}/],
  ["github_token", /\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})/],
  ["slack_token", /\bxox[baprs]-[A-Za-z0-9-]{20,}/],
  ["aws_access_key", /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/],
  ["private_key", /-----BEGIN (?:[A-Z ]+ )?PRIVATE KEY-----/],
];
const LEARNING_ENV_SECRET_PATTERN =
  /^[ \t]*(?:export[ \t]+)?[A-Z0-9_]*(?:API_?KEY|ACCESS_?TOKEN|AUTH_?TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIALS?)[A-Z0-9_]*[ \t]*[=:][ \t]*["']?([A-Za-z0-9_.-]{24,})["']?[ \t]*$/gim;
const LEARNING_ENV_PLACEHOLDER =
  /your|placeholder|example|sample|dummy|changeme|xxxx|_here\b|\.\.\./i;
const LEARNING_ENV_CONSTANT = /^[A-Z0-9_]+$/;
const MAX_CLOCK_SKEW_MS = 24 * 60 * 60 * 1000;

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    },
  });
}

function plain(message, status = 200) {
  return new Response(message, {
    status,
    headers: {
      "content-type": "text/plain; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    },
  });
}

function secretMatches(left, right) {
  if (typeof left !== "string" || typeof right !== "string") return false;
  let difference = left.length ^ right.length;
  const maxLength = Math.max(left.length, right.length);
  for (let index = 0; index < maxLength; index += 1) {
    difference |= (left.charCodeAt(index) || 0) ^ (right.charCodeAt(index) || 0);
  }
  return difference === 0;
}

export function isAuthorized(request, expectedToken) {
  if (!expectedToken) return false;
  const authorization = request.headers.get("authorization") || "";
  const match = authorization.match(/^Bearer\s+(.+)$/i);
  return Boolean(match && secretMatches(match[1], expectedToken));
}

export function extractLatestEpisodeId(feedXml) {
  if (typeof feedXml !== "string") return null;
  const firstItem = feedXml.match(/<item\b[\s\S]*?<\/item>/i)?.[0] || "";
  const guidMatch = firstItem.match(
    /<guid\b[^>]*>\s*(podcast_\d{8}_\d{6})\.mp3\s*<\/guid>/i,
  );
  if (guidMatch) return guidMatch[1];

  const enclosureMatch = firstItem.match(
    /<enclosure\b[^>]*\burl=["'][^"']*\/(podcast_\d{8}_\d{6})\.mp3(?:[?&][^"']*)?["']/i,
  );
  return enclosureMatch?.[1] || null;
}

export function validateReactionPayload(payload, now = new Date()) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return { ok: false, error: "invalid_json" };
  }
  if (!ALLOWED_REACTIONS.has(payload.reaction)) {
    return { ok: false, error: "invalid_reaction" };
  }

  const occurredAt = payload.occurred_at ? new Date(payload.occurred_at) : now;
  if (Number.isNaN(occurredAt.getTime())) {
    return { ok: false, error: "invalid_occurred_at" };
  }
  if (Math.abs(now.getTime() - occurredAt.getTime()) > MAX_CLOCK_SKEW_MS) {
    return { ok: false, error: "occurred_at_out_of_range" };
  }
  return {
    ok: true,
    reaction: payload.reaction,
    occurredAt: occurredAt.toISOString(),
  };
}

function validateIdempotencyKey(value) {
  return typeof value === "string" && /^[A-Za-z0-9._:-]{8,128}$/.test(value);
}

export function shortcutIdempotencyKey(reaction, now = new Date()) {
  return `shortcut:${reaction}:${Math.floor(now.getTime() / 60000)}`;
}

async function fetchLatestEpisodeId(feedUrl) {
  if (!feedUrl) throw new Error("feed_url_missing");
  const response = await fetch(feedUrl, {
    headers: { accept: "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8" },
    cf: { cacheTtl: 300, cacheEverything: true },
  });
  if (!response.ok) throw new Error("feed_unavailable");
  const episodeId = extractLatestEpisodeId(await response.text());
  if (!episodeId) throw new Error("episode_not_found");
  return episodeId;
}

async function resolveEpisode(db, reaction, feedUrl) {
  if (reaction !== "tried") {
    return {
      episodeId: await fetchLatestEpisodeId(feedUrl),
      linkedReactionId: null,
    };
  }

  const previous = await db
    .prepare(
      "SELECT id, episode_id FROM reactions WHERE reaction = 'new' ORDER BY occurred_at DESC, received_at DESC LIMIT 1",
    )
    .first();
  if (!previous) return null;
  return {
    episodeId: previous.episode_id,
    linkedReactionId: previous.id,
  };
}

async function readJsonBody(request, maxBytes = MAX_BODY_BYTES) {
  const contentLength = Number(request.headers.get("content-length") || 0);
  if (contentLength > maxBytes) throw new Error("body_too_large");
  const text = await request.text();
  if (new TextEncoder().encode(text).byteLength > maxBytes) {
    throw new Error("body_too_large");
  }
  return JSON.parse(text);
}

async function readTextBody(request, maxBytes = MAX_LEARNING_NOTE_BODY_BYTES) {
  const contentLength = Number(request.headers.get("content-length") || 0);
  if (contentLength > maxBytes) throw new Error("body_too_large");
  const text = await request.text();
  if (new TextEncoder().encode(text).byteLength > maxBytes) {
    throw new Error("body_too_large");
  }
  return text;
}

export function detectLearningNoteSecret(text) {
  if (typeof text !== "string" || !text) return null;
  for (const [label, pattern] of LEARNING_SECRET_PATTERNS) {
    if (pattern.test(text)) return label;
  }
  LEARNING_ENV_SECRET_PATTERN.lastIndex = 0;
  let match;
  while ((match = LEARNING_ENV_SECRET_PATTERN.exec(text)) !== null) {
    const value = match[1];
    if (LEARNING_ENV_PLACEHOLDER.test(value) || LEARNING_ENV_CONSTANT.test(value)) {
      continue;
    }
    return "env_secret";
  }
  return null;
}

function stripOuterFence(text) {
  const lines = String(text || "").trim().split(/\r?\n/);
  if (
    lines.length >= 2 &&
    /^```[\w-]*$/.test(lines[0].trim()) &&
    lines[lines.length - 1].trim() === "```"
  ) {
    return lines.slice(1, -1).join("\n").trim();
  }
  return String(text || "").trim();
}

function extractCategoryAndCleanBody(body, explicitCategory) {
  let detected = VALID_LEARNING_CATEGORIES.has(explicitCategory)
    ? explicitCategory
    : null;
  const lines = body.split(/\r?\n/);
  const cleaned = [];
  let seenContent = false;
  for (const line of lines) {
    const trimmed = line.trim();
    if (!seenContent && !trimmed) continue;
    const metaMatch = trimmed.match(/^種別\s*[:：]\s*(基礎|導入技術)$/);
    if (!seenContent && metaMatch) {
      if (!detected) detected = metaMatch[1];
      continue;
    }
    if (!seenContent && line.startsWith("# ")) {
      const heading = line.slice(2).trim();
      const tagMatch = heading.match(/^(?:【導入技術】|\[導入技術\])\s*(.*)$/);
      if (tagMatch) {
        if (!detected) detected = "導入技術";
        cleaned.push(tagMatch[1] ? `# ${tagMatch[1].trim()}` : line);
        seenContent = true;
        continue;
      }
    }
    seenContent = true;
    cleaned.push(line);
  }
  return {
    category: detected || "基礎",
    body: cleaned.join("\n").trim(),
  };
}

function deriveLearningTitle(body, explicitTitle) {
  const given = typeof explicitTitle === "string" ? explicitTitle.trim() : "";
  if (given) return given.slice(0, 120);
  for (const line of body.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (!trimmed) continue;
    if (trimmed.startsWith("# ") && trimmed.slice(2).trim()) {
      return trimmed.slice(2).trim().slice(0, 120);
    }
    const plainLine = trimmed
      .replace(/^\s*(?:[-*+•・>]|\d+[.)])\s+/, "")
      .replace(/[*_`#[\]]+/g, "")
      .trim();
    if (plainLine) return plainLine.slice(0, 40);
  }
  return "学習メモ";
}

function safeSlug(title) {
  const cleaned = String(title || "")
    .replace(/[\\/:*?"<>|\x00-\x1f\s]+/g, "_")
    .replace(/^[._-]+|[._-]+$/g, "")
    .slice(0, 50);
  return cleaned || "note";
}

function encodeBase64Utf8(text) {
  const bytes = new TextEncoder().encode(text);
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

export function validateLearningNotePayload(payload, now = new Date()) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return { ok: false, error: "invalid_json" };
  }
  const rawContent =
    typeof payload.content === "string"
      ? payload.content
      : typeof payload.body === "string"
        ? payload.body
        : typeof payload.text === "string"
          ? payload.text
          : "";
  const unwrapped = stripOuterFence(rawContent);
  if (!unwrapped) {
    return { ok: false, error: "empty_content" };
  }
  if (unwrapped.length > MAX_LEARNING_NOTE_CHARS) {
    return { ok: false, error: "content_too_long" };
  }

  const explicitCategory =
    typeof payload.category === "string" ? payload.category.trim() : null;
  if (explicitCategory && !VALID_LEARNING_CATEGORIES.has(explicitCategory)) {
    return { ok: false, error: "invalid_category" };
  }
  const { category, body } = extractCategoryAndCleanBody(unwrapped, explicitCategory);
  if (!body) {
    return { ok: false, error: "empty_content" };
  }
  const title = deriveLearningTitle(body, payload.title);

  if (detectLearningNoteSecret(`${title}\n${body}`)) {
    return { ok: false, error: "secret_detected" };
  }

  const rawDate =
    typeof payload.learned_at === "string" ? payload.learned_at.trim() : "";
  if (rawDate && !/^\d{4}-\d{2}-\d{2}$/.test(rawDate)) {
    return { ok: false, error: "invalid_learned_at" };
  }
  const learnedAt = rawDate || getJstDateString(now);

  const allowedSources = new Set([
    "cloud_worker",
    "apple_shortcuts",
    "mac_clipboard",
    "cloud_ai",
    "api",
  ]);
  const source =
    typeof payload.source === "string" && allowedSources.has(payload.source)
      ? payload.source
      : "cloud_worker";

  return {
    ok: true,
    title,
    category,
    body,
    learnedAt,
    source,
  };
}

export function buildLearningNoteMarkdown(validated, id) {
  return [
    "---",
    `id: ${JSON.stringify(id)}`,
    `title: ${JSON.stringify(validated.title)}`,
    `category: ${JSON.stringify(validated.category)}`,
    "ai_radio: true",
    `learned_at: ${JSON.stringify(validated.learnedAt)}`,
    "initial_review_count: 0",
    'initial_last_reviewed: ""',
    `source: ${JSON.stringify(validated.source)}`,
    "---",
    "",
    validated.body,
    "",
  ].join("\n");
}

export function buildLearningNotePath(validated, id, notesDir = "notes") {
  const shortId = String(id).replace(/[^A-Za-z0-9]/g, "").slice(0, 8) || "note0000";
  const prefix = String(notesDir || "notes").replace(/^\/+|\/+$/g, "") || "notes";
  return `${prefix}/${validated.learnedAt}_${safeSlug(validated.title)}_${shortId}.md`;
}

export async function createCloudLearningNote(request, env, options = {}) {
  const repo = String(env.LEARNING_SOURCE_REPO || "").trim();
  const token = String(env.LEARNING_SOURCE_TOKEN || "").trim();
  const branch = String(env.LEARNING_SOURCE_BRANCH || "main").trim() || "main";
  const notesDir = String(env.LEARNING_SOURCE_PATH || "notes").trim() || "notes";

  if (!repo || !token || !LEARNING_REPO_PATTERN.test(repo)) {
    return json({ ok: false, error: "learning_store_unconfigured" }, 503);
  }

  let payload;
  try {
    const contentType = (request.headers.get("content-type") || "").toLowerCase();
    if (options.allowPlainText && !contentType.includes("application/json")) {
      const rawText = await readTextBody(request, MAX_LEARNING_NOTE_BODY_BYTES);
      payload = { content: rawText, source: "apple_shortcuts" };
    } else {
      payload = await readJsonBody(request, MAX_LEARNING_NOTE_BODY_BYTES);
    }
  } catch (error) {
    const code = error instanceof Error ? error.message : "invalid_json";
    return json(
      { ok: false, error: code === "body_too_large" ? code : "invalid_json" },
      code === "body_too_large" ? 413 : 400,
    );
  }

  const validated = validateLearningNotePayload(payload, options.now || new Date());
  if (!validated.ok) {
    return json(
      {
        ok: false,
        error: validated.error,
        message:
          validated.error === "secret_detected"
            ? "秘密情報らしき文字列が含まれているため登録しませんでした"
            : "学習ノートの内容を確認してください",
      },
      400,
    );
  }

  const id = options.id || crypto.randomUUID();
  const notePath = buildLearningNotePath(validated, id, notesDir);
  const markdown = buildLearningNoteMarkdown(validated, id);
  const encodedPath = notePath
    .split("/")
    .map((segment) => encodeURIComponent(segment))
    .join("/");
  const url = `https://api.github.com/repos/${repo}/contents/${encodedPath}`;
  const fetchImpl = options.fetch || fetch;

  try {
    const response = await fetchImpl(url, {
      method: "PUT",
      headers: {
        accept: "application/vnd.github+json",
        authorization: `Bearer ${token}`,
        "content-type": "application/json",
        "user-agent": "ai-radio-feedback-worker",
        "x-github-api-version": "2022-11-28",
      },
      body: JSON.stringify({
        message: `feat: add learning note (${validated.category})`,
        content: encodeBase64Utf8(markdown),
        branch,
      }),
    });

    if (!response.ok) {
      console.error(
        `ai_radio_learning_note_failed event=ai_radio_learning_note_failed stage=github_put status=${response.status}`,
      );
      return json(
        {
          ok: false,
          error: "learning_store_write_failed",
          message: "学習ストアへの保存に失敗しました",
        },
        502,
      );
    }
  } catch {
    console.error(
      "ai_radio_learning_note_failed event=ai_radio_learning_note_failed stage=github_put error_code=network_error",
    );
    return json(
      {
        ok: false,
        error: "learning_store_network_error",
        message: "学習ストアへの接続に失敗しました",
      },
      502,
    );
  }

  return json(
    {
      ok: true,
      id,
      title: validated.title,
      category: validated.category,
      learned_at: validated.learnedAt,
      path: notePath,
      message: `学習ノートを登録しました: ${validated.title}（${validated.category}）`,
    },
    201,
  );
}

async function createReaction(request, env, options = {}) {
  const idempotencyKey =
    options.idempotencyKey || request.headers.get("x-idempotency-key");
  if (!validateIdempotencyKey(idempotencyKey)) {
    return json({ ok: false, error: "invalid_idempotency_key" }, 400);
  }

  let payload;
  if (options.reaction) {
    payload = { reaction: options.reaction };
  } else {
    try {
      payload = await readJsonBody(request);
    } catch (error) {
      const code = error instanceof Error ? error.message : "invalid_json";
      return json(
        { ok: false, error: code === "body_too_large" ? code : "invalid_json" },
        code === "body_too_large" ? 413 : 400,
      );
    }
  }

  const validated = validateReactionPayload(payload);
  if (!validated.ok) return json({ ok: false, error: validated.error }, 400);

  const existing = await env.AI_RADIO_FEEDBACK_DB
    .prepare(
      "SELECT episode_id, reaction, occurred_at FROM reactions WHERE idempotency_key = ? LIMIT 1",
    )
    .bind(idempotencyKey)
    .first();
  if (existing) {
    if (existing.reaction !== validated.reaction) {
      return json({ ok: false, error: "idempotency_conflict" }, 409);
    }
    return json({
      ok: true,
      duplicate: true,
      episode_id: existing.episode_id,
      reaction: existing.reaction,
      occurred_at: existing.occurred_at,
      message: REACTION_MESSAGES[existing.reaction],
    });
  }

  let resolved;
  try {
    resolved = await resolveEpisode(
      env.AI_RADIO_FEEDBACK_DB,
      validated.reaction,
      env.PODCAST_FEED_URL,
    );
  } catch {
    return json({ ok: false, error: "episode_resolution_unavailable" }, 503);
  }
  if (!resolved) {
    return json(
      {
        ok: false,
        error: "no_recent_new_reaction",
        message: "対応する初耳の記録がありません",
      },
      409,
    );
  }

  const id = crypto.randomUUID();
  const receivedAt = new Date().toISOString();
  const insertResult = await env.AI_RADIO_FEEDBACK_DB
    .prepare(
      "INSERT OR IGNORE INTO reactions (id, idempotency_key, episode_id, reaction, occurred_at, received_at, source, linked_reaction_id) VALUES (?, ?, ?, ?, ?, ?, 'apple_shortcuts', ?)",
    )
    .bind(
      id,
      idempotencyKey,
      resolved.episodeId,
      validated.reaction,
      validated.occurredAt,
      receivedAt,
      resolved.linkedReactionId,
    )
    .run();

  if ((insertResult.meta?.changes ?? 1) === 0) {
    const raced = await env.AI_RADIO_FEEDBACK_DB
      .prepare(
        "SELECT episode_id, reaction, occurred_at FROM reactions WHERE idempotency_key = ? LIMIT 1",
      )
      .bind(idempotencyKey)
      .first();
    if (!raced || raced.reaction !== validated.reaction) {
      return json({ ok: false, error: "idempotency_conflict" }, 409);
    }
    return json({
      ok: true,
      duplicate: true,
      episode_id: raced.episode_id,
      reaction: raced.reaction,
      occurred_at: raced.occurred_at,
      message: REACTION_MESSAGES[raced.reaction],
    });
  }

  return json(
    {
      ok: true,
      duplicate: false,
      episode_id: resolved.episodeId,
      reaction: validated.reaction,
      occurred_at: validated.occurredAt,
      message: REACTION_MESSAGES[validated.reaction],
    },
    201,
  );
}

async function shortcutResponse(response) {
  const body = await response.json();
  const message = body.message || body.error || "記録できませんでした";
  return plain(message, response.status);
}

async function listRecentReactions(request, env) {
  const url = new URL(request.url);
  const requestedLimit = Number(url.searchParams.get("limit") || 20);
  const limit = Number.isInteger(requestedLimit)
    ? Math.min(Math.max(requestedLimit, 1), 50)
    : 20;
  const result = await env.AI_RADIO_FEEDBACK_DB
    .prepare(
      "SELECT episode_id, reaction, occurred_at FROM reactions ORDER BY occurred_at DESC, received_at DESC LIMIT ?",
    )
    .bind(limit)
    .all();
  return json({ ok: true, reactions: result.results || [] });
}

export function validateVoiceFeedbackPayload(payload, now = new Date()) {
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    return { ok: false, error: "invalid_json" };
  }
  const rawUtterance = typeof payload.raw_utterance === "string"
    ? payload.raw_utterance.trim()
    : (typeof payload.rawUtterance === "string" ? payload.rawUtterance.trim() : "");
  if (!rawUtterance || rawUtterance.length > 4000) {
    return { ok: false, error: "invalid_raw_utterance" };
  }
  const requestId = typeof payload.request_id === "string"
    ? payload.request_id.trim()
    : (typeof payload.requestId === "string" ? payload.requestId.trim() : "");
  if (!requestId || requestId.length > 128) {
    return { ok: false, error: "invalid_request_id" };
  }
  const rawOccurredAt = payload.occurred_at || payload.occurredAt;
  const occurredAt = rawOccurredAt ? new Date(rawOccurredAt) : now;
  if (Number.isNaN(occurredAt.getTime())) {
    return { ok: false, error: "invalid_occurred_at" };
  }
  if (Math.abs(now.getTime() - occurredAt.getTime()) > MAX_CLOCK_SKEW_MS) {
    return { ok: false, error: "occurred_at_out_of_range" };
  }

  const episodeId = typeof payload.episode_id === "string"
    ? payload.episode_id.trim()
    : (typeof payload.episodeId === "string" ? payload.episodeId.trim() : null);
  const feedbackType = typeof payload.feedback_type === "string"
    ? payload.feedback_type.trim()
    : (typeof payload.feedbackType === "string" ? payload.feedbackType.trim() : null);
  const difficultySignal = typeof payload.difficulty_signal === "string"
    ? payload.difficulty_signal.trim()
    : (typeof payload.difficultySignal === "string" ? payload.difficultySignal.trim() : null);
  const usefulnessSignal = typeof payload.usefulness_signal === "string"
    ? payload.usefulness_signal.trim()
    : (typeof payload.usefulnessSignal === "string" ? payload.usefulnessSignal.trim() : null);
  const comment = typeof payload.comment === "string" ? payload.comment.trim() : null;
  const source = typeof payload.source === "string" && ["nagi_voice", "api", "manual"].includes(payload.source)
    ? payload.source
    : "nagi_voice";
  const resolveLatest = Boolean(payload.resolve_latest || payload.resolveLatest || episodeId === "latest");

  return {
    ok: true,
    requestId,
    rawUtterance,
    episodeId: episodeId === "latest" ? null : episodeId,
    occurredAt: occurredAt.toISOString(),
    feedbackType,
    difficultySignal,
    usefulnessSignal,
    comment,
    source,
    resolveLatest,
    metadata: payload.metadata ? JSON.stringify(payload.metadata) : null,
  };
}

async function createVoiceFeedback(request, env) {
  let payload;
  try {
    payload = await readJsonBody(request);
  } catch (error) {
    const code = error instanceof Error ? error.message : "invalid_json";
    return json(
      { ok: false, error: code === "body_too_large" ? code : "invalid_json" },
      code === "body_too_large" ? 413 : 400,
    );
  }

  const validated = validateVoiceFeedbackPayload(payload);
  if (!validated.ok) return json({ ok: false, error: validated.error }, 400);

  const existing = await env.AI_RADIO_FEEDBACK_DB
    .prepare(
      "SELECT id, request_id, episode_id, raw_utterance, occurred_at FROM voice_feedbacks WHERE request_id = ? LIMIT 1",
    )
    .bind(validated.requestId)
    .first();
  if (existing) {
    if (existing.raw_utterance !== validated.rawUtterance) {
      return json({ ok: false, error: "request_id_conflict" }, 409);
    }
    return json({
      ok: true,
      duplicate: true,
      id: existing.id,
      request_id: existing.request_id,
      episode_id: existing.episode_id,
      raw_utterance: existing.raw_utterance,
      occurred_at: existing.occurred_at,
      message: "AI Podcastのfeedbackを記録しました",
    });
  }

  let finalEpisodeId = validated.episodeId;
  const shouldResolveLatest = validated.resolveLatest || (!finalEpisodeId && /(今日|今朝|今|最新|前回|今の回)/.test(validated.rawUtterance));
  if (!finalEpisodeId && shouldResolveLatest) {
    try {
      finalEpisodeId = await fetchLatestEpisodeId(env.PODCAST_FEED_URL);
    } catch {
      finalEpisodeId = null;
    }
  }

  const id = crypto.randomUUID();
  const receivedAt = new Date().toISOString();
  await env.AI_RADIO_FEEDBACK_DB
    .prepare(
      "INSERT INTO voice_feedbacks (id, request_id, episode_id, raw_utterance, feedback_type, difficulty_signal, usefulness_signal, comment, metadata, occurred_at, received_at, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
    )
    .bind(
      id,
      validated.requestId,
      finalEpisodeId,
      validated.rawUtterance,
      validated.feedbackType,
      validated.difficultySignal,
      validated.usefulnessSignal,
      validated.comment,
      validated.metadata,
      validated.occurredAt,
      receivedAt,
      validated.source,
    )
    .run();

  return json(
    {
      ok: true,
      duplicate: false,
      id,
      request_id: validated.requestId,
      episode_id: finalEpisodeId,
      raw_utterance: validated.rawUtterance,
      occurred_at: validated.occurredAt,
      message: "AI Podcastのfeedbackを記録しました",
    },
    201,
  );
}

async function listRecentVoiceFeedbacks(request, env) {
  const url = new URL(request.url);
  const requestedLimit = Number(url.searchParams.get("limit") || 20);
  const limit = Number.isInteger(requestedLimit)
    ? Math.min(Math.max(requestedLimit, 1), 50)
    : 20;
  const result = await env.AI_RADIO_FEEDBACK_DB
    .prepare(
      "SELECT id, request_id, episode_id, raw_utterance, feedback_type, difficulty_signal, usefulness_signal, comment, occurred_at, received_at, source FROM voice_feedbacks ORDER BY occurred_at DESC, received_at DESC LIMIT ?",
    )
    .bind(limit)
    .all();
  return json({ ok: true, feedbacks: result.results || [] });
}

export function formatDispatchErrorLog(result) {
  const parts = [
    "ai_radio_dispatch_failed",
    "event=ai_radio_dispatch_failed",
    "stage=github_dispatch",
    `error_code=${result?.error || "unknown"}`,
  ];
  if (typeof result?.status === "number") {
    parts.push(`status=${result.status}`);
  }
  return parts.join(" ");
}

export async function dispatchPodcastWorkflow(env, options = {}) {
  const token = env.GITHUB_DISPATCH_TOKEN;
  if (!token) {
    return { ok: false, error: "token_missing" };
  }

  const repo = env.GITHUB_REPO || "hachimarua/ai-podcast";
  const workflow = env.GITHUB_WORKFLOW_FILE || "podcast.yml";
  const ref = options.ref || "main";
  const inputs = options.inputs || {};

  const url = `https://api.github.com/repos/${repo}/actions/workflows/${workflow}/dispatches`;
  const fetchImpl = options.fetch || fetch;

  try {
    const response = await fetchImpl(url, {
      method: "POST",
      headers: {
        accept: "application/vnd.github+json",
        authorization: `Bearer ${token}`,
        "user-agent": "ai-radio-feedback-worker",
        "x-github-api-version": "2022-11-28",
      },
      body: JSON.stringify({
        ref,
        inputs,
      }),
    });

    if (!response.ok) {
      return { ok: false, status: response.status, error: "github_dispatch_failed" };
    }

    console.log(`Successfully dispatched ${workflow} on ${repo} (${ref})`);
    return { ok: true, status: response.status };
  } catch {
    return { ok: false, error: "network_error" };
  }
}

export const CRON_LOCK_TIMEOUT_MS = 10 * 60 * 1000;

export function getJstDateString(date = new Date()) {
  const jstDate = new Date(date.getTime() + 9 * 60 * 60 * 1000);
  return jstDate.toISOString().slice(0, 10);
}

export async function acquireCronDispatchLock(db, dispatchDate, now = new Date()) {
  if (!db) return { acquired: true, reason: "no_db" };
  const nowIso = now.toISOString();
  const lockToken = crypto.randomUUID();

  try {
    let insertConflict = false;
    try {
      const result = await db
        .prepare(
          "INSERT INTO cron_dispatches (dispatch_date, status, dispatched_at, workflow_file, lock_token) VALUES (?, 'in_progress', ?, 'podcast.yml', ?)",
        )
        .bind(dispatchDate, nowIso, lockToken)
        .run();
      if ((result.meta?.changes ?? 1) > 0) {
        return { acquired: true, lockToken };
      }
    } catch (err) {
      const msg = String(err?.message || "");
      if (
        msg.includes("UNIQUE") ||
        msg.includes("constraint") ||
        msg.includes("already exists")
      ) {
        insertConflict = true;
      } else {
        console.error(`ai_radio_cron_db_error stage=acquire_insert error=${msg}`);
        return { acquired: false, reason: "db_error" };
      }
    }

    const existing = await db
      .prepare(
        "SELECT status, dispatched_at, lock_token FROM cron_dispatches WHERE dispatch_date = ?",
      )
      .bind(dispatchDate)
      .first();

    if (!existing) {
      return { acquired: false, reason: "not_found" };
    }

    if (existing.status === "completed") {
      return { acquired: false, reason: "already_completed" };
    }

    if (existing.status === "in_progress") {
      const dispatchedAtMs = new Date(existing.dispatched_at).getTime();
      const elapsedMs = now.getTime() - dispatchedAtMs;
      if (elapsedMs < CRON_LOCK_TIMEOUT_MS) {
        return { acquired: false, reason: "lock_active" };
      }
    }

    // CAS (Compare-And-Swap) update to prevent concurrent takeovers
    const updateResult = await db
      .prepare(
        "UPDATE cron_dispatches SET status = 'in_progress', dispatched_at = ?, lock_token = ?, error_message = NULL WHERE dispatch_date = ? AND status = ? AND dispatched_at = ?",
      )
      .bind(nowIso, lockToken, dispatchDate, existing.status, existing.dispatched_at)
      .run();

    if ((updateResult.meta?.changes ?? 0) > 0) {
      return { acquired: true, lockToken };
    }

    return { acquired: false, reason: "race_lost" };
  } catch (err) {
    console.error(`ai_radio_cron_db_error stage=acquire_lock error=${err?.message || "unknown"}`);
    return { acquired: false, reason: "db_error" };
  }
}

export async function completeCronDispatchLock(db, dispatchDate, lockToken, now = new Date()) {
  if (!db) return { ok: false, reason: "no_db" };
  try {
    const query = lockToken
      ? "UPDATE cron_dispatches SET status = 'completed', completed_at = ? WHERE dispatch_date = ? AND lock_token = ?"
      : "UPDATE cron_dispatches SET status = 'completed', completed_at = ? WHERE dispatch_date = ?";
    const stmt = db.prepare(query);
    const bound = lockToken
      ? stmt.bind(now.toISOString(), dispatchDate, lockToken)
      : stmt.bind(now.toISOString(), dispatchDate);
    const res = await bound.run();
    return { ok: (res.meta?.changes ?? 0) > 0 };
  } catch (err) {
    console.error(`ai_radio_cron_db_error stage=complete_lock error=${err?.message || "unknown"}`);
    return { ok: false, reason: "db_error" };
  }
}

export async function failCronDispatchLock(db, dispatchDate, lockToken, errorMsg = "") {
  if (!db) return { ok: false, reason: "no_db" };
  try {
    const query = lockToken
      ? "UPDATE cron_dispatches SET status = 'failed', error_message = ? WHERE dispatch_date = ? AND lock_token = ?"
      : "UPDATE cron_dispatches SET status = 'failed', error_message = ? WHERE dispatch_date = ?";
    const stmt = db.prepare(query);
    const bound = lockToken
      ? stmt.bind(String(errorMsg).slice(0, 500), dispatchDate, lockToken)
      : stmt.bind(String(errorMsg).slice(0, 500), dispatchDate);
    const res = await bound.run();
    return { ok: (res.meta?.changes ?? 0) > 0 };
  } catch (err) {
    console.error(`ai_radio_cron_db_error stage=fail_lock error=${err?.message || "unknown"}`);
    return { ok: false, reason: "db_error" };
  }
}

export default {
  async scheduled(event, env, ctx) {
    console.log(
      `Cron triggered: ${event.cron || "17 19 * * SUN,TUE,FRI"} at ${new Date().toISOString()}`,
    );
    const dispatchDate = getJstDateString();
    const lock = await acquireCronDispatchLock(env.AI_RADIO_FEEDBACK_DB, dispatchDate);
    if (!lock.acquired) {
      console.log(`Cron dispatch skipped for ${dispatchDate}: reason=${lock.reason}`);
      return;
    }

    const result = await dispatchPodcastWorkflow(env);
    if (!result.ok) {
      await failCronDispatchLock(
        env.AI_RADIO_FEEDBACK_DB,
        dispatchDate,
        lock.lockToken,
        result.error,
      );
      console.error(formatDispatchErrorLog(result));
    } else {
      await completeCronDispatchLock(
        env.AI_RADIO_FEEDBACK_DB,
        dispatchDate,
        lock.lockToken,
      );
    }
  },

  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/health") {
      return json({ ok: true, service: "ai-radio-feedback" });
    }

    const isLearningNotesPath =
      url.pathname === "/v1/learning-notes" ||
      url.pathname === "/v1/learning-notes/shortcut";
    const authorized = isLearningNotesPath
      ? isAuthorized(request, env.LEARNING_NOTES_TOKEN) ||
        isAuthorized(request, env.FEEDBACK_TOKEN)
      : isAuthorized(request, env.FEEDBACK_TOKEN);
    if (!authorized) {
      return json({ ok: false, error: "unauthorized" }, 401);
    }

    try {
      const shortcutMatch = url.pathname.match(
        /^\/v1\/reactions\/(new|known|tried)$/,
      );
      if (request.method === "POST" && shortcutMatch) {
        const reaction = shortcutMatch[1];
        const response = await createReaction(request, env, {
          reaction,
          idempotencyKey: shortcutIdempotencyKey(reaction),
        });
        return await shortcutResponse(response);
      }
      if (request.method === "POST" && url.pathname === "/v1/reactions") {
        return await createReaction(request, env);
      }
      if (request.method === "GET" && url.pathname === "/v1/reactions/recent") {
        return await listRecentReactions(request, env);
      }
      if (request.method === "POST" && url.pathname === "/v1/voice-feedback") {
        return await createVoiceFeedback(request, env);
      }
      if (request.method === "GET" && url.pathname === "/v1/voice-feedback/recent") {
        return await listRecentVoiceFeedbacks(request, env);
      }
      if (request.method === "POST" && url.pathname === "/v1/learning-notes") {
        return await createCloudLearningNote(request, env);
      }
      if (request.method === "POST" && url.pathname === "/v1/learning-notes/shortcut") {
        const response = await createCloudLearningNote(request, env, {
          allowPlainText: true,
        });
        return await shortcutResponse(response);
      }
      return json({ ok: false, error: "not_found" }, 404);
    } catch {
      console.error("ai_radio_feedback_request_failed");
      return json({ ok: false, error: "internal_error" }, 500);
    }
  },
};
