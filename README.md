# Client Briefing Azure Function

Generates structured HTML client briefing documents for Furnley House financial advisers. Documents are sourced from Zoho WorkDrive and CRM, processed through a five-stage LLM pipeline, and attached to the relevant CRM deal record.

---

## Entry point flow

```
HTTP POST /api/generate-briefing
         │
         ▼
  validate shared secret
  resolve request_id
  enqueue to briefing-jobs
         │
         ▼
  Queue trigger: process_briefing
         │
         ▼
  prepareDocuments.prepare_documents()
  ├── download primary WorkDrive folder  (Document Intelligence → Markdown)
  ├── fetch primary client CRM record    (→ client_info.json)
  ├── fetch primary client plan records  (→ client_plan.json)
  ├── [joint] download second client folder (→ second_client_*.md)
  ├── [joint] fetch second client CRM record (→ second_client_client_info.json)
  └── copy template.html to markdown dir
         │
         ▼
  clientBriefing.generate_client_briefing_html()
  ├── [pre-flight] check if output already exists in WorkDrive
  ├── _run_pipeline()
  │   ├── Stage A: extract CRM data          (deterministic Python → client_a_crm.json)
  │   ├── Stage B: extract evidence          (LLM structured output → client_a_evidence.json)
  │   ├── Stage C: joint synthesis           (LLM, joint deals only → joint_synthesis.json)
  │   ├── Stage D: write 8 sections          (parallel LLM → section_*.html)
  │   └── Stage E: assemble + validate HTML  (Jinja2 → final HTML)
  ├── save HTML to disk
  ├── persist pipeline state to Azure Blob  (optional)
  ├── upload HTML to WorkDrive
  └── attach to CRM deal record
```

---

## Pipeline stages

| Stage | File | Type | Output |
|---|---|---|---|
| A — CRM Extraction | `pipeline/stage_a_crm.py` | Deterministic | `client_a_crm.json`, `client_b_crm.json` |
| B — Evidence Extraction | `pipeline/stage_b_evidence.py` | LLM (structured JSON) | `client_a_evidence.json`, `client_b_evidence.json` |
| C — Joint Synthesis | `pipeline/stage_c_joint.py` | LLM (structured JSON) | `joint_synthesis.json` |
| D — Section Writers | `pipeline/stage_d_sections.py` | 8 parallel LLM calls | `section_*.html` (8 fragments) |
| E — Assembly | `pipeline/stage_e_assemble.py` | Jinja2 + validation | Final HTML |

See [docs/pipeline.md](docs/pipeline.md) for full stage descriptions, prompt locations, and local replay recipes.

---

## HTTP API

### `POST /api/generate-briefing`

**Headers:**
- `X-Furnley-Shared-Secret: <secret>` — required

**Body (JSON):**

| Field | Required | Description |
|---|---|---|
| `deal_id` | Yes | Zoho CRM Deal ID |
| `folder_id` | Yes | WorkDrive folder ID for primary client documents |
| `deal_folder_id` | Yes | WorkDrive folder ID where the output HTML is uploaded |
| `client_id` | No | Zoho CRM Contact ID for primary client (CRM metadata) |
| `second_client_folder_id` | No | WorkDrive folder ID for second client (joint deals) |
| `second_client_id` | No | Zoho CRM Contact ID for second client (joint deals) |
| `output_workdrive_folder_id` | No | Override upload destination (defaults to `deal_folder_id`) |
| `resume_from_stage` | No | `true` to reuse cached stage outputs from a previous run |
| `request_id` | No | Idempotency key; auto-generated if omitted |

**Response (202):**
```json
{
  "ok": true,
  "status": "started",
  "deal_id": "...",
  "request_id": "...",
  "second_client_id": "..."
}
```

Processing continues asynchronously via the queue trigger.

---

## Environment variables

| Variable | Required | Description |
|---|---|---|
| `FUNCTION_SHARED_SECRET` | Yes | Authenticates HTTP requests |
| `AzureWebJobsStorage` | Yes | Queue trigger + optional blob state storage |
| `AZURE_OPENAI_API_KEY` | Yes | Azure OpenAI key |
| `AZURE_OPENAI_ENDPOINT` | Yes | Azure OpenAI endpoint URL |
| `AZURE_OPENAI_DEPLOYMENT` | No | Model deployment name (default: `gpt-4.1`) |
| `AZURE_DOCINTEL_API_KEY` | Yes | Document Intelligence key |
| `AZURE_DOCINTEL_ENDPOINT` | No | Document Intelligence endpoint |
| `BRIEFING_PIPELINE_STATE_CONTAINER` | No | Blob container for state persistence (default: `briefing-pipeline-state`) |
| `BRIEFING_RESUME_FROM_STAGE` | No | Set to `true` to enable stage resume globally |

Zoho OAuth variables (`ZOHO_CLIENT_ID`, `ZOHO_CLIENT_SECRET`, `ZOHO_REFRESH_TOKEN`) are consumed by `authorizeZoho.py`.

---

## Running tests

```bash
python -m pytest tests/ -v
```

40 tests covering stages A–D. All tests use mocked LLM clients and require no network access.

---

## Local development

```bash
pip install -r requirements.txt
cp local.settings.json.example local.settings.json  # fill in your values
func start
```

See [docs/verification_checklist.md](docs/verification_checklist.md) for a full end-to-end smoke test guide.
