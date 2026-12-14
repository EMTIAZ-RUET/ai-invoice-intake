// The AI key must never reach saved error messages (they are shown in the app).
import test from "node:test";
import assert from "node:assert/strict";
import { makeChat, scrubSecrets } from "../src/server/llm.js";

test("key echoed by the AI service is masked", async () => {
  const key = "abcSECRETvalue123";
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(`{"error":"invalid key ${key} (sk-ab...x9Zq)"}`, { status: 401 });
  try {
    await assert.rejects(makeChat({ LLM_API_KEY: key, LLM_BASE_URL: "https://ai.example/v1", LLM_MAX_ATTEMPTS: "1" })("m", []), (e) => {
      assert.ok(!e.message.includes("SECRET") && !e.message.includes("sk-ab"), e.message);
      assert.ok(e.message.includes("401"));
      return true;
    });
  } finally { globalThis.fetch = realFetch; }
});

test("normal text untouched", () => {
  assert.equal(scrubSecrets("HTTP 500: upstream timeout", ""), "HTTP 500: upstream timeout");
});
