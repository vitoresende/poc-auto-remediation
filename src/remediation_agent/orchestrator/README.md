# End-to-End Auto-Remediation Orchestrator (Package 5)

## Executive Summary

**What it does:**  
Wires all PoC components into a production-style FastAPI service and CLI runner that automatically converts incoming **Sentry errors** into reviewed-ready **GitHub Pull Requests**:

`Sentry Webhook -> HMAC-SHA256 Check -> Package 2 US PII Sanitizer -> Package 4.2 GitHub Context -> Package 4.1 Gemini Structured Agent -> Package 3 AST Check + Branch + PR -> Metrics Audit Log`

**Key Operational Features:**
1. **Multi-Format Sentry Ingestion (`webhook_parser.py`):** Supports `error.created`, `event_alert` (`triggered`), `issue.created` (with automatic latest-event fetch via Sentry REST API when `SENTRY_AUTH_TOKEN` is configured), and direct raw JSON payloads.
2. **Webhook Security & Non-Blocking Delivery (`server.py`):** Verifies `Sentry-Hook-Signature` (HMAC-SHA256) when `SENTRY_WEBHOOK_SECRET` is configured and responds immediately with `HTTP 202 Accepted` (async `BackgroundTasks`) so Sentry webhooks never time out.
3. **Deduplication Guard (`pipeline.py`):** Prevents duplicate branches/PRs when Sentry emits rapid bursts of errors for the same `issue_id`.
4. **End-to-End Telemetry (`GET /api/remediation/metrics`):** Tracks stage latencies (`sanitization_ms`, `agent_ms`, `delivery_ms`, `total_ms`), PII masks applied, breadcrumb reduction, Gemini token usage, and estimated USD cost.

---

## 1. Endpoints Exposed

The orchestrator router is mounted **both** on the standalone orchestrator server (`port 8001`) **and** on `dummy_app.main:app` (`port 8000`) so you only need **one local HTTPS tunnel** when testing with Sentry Cloud:

| Method & Path | Purpose |
| :--- | :--- |
| `POST /api/webhooks/sentry` | Sentry webhook receiver (`?sync=true` for inline response, `?dry_run=true` for preview, `?force=true` to bypass deduplication). |
| `POST /api/remediation/run` | Direct synchronous trigger accepting `{"event": {...}, "issue_id": "...", "dry_run": true}`. |
| `GET /api/remediation/runs` | Lists recent execution records with branch names, PR URLs, and timing breakdowns. |
| `GET /api/remediation/metrics` | Aggregated PoC KPIs (success rate, avg latencies, total PII masks, total tokens, estimated USD cost). |

---

## 2. Running the Integrated Dry Run CLI (Package 5.2)

### Dry Run Against All 4 Fixtures (No GitHub Mutations)
```bash
cd /home/vresende/Documents/vitoresende-dev/poc-auto-remediation
poetry run python -m remediation_agent.orchestrator.dry_run --all
```

### Live Run Opening a Real Pull Request on GitHub
```bash
poetry run python -m remediation_agent.orchestrator.dry_run \
  --fixture fixtures/sentry_discount_none_bug.json \
  --live \
  --issue-id SENTRY-LIVE-001
```

---

## 3. Running Live with Sentry Cloud Webhooks (Single Local Tunnel)

1. **Terminal 1 — Start the Server (Dummy App + Webhook Receiver on Port 8000):**
   ```bash
   poetry run uvicorn dummy_app.main:app --reload --reload-dir src --port 8000
   ```
2. **Terminal 2 — Open a Free Public HTTPS Tunnel:**
   ```bash
   ssh -R 80:localhost:8000 nokey@localhost.run
   ```
   *(Or `cloudflared tunnel --url http://localhost:8000`)*
3. **Configure Sentry Internal Integration:**
   - In Sentry: **Settings -> Developer Settings -> Custom Integrations -> Create New Integration -> Internal Integration**.
   - **Webhook URL:** `https://<your-tunnel-url>/api/webhooks/sentry`
   - **Permissions:** `Issue & Event: Read`
   - **Webhooks:** Check **`error`** (`error.created`) — recommended because it embeds the full stack trace directly. *(If you also check `issue`, set `SENTRY_AUTH_TOKEN` in `.env` so the orchestrator can fetch the latest event).*
   - Copy the **Client Secret** into `SENTRY_WEBHOOK_SECRET` in `.env` (optional, enables strict HMAC-SHA256 verification).
4. **Trigger a Real End-to-End PR:**
   Open `http://localhost:8000`, click any error scenario button, and watch the Sentry webhook arrive, get scrubbed, analyzed by Gemini, and open a Pull Request on GitHub automatically! Check progress anytime at `http://localhost:8000/api/remediation/runs` and `http://localhost:8000/api/remediation/metrics`.
