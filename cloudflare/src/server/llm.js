// OpenAI-compatible chat client (same gateway, models, prices and retry rules as invoice_intake/adapters/llm.py).

// USD per 1M tokens (input, output). null = price not published.
const PRICES = {
  "openai/gpt-6-luna": [0.20, 0.80],
  "anthropic/claude-haiku-5.5": [0.20, 1.00],
  "zhipu/glm-5.3-flash": [0.30, 1.00],
  "minimax/minimax-m3": [0.60, 1.80],
  "moonshot/kimi-k2.7-code": [1.00, 2.00],
  "deepseek/deepseek-v4.1-flash": null,
};

export class LLMError extends Error {
  constructor(message) { super(message); this.name = "LLMError"; }
}

export function costUsd(model, tokensIn, tokensOut) {
  const price = PRICES[model];
  return price ? (tokensIn * price[0] + tokensOut * price[1]) / 1_000_000 : null;
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Error text from the AI service is saved and shown in the app: never let the key (or part of it) through. */
export function scrubSecrets(text, key) {
  let out = String(text);
  if (key) out = out.split(key).join("[hidden]");
  return out
    .replace(/Bearer\s+\S+/gi, "Bearer [hidden]")
    .replace(/\b(sk|pk|rk|key|tok)[-_][A-Za-z0-9._*\-]{3,}/gi, "[hidden]");
}

/** Returns chat(model, messages) -> {content, usage}. */
export function makeChat(env) {
  const base = String(env.LLM_BASE_URL || "").replace(/\/+$/, "");
  const attempts = Number(env.LLM_MAX_ATTEMPTS || 4);
  const timeoutMs = Number(env.LLM_TIMEOUT_S || 120) * 1000;
  return async function chat(model, messages, maxTokens = 8000) {
    try {
      return await attemptChat(model, messages, maxTokens);
    } catch (e) {
      if (e instanceof LLMError) e.message = scrubSecrets(e.message, env.LLM_API_KEY);
      throw e;
    }
  };
  async function attemptChat(model, messages, maxTokens) {
    if (!env.LLM_API_KEY) throw new LLMError("the AI key is not set");
    if (!base) throw new LLMError("the AI provider address (LLM_BASE_URL) is not set");
    const body = JSON.stringify({ model, messages, temperature: 0, max_tokens: maxTokens });
    let lastError = "";
    for (let attempt = 1; attempt <= attempts; attempt++) {
      const started = Date.now();
      try {
        const resp = await fetch(`${base}/chat/completions`, {
          method: "POST", body, signal: AbortSignal.timeout(timeoutMs),
          headers: { Authorization: `Bearer ${env.LLM_API_KEY}`, "Content-Type": "application/json" },
        });
        const latency = (Date.now() - started) / 1000;
        if (resp.status === 200) {
          const data = await resp.json();
          if (data.error) throw new LLMError(`provider error: ${String(JSON.stringify(data.error)).slice(0, 200)}`);
          const content = data.choices?.[0]?.message?.content || "";
          if (!content.trim()) throw new LLMError("empty completion");
          const usage = data.usage || {};
          const tokensIn = Number(usage.prompt_tokens || 0), tokensOut = Number(usage.completion_tokens || 0);
          return {
            content,
            usage: { model, tokens_in: tokensIn, tokens_out: tokensOut, latency_s: Math.round(latency * 100) / 100,
              usd: costUsd(model, tokensIn, tokensOut), attempts: attempt },
          };
        }
        const text = (await resp.text()).slice(0, 200);
        if (resp.status === 402) throw new LLMError(`402 payment required for ${model} (AI account budget)`);
        lastError = `HTTP ${resp.status}: ${text}`;
        if (![408, 409, 425, 429].includes(resp.status) && resp.status < 500) throw new LLMError(lastError);
      } catch (e) {
        if (e instanceof LLMError && (e.message.includes("402") || e.message.startsWith("HTTP 4"))) throw e;
        lastError = e instanceof LLMError ? e.message : `${e.name}: ${e.message}`;
      }
      if (attempt < attempts) await sleep(Math.min(20000, 2000 * 2 ** (attempt - 1)) + Math.random() * 1500);
    }
    throw new LLMError(`${model}: gave up after ${attempts} attempts (${lastError})`);
  }
}
