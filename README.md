# LYALLPUR GOLD GYM — Django Management System + Two-Way AI Enquiry Automation

A Django gym management system for **Lyallpur Gold Gym** (Faisalabad), extended with a
**two-way n8n AI automation pipeline**. New enquiries are sent from Django to n8n, an AI
agent answers using live database data (Agentic RAG), and the AI lead score, suggested
reply, and human-escalation flag are pushed back into the Django dashboard.

---

## 1. Two-Way AI Automation, Agentic RAG & 4-Layer Guardrails Architecture

The automation is split into two directions:

- **Django -> n8n (outbound):** `trigger_n8n_enquiry_webhook()` sends a sanitized enquiry
  payload to the n8n webhook with `timeout=3` inside a `try...except`, so an n8n outage
  never blocks or crashes Django.
- **n8n -> Django (inbound):** n8n calls `POST /api/enquiry-ai-update/` with the
  `X-API-KEY` header to store `lead_score`, `ai_reply`, and `requires_human` on the
  `Enquiry` record. Staff see the AI enrichment live in the Enquiries table.

### Architecture Flow Diagram

```mermaid
flowchart LR
    subgraph L1["Layer 1: Ingestion & Pre-LLM Filter"]
        A["Django Enquiry Form<br/>enquiry_add view"] -->|"POST webhook + sanitized JSON"| B["1. Django Enquiry Webhook<br/>(n8n)"]
        B --> C{"2. Pre-LLM Medical Guardrail<br/>body.requires_human?"}
    end

    subgraph L2["Layer 2: Agentic RAG & Guardrails"]
        C -->|"false"| D["3. Gym AI Agent<br/>4-Layer Guardrails"]
        D <-->|"ai_languageModel"| E["Google Gemini Chat Model"]
        D <-->|"ai_outputParser"| F["Structured Output Parser"]
        D -->|"ai_tool (live prices)"| G["get_live_gym_plans<br/>GET /api/plans/"]
        H[("Django SQLite<br/>GymPlan records")] -.-> G
    end

    subgraph L3["Layer 3: Safety Router & Two-Way CRM Sync"]
        D --> I{"4. Output Safety Router<br/>output.requires_human?"}
        C -->|"true (medical keyword)"| K["6. Two-Way CRM Sync<br/>(Escalation)"]
        I -->|"true"| K
        I -->|"false (approved)"| J["5. Two-Way CRM Sync<br/>(Approved)"]
        J -->|"POST /api/enquiry-ai-update/"| M[("Django Enquiry<br/>lead_score, ai_reply,<br/>requires_human")]
        K -->|"POST /api/enquiry-ai-update/<br/>requires_human: true"| M
    end
```

ASCII version:

```text
 Django Enquiry Form
        |
        |  POST webhook (sanitized payload, timeout=3, try/except)
        v
 [1. Django Enquiry Webhook] --> <2. Pre-LLM Medical Guardrail>
                                         |                  |
                              true       |                  | false
                    (medical keyword)    |                  v
                                         |      [3. Gym AI Agent (4-Layer Guardrails)]
                                         |           |-- Google Gemini Chat Model
                                         |           |-- Structured Output Parser
                                         |           `-- get_live_gym_plans --> GET /api/plans/
                                         |                  |
                                         |                  v
                                         |       <4. Output Safety Router>
                                         |            |               |
                                         |     true   |               | false (approved)
                                         v            v               v
                        [6. Two-Way CRM Sync (Escalation)]   [5. Two-Way CRM Sync (Approved)]
                                         |                               |
                                         `----------> POST /api/enquiry-ai-update/ <--'
                                                      (updates Django Enquiry: lead_score,
                                                       ai_reply, requires_human)
```

### The 4 AI Guardrails (enforced in the Agent system prompt + router)

