# Autonomous Body Machine

Free 24/7 agent body: Brain (Gemini or OpenRouter), HeartPulse pacemaker, WorkerPool with self-healing Playwright skills, Lil Bots, and a Dual Bridge (REST + MCP at `/mcp`).

Live example: https://autonomous-body-machine.onrender.com/health — change the service name below if yours differs.

## 1. Deploy on Render (iPhone)

1. Open https://render.com/deploy?repo=https://github.com/prettyboii23/autonomous-body-machine in Safari. Sign in with GitHub.
2. Blueprint name: `autonomous-body-machine`. Branch: `main`. Leave Blueprint Path empty. Tap **Apply**.
3. Enter the two values below when Render asks. Wait a few minutes for the first build (it installs headless Chromium) until the service shows **Live**.

After new pushes, Render deploys on its own. If the Blueprint page still shows an old sync, tap **Manual sync**.

## 2. Required secrets (Render)

- `DUAL_BRIDGE_API_KEY`: your own long key, letters and numbers only, 32+ characters. Keep it for GitHub and API calls.
- `NTFY_TOPIC`: a private topic name, for example `body-` plus 10 random letters and numbers. In the free ntfy app: tap `+`, enter the topic, tap **Subscribe**, and allow notifications. Keep it to yourself.

No AI key? The Body still runs on built-in offline rules.

## 3. Free AI with OpenRouter (no bank account, no card)

1. Open https://openrouter.ai/settings/keys and sign in with Google or GitHub.
2. Tap **Create key** and copy it (`sk-or-...`). Keep it private.
3. In Render, open your service → **Environment** → add `OPENROUTER_API_KEY` = your key → **Save Changes**.
4. The service restarts and uses `openrouter/free`, which picks a free model. Optional: add `LLM_MODEL` (for example `google/gemma-4-31b-it:free`) to pin one from https://openrouter.ai/models.

Free models have daily request limits. The Body makes only a few calls a day. If the AI fails 3 times, it pauses for 60 seconds and uses built-in rules. A `GEMINI_API_KEY` (free AI Studio key) also works if you have one.

## 4. GitHub Actions secrets

Open https://github.com/prettyboii23/autonomous-body-machine/settings/secrets/actions and add:

- `BRIDGE_URL` = `https://autonomous-body-machine.onrender.com` (no trailing slash)
- `DUAL_BRIDGE_API_KEY` = the same bridge key as in Render

The workflow pings `/health` every 10 minutes to keep Render Free awake, and enqueues a Hop mission every 6 hours. Until both secrets exist, scheduled runs skip cleanly.

## 5. Quick test

1. **Health:** open https://autonomous-body-machine.onrender.com/health. Wait up to a minute for the free service to wake. Look for `"status":"alive"`. `brain_online` is `true` with OpenRouter or Gemini, and `false` with offline rules.
2. **Run a mission:** GitHub → **Actions** → **Playwright Hops Cron** → **Run workflow** (use the GitHub Mobile app or Safari). Set `mode` = `dispatch`, `max_hops` = `1`, then run it. The log shows `HTTP 200` and the worker result. With `mode` = `enqueue`, HeartPulse runs it within about 2 minutes and sends an ntfy push.
3. **Register a skill (optional):** POST [peer_sync_register_skill.json](peer_sync_register_skill.json) to `/bridge/peer-sync` with the header `x-api-key: <DUAL_BRIDGE_API_KEY>`. Look for `"status":"skill_saved"`.

## Notes

- Render Free sleeps after about 15 minutes without traffic (the cron wakes it). Its disk is temporary, so `body_memory.db` resets on restart or deploy.
- All endpoints except `/health` need the `x-api-key` header. REST: `/bridge/handshake`, `/dispatch`, `/enqueue`, `/bridge/peer-sync`. MCP: `/mcp`.
