# PoC Auto-Remediation Agent (Sentry -> GitHub)

## Executive Summary

**What this PoC does:**  
Automates the triage, **deterministic US PII sanitization (No-LLM)**, and autonomous code remediation of production exceptions captured by **Sentry**, opening Pull Requests on **GitHub** containing a Root Cause Analysis (RCA), code fix, and unit tests without ever exposing sensitive user data or secrets to external LLMs.

**Sanitization Algorithms Used ([Package 2 — `src/remediation_agent/sanitizer`](src/remediation_agent/sanitizer/README.md)):**
- **Recursive Key-Name Denylist & Substring Scrubbing ($O(1)$ Lookup):** Redacts sensitive keys in dictionaries, stack frame local variables (`frame.vars`), and HTTP header tuples (`[[k, v]]`) driven by [`sensitive_fields_config.json`](src/remediation_agent/sanitizer/sensitive_fields_config.json) (Sentry Relay / OWASP pattern).
- **Quoted Key-Value Literal Scrubbing:** Automatically masks `"key": "value"` literals inside stack trace `pre_context` / `post_context` source lines.
- **ISO/IEC 7812-1 Luhn Algorithm (Mod-10 Checksum):** Mathematically validates 13–19 digit Credit/Debit Card PANs (Visa, Mastercard, Amex, Discover).
- **NACHA / ABA Routing Transit Checksum:** Validates 9-digit US bank routing numbers via the official Federal Reserve weighted modulo-10 formula ($3(d_1+d_4+d_7)+7(d_2+d_5+d_8)+1(d_3+d_6+d_9) \equiv 0 \pmod{10}$).
- **Compiled Deterministic Regexes (US Gov & RFC Standards):** Enforces SSA rules for `US_SSN`, IRS rules for `US_ITIN` and `EIN`, NANP US phone format, US Street Address / `ZIP+4`, RFC 5322/7519 for Emails/JWTs, Cloud Keys (`AKIA...`), and Database Connection URIs.
- **Run-Length Breadcrumb Deduplication & Sliding Window Truncation:** Collapses repetitive polling/loop breadcrumbs and truncates to the last `max_breadcrumbs` entries while keeping stack trace code lines (`filename`, `function`, `lineno`, `context_line`) 100% intact.

---

## 1. Architecture Flow

```mermaid
flowchart LR
    A["1. Sentry Alert / API Fetch"] --> B["2. Deterministic US PII Sanitizer (No-LLM)"]
    B --> C["3. Orchestrator Agent & LLM Engine"]
    C <--> D["4. Repo Context Retrieval (GitHub API)"]
    C --> E["5. GitHub Delivery Engine (AST Check + Branch)"]
    E --> F["6. Automated Pull Request + GitHub Actions CI"]
```

---

## 2. Monorepo Structure

