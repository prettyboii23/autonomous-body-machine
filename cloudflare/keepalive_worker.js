// Free keepalive for the Autonomous Body Machine on Render Free.
// A cron trigger runs scheduled() every 10 minutes and calls GET /health.
// Set BODY_URL in the Worker settings (or in wrangler.toml) if your URL differs.

async function pingBody(env) {
  const base = String(env.BODY_URL || "").trim().replace(/\/+$/, "");
  if (!base) {
    return { ok: false, error: "BODY_URL is not set" };
  }
  const started = Date.now();
  try {
    const res = await fetch(`${base}/health`, {
      headers: { "user-agent": "abm-keepalive/1.0", "cache-control": "no-store" },
    });
    const text = await res.text();
    return {
      ok: res.ok,
      status: res.status,
      ms: Date.now() - started,
      body: text.slice(0, 200),
      checked_at: new Date().toISOString(),
    };
  } catch (err) {
    return {
      ok: false,
      error: String(err),
      ms: Date.now() - started,
      checked_at: new Date().toISOString(),
    };
  }
}

export default {
  async scheduled(_controller, env, ctx) {
    ctx.waitUntil(pingBody(env));
  },
  async fetch(_request, env) {
    const result = await pingBody(env);
    return new Response(JSON.stringify(result, null, 2), {
      status: result.ok ? 200 : 502,
      headers: {
        "content-type": "application/json; charset=utf-8",
        "cache-control": "no-store",
      },
    });
  },
};
