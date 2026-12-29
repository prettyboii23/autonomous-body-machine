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

## 6. iPhone Shortcut (one tap from the Home Screen)

Send a mission straight from your Home Screen and see the result.

1. Open **Shortcuts** → tap **+** → **Add Action** → search **Get Contents of URL**.
2. URL: `https://autonomous-body-machine.onrender.com/dispatch`
3. Expand the action: Method **POST**. Add header `x-api-key` with your `DUAL_BRIDGE_API_KEY`.
4. Request Body: **JSON**. Add these fields:
   - `worker_type` = `playwright_scout` (Text)
   - `target` = `https://example.com` (Text)
   - `objective` = `Summarize this page` (Text)
   - `max_hops` = `1` (Number)
5. Add the action **Show Result**. It shows the JSON `WorkerResult`.
6. Name the shortcut `Dispatch Body Worker`. Open it → share icon → **Add to Home Screen**.

The first call after 15 quiet minutes can take up to 60 seconds while Render wakes. For background work, change the URL to `/enqueue`: HeartPulse runs the mission within about 2 minutes and sends an ntfy push.

**Phone alerts (free):** install the **ntfy** app, tap `+`, enter your `NTFY_TOPIC`, tap **Subscribe**, and allow notifications. Keep the topic name private.

## 7. Connect another AI (peer AI / MCP)

Give [docs/other_ai_dual_bridge_prompt.md](docs/other_ai_dual_bridge_prompt.md) to another AI. It has the full contract, rules, and `curl` examples.

- REST: `GET /bridge/handshake` (discovery), `POST /dispatch` (run now), `POST /enqueue` (queue), `POST /bridge/peer-sync` (skills, learnings, missions). Header `x-api-key` on all except `/health`.
- MCP: `POST /mcp` (Streamable HTTP) with header `x-api-key`. Tools: `inspect_body_state`, `dispatch_worker`, `upgrade_worker_skill`, `trigger_lil_bots`.
- Ready payloads: [peer_sync_register_skill.json](peer_sync_register_skill.json) and [peer_sync_bundle.json](peer_sync_bundle.json).
- Interactive API docs: https://autonomous-body-machine.onrender.com/docs

## 8. Optional: second keepalive with Cloudflare

GitHub Actions can delay cron runs, and it pauses scheduled workflows after 60 days with no repo activity. A free Cloudflare Worker cron pings `/health` every 10 minutes on its own. Files: [cloudflare/keepalive_worker.js](cloudflare/keepalive_worker.js), [cloudflare/wrangler.toml](cloudflare/wrangler.toml). Steps: [cloudflare/README.md](cloudflare/README.md).

## 9. Make memory last (persistent database)

Render Free deletes `/app/body_memory.db` on every deploy and restart. Run history, learned skills, and directives reset. Three ways to keep the file:

- **Free: Turso (hosted SQLite) or another hosted database.** Needs a small code change in `body_machine/memory.py` to read and write the remote database, plus a database URL and token in Render's Environment. Turso has a free tier: https://turso.tech.
- **Free: Oracle Cloud Always Free VM.** Run the same Dockerfile on a VM with a disk mounted at `/app`. It never sleeps and keeps the file. The setup is longer.
- **Paid: Render disk.** Render Free cannot attach a disk. On a paid instance, add a disk mounted at `/app` and keep `BODY_DB_PATH=/app/body_memory.db`.

Not set up yet: pick one option before the Body stores data you care about.

## 10. Runbook

- **Rotate the bridge key:** change `DUAL_BRIDGE_API_KEY` in Render → Environment → **Save Changes**. Update the `DUAL_BRIDGE_API_KEY` GitHub Actions secret and the Shortcut header. The old key stops working at once.
- **Check health:** GET https://autonomous-body-machine.onrender.com/health → `"status":"alive"`, `"brain_online":true`, and `beats` grows every minute.
- **See the whole protocol:** GET `/bridge/handshake` with the `x-api-key` header, or open `/docs`.
- **Redeploy:** push to `main`; Render deploys on its own. If the Blueprint page shows an old sync, tap **Manual sync**.
- **Logs:** Render → your service → Logs. If `DUAL_BRIDGE_API_KEY` is missing at boot, the app prints a temporary key there; set the real value in Environment.
- **Backups:** Render Free has no disk, so there is nothing to back up yet. After section 9, copy or export the database from its new home.

## Notes

- Render Free sleeps after about 15 minutes without traffic (the cron wakes it). Its disk is temporary, so `body_memory.db` resets on restart or deploy.
- All endpoints except `/health` need the `x-api-key` header. REST: `/bridge/handshake`, `/dispatch`, `/enqueue`, `/bridge/peer-sync`. MCP: `/mcp`.