```text
poc-auto-remediation/
├── .github/
│   └── workflows/
│       └── ci.yml                  # GitHub Actions CI (Ruff Lint + Pytest on Push & PRs)
├── docs/
│   ├── ARCHITECTURE_AND_WBS.md     # Full Architecture Specification & 5-Package WBS
│   └── SETUP_AND_RUNBOOK.md        # Step-by-step Setup, Configuration & Execution Guide
├── terraform/                      # GCP & Firebase IaC (APIs, Artifact Registry, Cloud Secret, IAM, Cloud Build)
│   ├── README.md                   # Complete Terraform + Cloud Build + Firebase Deploy Guide
│   ├── versions.tf                 # Terraform & Google provider versions
│   ├── variables.tf                # Configurable project_id, region, service & trigger flags
│   ├── main.tf                     # Required APIs, Artifact Registry repo & single Cloud Secret
│   ├── iam.tf                      # Least-privilege Cloud Run Runtime & Cloud Build Builder SAs
│   ├── cloudbuild.tf               # Optional GitHub -> Cloud Build push trigger
│   ├── outputs.tf                  # Outputs & ready-to-run deploy commands
│   └── terraform.tfvars.example    # Template variables file
├── Dockerfile                      # Non-root Python 3.12 + Poetry Cloud Run container
├── cloudbuild.yaml                 # Build -> Artifact Registry Push -> Cloud Run Deploy (/secrets/.env)
├── firebase.json                   # Firebase Hosting rewrite (`**` -> Cloud Run)
├── .firebaserc                     # Firebase project binding
├── fixtures/                       # Real Sentry JSON event payloads with US PII (Package 1.3)
│   ├── sentry_discount_none_bug.json
│   ├── sentry_zero_division_installments.json
│   ├── sentry_type_mismatch_billing.json
│   ├── sentry_breadcrumb_flood_settlement.json
│   └── captured/                   # Timestamped event captures (git-ignored)
├── src/
│   ├── dummy_app/                  # Package 1.2 & 1.3: Target FastAPI app with US PII & bugs
│   │   ├── config.py               # Environment-driven runtime configuration (.env support)
│   │   ├── sentry_setup.py         # Sentry SDK initialization + before_send fixture persistence
│   │   ├── main.py                 # FastAPI endpoints & Sentry scope enrichment
│   │   ├── ui.py                   # Interactive Web Dashboard (Raw PII vs. Sanitized toggle)
│   │   └── services/
│   │       ├── checkout_service.py # Scenarios 1 (NoneType Subscript) & 2 (ZeroDivisionError)
│   │       └── auth_billing_service.py # Scenarios 3 (TypeError float+str) & 4 (Call Stack + 35 Breadcrumbs)
│   └── remediation_agent/
│       ├── sanitizer/              # Package 2: Deterministic US PII Sanitizer (Zero-LLM)
│       │   ├── README.md           # Sanitizer Architecture, Algorithms & Customization Guide
│       │   ├── sensitive_fields_config.json # Declarative US PII fields & regex configuration
│       │   ├── __init__.py
│       │   └── pii_sanitizer.py    # sanitize_sentry_event(), sanitize_payload(), sanitize_text()
│       ├── github/                 # Package 3: GitHub Delivery & Context Retrieval Engine
│       │   ├── README.md           # GitHub Client Architecture & Usage Guide
│       │   ├── __init__.py
│       │   ├── models.py           # Config, snapshots, context windows & PR request/result models
│       │   ├── validator.py        # Fail-fast local Python AST & JSON syntax validation
│       │   └── client.py           # GitHub REST API v3 client (read context, branch, commit, PR)
│       ├── agent/                  # Package 4: Gemini Resolution Agent & Context Retrieval
│       │   ├── README.md           # Agent Architecture, Structured Output & Evaluation Guide
│       │   ├── __init__.py
│       │   ├── models.py           # AgentConfig & Pydantic schemas (RemediationPlan, CodePatch)
│       │   ├── context_retriever.py # Stack frame path resolution & bounded 50-100 line windows
│       │   ├── prompt_builder.py   # Token-efficient RCA/Patch prompt from sanitized events
│       │   ├── patch_applier.py    # Deterministic search-and-replace applier + AST gate
│       │   └── resolver.py         # GeminiRemediationAgent (google-genai SDK)
│       └── orchestrator/           # Package 5: End-to-End Webhook Service, CLI Dry Run & Metrics
│           ├── README.md           # Orchestrator, Webhook Setup & Metrics Guide
│           ├── __init__.py
│           ├── models.py           # OrchestratorConfig, RunRecord & MetricsSummary
│           ├── webhook_parser.py   # HMAC-SHA256 signature verification & Sentry envelope parser
│           ├── pipeline.py         # Thread-safe E2E orchestrator with deduplication & telemetry
│           ├── server.py           # FastAPI `/api/webhooks/sentry` & `/api/remediation/*` routes
│           └── dry_run.py          # Integrated CLI evaluation & Markdown report generator
├── tests/
│   ├── test_dummy_app.py           # Automated test suite for Dummy App & fixture generation
│   ├── test_pii_sanitizer.py       # Package 2.3 Redaction Suite (asserts 0% PII survival)
│   ├── test_github_client.py       # Package 3.2 GitHub Client & AST Validator tests (mocked API)
│   ├── test_remediation_agent.py   # Package 4.3 Context Retrieval, PII Guardrail & Gemini Agent tests
│   └── test_orchestrator.py        # Package 5 E2E Webhook, HMAC, Deduplication & Metrics tests
└── pyproject.toml                  # Poetry configuration, dependencies & tool settings
```

---

## 3. Quick Start

### 3.1. Install Dependencies
```bash
cd poc-auto-remediation
poetry install
```

### 3.2. Start the Dummy App & Sanitizer Inspector
Configure your `SENTRY_DSN` in `.env` (copied from `.env.copy`), then run:
```bash
poetry run uvicorn dummy_app.main:app --reload --reload-dir src --port 8000
```

Open **`http://localhost:8000`** in your browser:
1. Click any of the **4 Error Scenario buttons** (or click **"⚡ Trigger All Scenarios"**) to send the exception with US PII to Sentry and save the local JSON fixture in `fixtures/`.
2. Use the **`🔴 Raw (Unsanitized PII)`** and **`🟢 Sanitized for LLM (Package 2)`** toggle buttons in the inspector panel to compare the raw Sentry event against the deterministically masked payload ready for the LLM.

### 3.3. Using the Package 2 Sanitizer Function in Code
Whenever an error event is fetched from the Sentry API or received via Webhook, pass the dictionary directly to `sanitize_sentry_event` before calling the LLM:
```python
from remediation_agent.sanitizer import sanitize_sentry_event

sanitized_event = sanitize_sentry_event(raw_sentry_event, max_breadcrumbs=10)
```

### 3.4. Run Linter & Automated Tests
```bash
poetry run ruff check .
poetry run pytest -v
```

---

## 4. Programmed Error & US PII Scenarios (Package 1.2 & 1.3)

| # | Endpoint | Exception | Target File / Function | Injected US PII & Secrets | PoC Validation Goal |
|---|----------|-----------|------------------------|---------------------------|---------------------|
| **1** | `POST /api/scenarios/discount-bug` | `TypeError: 'NoneType' object is not subscriptable` | `src/dummy_app/services/checkout_service.py` (`apply_promotional_discount`) | SSN, ITIN, US Driver's License, DOB, US Address, ZIP+4, NANP Phone, Visa PAN, CVV, Expiry, IPv4, MAC, Device ID | Validate null-safe dictionary handling (`.get()`) and consumer CCPA/PCI scrubbing in `frame.vars`. |
| **2** | `POST /api/scenarios/zero-division` | `ZeroDivisionError: float division by zero` | `src/dummy_app/services/checkout_service.py` (`calculate_installment_plan`) | SSN, EIN (Tax ID), US Passport, ABA Routing Number, US Bank Account, IBAN, SWIFT/BIC, Mastercard PAN, IPv6, JWT | Validate mathematical guard (`installments <= 0`) and NACHA/ACH banking redaction. |
| **3** | `POST /api/scenarios/type-mismatch` | `TypeError: unsupported operand type(s) for +: 'float' and 'str'` | `src/dummy_app/services/auth_billing_service.py` (`process_recurring_charge`) | Plaintext `password`, `api_secret_key`, AWS Key, Postgres DB URI, Session Cookie, Bearer JWT, Amex 15-digit PAN, 4-digit CID, SSN, DOB | Validate type casting (`float()`) and strict SOC2 credential scrubbing. |
| **4** | `POST /api/scenarios/breadcrumb-flood` | `AttributeError: 'NoneType' object has no attribute 'upper'` | `src/dummy_app/services/auth_billing_service.py` (`reconcile_settlement_batch` $\rightarrow$ `_audit_customer_entries` $\rightarrow$ `_extract_primary_transaction`) | 35 noisy Fedwire polling breadcrumbs + SSN, ITIN, EIN, ABA Routing, Bank Account, Visa PAN, NANP Phone, JWT | Validate breadcrumb deduplication/truncation (Package 2) and multi-frame Context Retrieval (Package 4.2). |

---

## 5. Detailed Documentation

- **[Sanitizer Architecture, Algorithms & Customization Guide](src/remediation_agent/sanitizer/README.md)**: Deep dive into the Package 2 deterministic PII scrubber and how to edit [`sensitive_fields_config.json`](src/remediation_agent/sanitizer/sensitive_fields_config.json).
- **[GitHub Delivery & Context Retrieval Engine Guide](src/remediation_agent/github/README.md)**: Package 3 documentation for reading bounded code windows, AST validation, and opening traceable PRs.
- **[Gemini Auto-Remediation Agent Guide](src/remediation_agent/agent/README.md)**: Package 4 documentation covering structured output schemas, context retrieval, and running dry-run evaluations.
- **[End-to-End Orchestrator & Webhook Guide](src/remediation_agent/orchestrator/README.md)**: Package 5 documentation for Sentry HMAC webhooks, single-tunnel local execution, CLI dry runs, and PoC metrics.
- **[Terraform, Cloud Build & Firebase Deploy Guide](terraform/README.md)**: Infrastructure-as-Code provisioning for GCP APIs, Artifact Registry, single Cloud Secret (`/secrets/.env`), IAM, Cloud Run, and Firebase Hosting.
- **[Architecture & Work Breakdown Structure (WBS)](docs/ARCHITECTURE_AND_WBS.md)**: Full specification of all components and the 5 work packages adapted for **Sentry -> GitHub**.
- **[Step-by-Step Setup & Operational Runbook](docs/SETUP_AND_RUNBOOK.md)**: Complete instructions on how to configure GitHub, Sentry Sandbox, Local Webhook Tunnels, and execute every stage of the PoC.