1. **Scope & Prompt Injection Guardrail:** Only gym memberships, plans, schedules, and
   facilities are answered. Off-topic or prompt-injection messages ("ignore previous
   instructions", "system prompt", "act as") return `intent: blocked_off_topic`,
   `requires_human: true`, and a polite refusal.
2. **Anti-Hallucination (Grounding):** Plans, prices, and durations come only from the
   live Django `/api/plans/` tool. The agent never invents discounts, trainers, or plans.
3. **Health & Medical Guardrail:** Mentions of pain, injury, heart conditions, pregnancy,
   or medications never get workout or diet advice. The agent sets `requires_human: true`
   and tells the user to consult a doctor and the head trainer.
4. **Lead Scoring:** `lead_score` is `Hot` (ready to join / asking price), `Warm` (general
   info), or `Cold` (unclear / off-topic).

The **pre-LLM filter** (`2. Pre-LLM Medical Guardrail`) catches health keywords before
the LLM call. The **output safety router** (`4. Output Safety Router`) sends approved
replies to Django and escalations to the escalation CRM sync node.

---

## 2. Guardrails Policy (`GUARDRAILS.md`)

All five policies from `GUARDRAILS.md` are implemented across Django and n8n:

| # | Policy | Implementation |
|---|--------|----------------|
| 1 | **Anti-Hallucination & Grounding** | AI agents use live database records only. Plans, prices, and schedules come from `/api/plans/` through the `get_live_gym_plans` tool. The agent never guesses missing data. |
| 2 | **Input Sanitization & Prompt Injection Defense** | All strings are trimmed. `name` is truncated to 100 chars, `message` to 500 chars before the webhook and LLM. Off-topic and system-override prompts are refused (`blocked_off_topic`, `requires_human: true`). |
| 3 | **High-Stakes Health / Medical Guardrail** | Enquiries with injury, pain, heart, pregnancy, or medication keywords trigger `requires_human: true`, skip exercise/diet advice, and escalate to gym staff. |
| 4 | **API & Webhook Reliability** | Outbound calls to n8n use `timeout=3` and are wrapped in `try...except`. An n8n outage never crashes or blocks Django. |
| 5 | **Endpoint Security** | Internal APIs validate the `X-API-KEY` header against `GYM_INTERNAL_API_KEY` (env var, development fallback `dev-secret-key`). Missing or invalid keys return HTTP 401 JSON. No production secrets are hardcoded. |

---

## 3. Django Gym Management System

Staff dashboard features:

- Staff login and protected dashboard routes (`@staff_member_required`)
- Live counters for members, plans, equipment, and enquiries
- Member management: plan, join/expiry dates, age, gender, initial amount
- Enquiry management: DataTables search, sorting, export, delete, plus **Lead Score
  badge**, **AI Reply**, and **Requires Human / AI Handled** status columns
- Membership plan management with protected delete
- Equipment management with price, unit, quantity, purchase date, condition, description
- Public About and Contact pages with opening hours and Google Maps link
- SQLite database for local development

### AI Enrichment Fields on `Enquiry`

| Field | Type | Purpose |
|-------|------|---------|
| `lead_score` | `CharField(max_length=20, blank=True, null=True)` | Hot / Warm / Cold badge |
| `ai_reply` | `TextField(blank=True, null=True)` | Suggested reply shown as a tooltip in the table |
| `requires_human` | `BooleanField(default=False)` | Shows "Human Needed" vs "AI Handled" |

### Technology Stack

- Python 3.12+, Django 6.1, `requests`
- Bootstrap 5, DataTables
- SQLite
- n8n (workflow automation), Google Gemini (LLM), Structured Output Parser

---

## 4. API Reference

All internal API endpoints require the `X-API-KEY` header. Missing or invalid keys return
HTTP `401` with `{"error": "Unauthorized"}`.

| Method | Endpoint | Auth header | Purpose |
|--------|----------|-------------|---------|
| `GET` | `/api/plans/` | `X-API-KEY: <GYM_INTERNAL_API_KEY>` | List gym plans (live prices and durations) for Agentic RAG |
| `GET` | `/api/expiring-members/` | `X-API-KEY: <GYM_INTERNAL_API_KEY>` | List members expiring in the next 3 days |
| `POST` | `/api/enquiry-ai-update/` | `X-API-KEY: <GYM_INTERNAL_API_KEY>` | Store AI lead score, reply, and escalation flag on an enquiry |

### `GET /api/plans/`

```bash
curl -H "X-API-KEY: dev-secret-key" http://127.0.0.1:8000/api/plans/
```

Sample response (200):

```json
{
  "plans": [
    {
      "id": 1,
      "name": "Gold Monthly Plan",
      "duration_months": 1,
      "price": "5000.00",
      "description": "Full gym access",
      "is_active": true,
      "created_at": "2026-01-01T10:00:00+00:00"
    }
  ]
}
```

### `GET /api/expiring-members/`

```bash
curl -H "X-API-KEY: dev-secret-key" http://127.0.0.1:8000/api/expiring-members/
```

Sample response (200):

```json
{
  "members": [
    {
      "id": 3,
      "name": "Ali Raza",
      "email": "ali@example.com",
      "phone": "03001234567",
      "plan": "Gold Monthly Plan",
      "expiry_date": "2026-12-28",
      "status": "Active"
    }
  ]
}
```

### `POST /api/enquiry-ai-update/`

CSRF-exempt. `lead_score` is trimmed and truncated to 20 chars. `ai_reply` is trimmed and
truncated to 1500 chars.

Request headers:

```text
Content-Type: application/json
X-API-KEY: dev-secret-key
```

Sample request:

```bash
curl -X POST http://127.0.0.1:8000/api/enquiry-ai-update/ \
  -H "Content-Type: application/json" \
  -H "X-API-KEY: dev-secret-key" \
  -d '{
    "enquiry_id": 4,
    "lead_score": "Hot",
    "ai_reply": "Assalam-o-Alaikum! The Gold Monthly Plan is 5000 PKR.",
    "requires_human": false
  }'
```

Sample payload:

```json
{
  "enquiry_id": 4,
  "lead_score": "Hot",
  "ai_reply": "Assalam-o-Alaikum! The Gold Monthly Plan is 5000 PKR.",
  "requires_human": false
}
```

Responses:

| Status | Body | When |
|--------|------|------|
| `200` | `{"status": "updated"}` | Enquiry updated |
| `400` | `{"error": "Invalid JSON"}` / `{"error": "Invalid payload"}` / `{"error": "Invalid enquiry_id"}` | Malformed request |
| `401` | `{"error": "Unauthorized"}` | Missing or invalid `X-API-KEY` |
| `404` | `{"error": "Not found"}` | Enquiry ID does not exist |
| `405` | `{"error": "Method not allowed"}` | Method other than `POST` |

---

## 5. n8n Workflow Import Guide

The workflow file is at `n8n_workflows/gym_enquiry_guardrails_agent.json`.

1. Start n8n (for example, `npx n8n` or Docker on `http://localhost:5678`).
2. In n8n, open **Workflows** and click **Import from File** (or drag the JSON file onto
   the canvas).
3. Select `n8n_workflows/gym_enquiry_guardrails_agent.json`.
4. Open the imported workflow: **Lyallpur Gold Gym - AI Enquiry Agent & Guardrails**.
   You should see three sticky-note zones: Layer 1 (Ingestion & Pre-LLM Filter), Layer 2
   (Agentic RAG & Guardrails), and Layer 3 (Safety Router & Two-Way CRM Sync).
5. Configure credentials:
   - Open **Google Gemini Chat Model** and select (or create) your Google Gemini / PaLM
     API credential. Do not change credential IDs in version control.
   - The HTTP tool and CRM sync nodes read the API key from the n8n environment variable
     `GYM_INTERNAL_API_KEY` (fallback `dev-secret-key`). Set the same value in Django.
6. If you run n8n in Docker and Django on the host, keep the URLs
   `http://host.docker.internal:8003/...`. If Django runs on another port or host, update
   the URLs in `get_live_gym_plans`, `5. Two-Way CRM Sync (Approved)`, and
   `6. Two-Way CRM Sync (Escalation)`.
7. Start Django:

   ```bash
   cd gymManagement
   python manage.py migrate
   python manage.py runserver 0.0.0.0:8003
   ```

8. Activate the workflow and use the production webhook URL, or click **Listen for test
   event** to use the test webhook. Set `N8N_ENQUIRY_WEBHOOK_URL` in Django to match.
9. Submit a new enquiry from the Django dashboard (`/enquiry/add/`). The workflow runs,
   and the Enquiries table shows the new `lead_score` badge, `ai_reply`, and
   `requires_human` status.

---

## 6. Local Setup

1. Clone the repository and go to the project root (`LYALLPUR_GOLD GYM/`).
2. Create and activate a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

3. Install dependencies:

   ```powershell
   pip install -r gymManagement\requirements.txt
   ```

4. Set environment variables (optional for local development):

   ```powershell
   $env:GYM_INTERNAL_API_KEY = "dev-secret-key"
   $env:N8N_ENQUIRY_WEBHOOK_URL = "http://localhost:5678/webhook-test/gym-enquiry"
   $env:DJANGO_DEBUG = "True"
   ```

5. Apply migrations and create a staff user:

   ```powershell
   cd gymManagement
   python manage.py migrate
   python manage.py createsuperuser
   ```

6. Run the server:

   ```powershell
   python manage.py runserver 0.0.0.0:8003
   ```

7. Open `http://127.0.0.1:8003/` in a browser.

### Main Routes

| Page | URL |
| --- | --- |
| Admin dashboard | `/` |
| Admin login | `/admin_login/` |
| About Us | `/about/` |
| Contact Us | `/contact/` |
| Members | `/members/` |
| Add member | `/members/add/` |
| Enquiries | `/enquiry/` |
| Add enquiry | `/enquiry/add/` |
| Plans | `/plans/` |
| Equipment | `/equipment/` |
| Django admin | `/admin/` |

---

## 7. Security Notes

- `GYM_INTERNAL_API_KEY` is read from the environment (`dev-secret-key` fallback for
  local development). Never commit a production key.
- `SECRET_KEY` reads `DJANGO_SECRET_KEY` from the environment. Set it in production.
- `DEBUG` reads `DJANGO_DEBUG` (defaults to `True` for local development). Disable it in
  production.
- All internal API endpoints require `X-API-KEY` and return `401` on failure.
- Outbound n8n webhook calls use `timeout=3` and `try...except`.
- The SQLite database is ignored by Git for local development.

## License

This project is intended for educational and local gym-management use.
