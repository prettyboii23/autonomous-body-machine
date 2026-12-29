# Cloudflare keepalive (optional backup)

The GitHub Actions workflow already pings `/health` every 10 minutes once its two secrets exist. Add this free Worker as a second, independent keepalive: GitHub can delay cron runs, and it pauses scheduled workflows after 60 days with no repo activity.

The Worker sends `GET /health` every 10 minutes. It needs no API key (`/health` is public). Opening the Worker URL in a browser runs one ping and shows the JSON result.

## Option A: Cloudflare dashboard (phone-friendly)

1. Open https://dash.cloudflare.com, sign in, then go to **Workers & Pages** → **Create** → **Create Worker**.
2. Name it `abm-keepalive`, then **Deploy**.
3. Tap **Edit code**, delete the sample code, paste the full content of `keepalive_worker.js`, then **Deploy**.
4. Open **Settings** → **Variables and Secrets** → add a plain text variable: `BODY_URL` = `https://autonomous-body-machine.onrender.com` (no trailing slash). Save.
5. Open **Settings** → **Triggers** → **Cron Triggers** → **Add Cron Trigger** → enter `*/10 * * * *` → Add.
6. Open the Worker URL (for example `https://abm-keepalive.<your-subdomain>.workers.dev`). It should show `"ok": true` and the `/health` JSON.

## Option B: Wrangler CLI

```bash
cd cloudflare
npx wrangler deploy
```

Edit `BODY_URL` in `wrangler.toml` first if your Render URL is not `https://autonomous-body-machine.onrender.com`.

Note: Cloudflare cron triggers can take a few minutes to become active. Check the Worker URL again later, or look at Render → Logs for `/health` requests.
