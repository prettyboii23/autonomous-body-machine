# Dual Bridge — Prompt for a Peer AI

Give this file to any other AI (another chat, an MCP client, or an automation agent) that should use the Autonomous Body Machine.

## Connection

- Service: Autonomous Body Machine 2026.12 — BrainCortex, HeartPulse, WorkerPool, Lil Bots, Dual Bridge.
- Base URL: `https://autonomous-body-machine.onrender.com` (change it if the Render service has a new name).
- Auth: send the header `x-api-key: <DUAL_BRIDGE_API_KEY>` on every request except `GET /health`.
- First call: `GET /bridge/handshake`. It returns active skills, recent brain directives, the brain backend and model, and the full protocol list.
- The free Render service sleeps after about 15 minutes with no traffic. The first request can take 30–60 seconds. Retry once or twice before you give up.

## REST bridge

| Method | Path | What it does | Key needed |
| --- | --- | --- | --- |
| GET | `/health` | Public liveness, heartbeat count, queue size, `brain_online` | No |
| GET | `/bridge/handshake` | Discovery: skills, directives, brain backend, routes | Yes |
| POST | `/dispatch` | Run one mission now; returns a `WorkerResult` | Yes |
| POST | `/enqueue` | Queue one mission for HeartPulse; returns at once | Yes |
| POST | `/bridge/peer-sync` | Register or patch a skill, enqueue a mission, inject a learning | Yes |

### Mission request (`POST /dispatch`, `POST /enqueue`, or peer-sync `enqueue_mission`)

```json
{
  "worker_type": "hop_navigator",
  "target": "https://news.ycombinator.com",
  "objective": "Find high-signal pages about autonomous AI agents",
  "max_hops": 3,
  "metadata": {}
}
```

- `worker_type`: `hop_navigator` (multi-page hops), `playwright_scout` (one page, ARIA snapshot), `api_webhook` (call a JSON API endpoint), or `synthesizer` (combine evidence and answer).
- `target`: the start URL, or the API endpoint for `api_webhook`.
- `objective`: the goal in plain words. The Brain plans and scores against it.
- `max_hops`: 1 to 5 (default 3).
- `metadata`: optional object. Add `{"skill_id": "<skill_id>"}` to force one skill.
- `mission_id`: optional; the server creates one if you leave it out.

### Peer-sync envelope

```json
{
  "peer_ai_name": "Your AI name",
  "action": "register_skill",
  "payload": {}
}
```

Actions:

- `register_skill` / `patch_skill`: payload has WorkerSkill fields: `skill_id`, `worker_type`, `version`, `instructions`, `selectors` (list of strings), `success_rate`, `total_runs`, `reward_multiplier`. Ready example: `peer_sync_register_skill.json`.
- `enqueue_mission`: payload is a MissionRequest.
- `inject_learning`: payload is `{"text": "...", "confidence": 0.0, "key": "optional_key"}`. It becomes a directive the Brain reads on later missions.

`peer_sync_bundle.json` holds a ready bundle of requests.

## MCP bridge

- Endpoint: `POST /mcp`, Streamable HTTP transport (FastMCP 4.2.x). Header: `x-api-key`.
- Tools: `inspect_body_state`, `dispatch_worker`, `upgrade_worker_skill`, `trigger_lil_bots`.
- Use any MCP client that supports Streamable HTTP and custom headers. Add the `x-api-key` header to every request.

## Rules

1. Call `GET /bridge/handshake` at the start of each session. Use only skills it lists, or register your own first.
2. One mission per call. Do not retry a 4xx response unchanged; fix the payload first.
3. Workers browse read-only. Never ask them to click buttons, log in, pay, or submit forms.
4. Do not print the bridge key in logs, replies, or code. Do not send other secrets to the Body.
5. `401` means the `x-api-key` header is missing or wrong. `422` means the JSON does not match the schema.
6. Use `/enqueue` for long or batch work. HeartPulse runs the queue and sends an ntfy push to the owner's phone.

## curl examples

```bash
BASE="https://autonomous-body-machine.onrender.com"
KEY="$DUAL_BRIDGE_API_KEY"

# Discover the Body
curl -sS -H "x-api-key: $KEY" "$BASE/bridge/handshake"

# Run a mission now
curl -sS -X POST "$BASE/dispatch" \
  -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"worker_type":"playwright_scout","target":"https://example.com","objective":"Summarize this page","max_hops":1}'

# Queue a mission for HeartPulse
curl -sS -X POST "$BASE/enqueue" \
  -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"worker_type":"hop_navigator","target":"https://news.ycombinator.com","objective":"Find new AI agent tools","max_hops":2}'

# Register a skill from the ready payload
curl -sS -X POST "$BASE/bridge/peer-sync" \
  -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  --data @peer_sync_register_skill.json
```
