import assert from "node:assert/strict";
import test from "node:test";

import worker, {
  buildLearningNoteMarkdown,
  buildLearningNotePath,
  createCloudLearningNote,
  detectLearningNoteSecret,
  validateLearningNotePayload,
} from "../src/index.js";

test("validateLearningNotePayload detects adopted_tech tag and strips tag from heading", () => {
  const now = new Date("2026-12-12T00:00:00.000Z");
  const result = validateLearningNotePayload(
    {
      content: "# 【導入技術】CASロックによる排他制御\n\n並列実行の二重発火を防ぐ。",
    },
    now,
  );
  assert.equal(result.ok, true);
  assert.equal(result.category, "導入技術");
  assert.equal(result.title, "CASロックによる排他制御");
  assert.equal(result.learnedAt, "2026-12-12");
  assert.match(result.body, /# CASロックによる排他制御/);
});

test("validateLearningNotePayload detects category meta line and rejects secrets", () => {
  const metaResult = validateLearningNotePayload({
    content: "種別: 導入技術\n# D1のマイグレーション\n\nスキーマ変更を順番に適用する。",
  });
  assert.equal(metaResult.ok, true);
  assert.equal(metaResult.category, "導入技術");

  const secretResult = validateLearningNotePayload({
    content: `# 秘密のメモ\n\ngithub_pat_${"A".repeat(55)}`,
  });
  assert.equal(secretResult.ok, false);
  assert.equal(secretResult.error, "secret_detected");
  assert.equal(detectLearningNoteSecret("通常のAPIキー概念の説明"), null);
});

test("buildLearningNoteMarkdown and path produce cloud-native frontmatter", () => {
  const validated = validateLearningNotePayload({
    content: "# 冪等性\n\n何度実行しても同じ結果になる性質。",
    learned_at: "2026-12-12",
    source: "mac_clipboard",
  });
  assert.equal(validated.ok, true);
  const md = buildLearningNoteMarkdown(validated, "11111111-2222-3333-4444-555555555555");
  assert.match(md, /ai_radio: true/);
  assert.match(md, /category: "基礎"/);
  assert.match(md, /initial_review_count: 0/);
  const path = buildLearningNotePath(validated, "11111111-2222-3333-4444-555555555555");
  assert.equal(path, "notes/2026-12-12_冪等性_11111111.md");
});

test("POST /v1/learning-notes requires authorization", async () => {
  const req = new Request("https://example.test/v1/learning-notes", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ content: "# Test\nBody" }),
  });
  const res = await worker.fetch(req, { FEEDBACK_TOKEN: "secret-token" });
  assert.equal(res.status, 401);
});

test("dedicated LEARNING_NOTES_TOKEN authorizes learning-notes only and not reactions", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ content: { sha: "abc" } }), { status: 201 });
  try {
    const env = {
      FEEDBACK_TOKEN: "feedback-only-token",
      LEARNING_NOTES_TOKEN: "learning-only-token",
      LEARNING_SOURCE_REPO: "example-owner/example-notes",
      LEARNING_SOURCE_TOKEN: "ghp_test_token",
    };
    const noteReq = new Request("https://example.test/v1/learning-notes", {
      method: "POST",
      headers: {
        authorization: "Bearer learning-only-token",
        "content-type": "application/json",
      },
      body: JSON.stringify({ content: "# 専用トークン\n本文" }),
    });
    const noteRes = await worker.fetch(noteReq, env);
    assert.equal(noteRes.status, 201);

    const reactionReq = new Request("https://example.test/v1/reactions/new", {
      method: "POST",
      headers: { authorization: "Bearer learning-only-token" },
    });
    const reactionRes = await worker.fetch(reactionReq, env);
    assert.equal(reactionRes.status, 401);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("createCloudLearningNote writes UTF-8 base64 markdown to GitHub Contents API", async () => {
  let capturedUrl = "";
  let capturedInit = null;
  const fakeFetch = async (url, init) => {
    capturedUrl = url;
    capturedInit = init;
    return new Response(JSON.stringify({ content: { sha: "abc" } }), { status: 201 });
  };
  const req = new Request("https://example.test/v1/learning-notes", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      content: "# 【導入技術】Tarball API 読み取り\n\n1リクエストで全ノートを取得する。",
      learned_at: "2026-12-12",
    }),
  });
  const res = await createCloudLearningNote(
    req,
    {
      LEARNING_SOURCE_REPO: "example-owner/example-notes",
      LEARNING_SOURCE_TOKEN: "ghp_test_token",
    },
    {
      id: "abcdef12-0000-0000-0000-000000000000",
      fetch: fakeFetch,
    },
  );
  assert.equal(res.status, 201);
  const body = await res.json();
  assert.equal(body.ok, true);
  assert.equal(body.category, "導入技術");
  assert.match(capturedUrl, /repos\/example-owner\/example-notes\/contents\/notes\//);
  assert.equal(capturedInit.method, "PUT");
  const putPayload = JSON.parse(capturedInit.body);
  const decoded = Buffer.from(putPayload.content, "base64").toString("utf-8");
  assert.match(decoded, /title: "Tarball API 読み取り"/);
  assert.match(decoded, /category: "導入技術"/);
  assert.match(decoded, /ai_radio: true/);
});

test("POST /v1/learning-notes/shortcut accepts plain text and returns plain confirmation", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ content: { sha: "abc" } }), { status: 201 });
  try {
    const req = new Request("https://example.test/v1/learning-notes/shortcut", {
      method: "POST",
      headers: {
        authorization: "Bearer tok-123",
        "content-type": "text/plain; charset=utf-8",
      },
      body: "# サーキットブレーカー\n\n障害連鎖を遮断する仕組み。",
    });
    const res = await worker.fetch(req, {
      FEEDBACK_TOKEN: "tok-123",
      LEARNING_SOURCE_REPO: "example-owner/example-notes",
      LEARNING_SOURCE_TOKEN: "ghp_test_token",
    });
    assert.equal(res.status, 201);
    const text = await res.text();
    assert.match(text, /学習ノートを登録しました: サーキットブレーカー（基礎）/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("createCloudLearningNote returns 503 when unconfigured and 502 without leaking repo on GitHub failure", async () => {
  const req1 = new Request("https://example.test/v1/learning-notes", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ content: "# Test\nBody" }),
  });
  const unconfigured = await createCloudLearningNote(req1, {});
  assert.equal(unconfigured.status, 503);

  const logs = [];
  const origError = console.error;
  console.error = (...args) => logs.push(args.join(" "));
  try {
    const req2 = new Request("https://example.test/v1/learning-notes", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ content: "# Sensitive Title\nBody" }),
    });
    const failed = await createCloudLearningNote(
      req2,
      {
        LEARNING_SOURCE_REPO: "example-owner/private-repo-name",
        LEARNING_SOURCE_TOKEN: "ghp_secret_value",
      },
      {
        fetch: async () => new Response("forbidden", { status: 403 }),
      },
    );
    assert.equal(failed.status, 502);
  } finally {
    console.error = origError;
  }
  assert.equal(logs.length, 1);
  assert.match(logs[0], /ai_radio_learning_note_failed/);
  assert.doesNotMatch(logs[0], /private-repo-name|ghp_secret_value|Sensitive Title/);
});
