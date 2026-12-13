# Consent-Forensics (DarkPattern-Court)

Forensic dark-pattern detection workbench for Indian digital consumer protection. Analyzes sequential checkout, loan onboarding, and subscription-cancellation flows (2–6 screenshots or an MP4 screen recording) against **CCPA Guidelines for Prevention and Regulation of Dark Patterns, 2023 (Annexure 1, Clauses 1–8)** and **DPDP Act, 2023 — Section 6(4)**, and compiles tamper-evident **National Consumer Helpline (NCH)** PDF complaint dossiers.

---

## Architecture

```
consent-forensics/
├── shared/
│   └── ccpa_clauses.py             # Single source of truth: CCPA Clauses 1–8 + DPDP Act, 2023 Section 6(4)
├── ai_pipeline/
│   ├── adaption_client.py          # Async Adaption / Base LLM / Gemini structured classifier + element localizer
│   ├── generate_dataset.py         # 56 Indian UX journeys (45 train / 11 hash-locked held-out)
│   ├── train_adaption.py           # Adaption fine-tuning orchestrator + leakage guard
│   ├── evaluate_benchmark.py       # Head-to-head evaluator on data/heldout_test.jsonl (n=11)
│   └── tests/                      # 76 unit & contract tests
├── data/
│   ├── train.jsonl                 # Training split (45 flows)
│   ├── heldout_test.jsonl          # Locked held-out evaluation split (11 flows)
│   └── heldout_test.lock.json      # SHA-256 split lock + leakage guard
├── backend/
│   ├── app/
│   │   ├── config.py               # 12-factor environment settings + font resolution
│   │   ├── main.py                 # FastAPI app, CORS, request-ID middleware, rate limiter, routes
│   │   ├── vision_ingestion.py     # Magic-byte validation, OpenCV SSIM keyframing, Gemini VLM + repair
│   │   ├── graph_engine.py         # State-transition graph G=(V,E), deterministic CAI & INR drift
│   │   ├── pipeline.py             # End-to-end audit finalization -> Storage -> PostgreSQL
│   │   ├── presets_seeder.py       # Pillow-rendered Golden Case Studies (qc-497, fin-enach, ott-roach) + sample ZIP
│   │   ├── dossier_pdf.py          # ReportLab A4 PDF compiler (vector boxes, Hindi Devanagari, SHA-256 custody)
│   │   ├── schemas.py              # Strict Pydantic v2 contracts
│   │   └── storage.py              # Supabase PostgreSQL + Storage (with in-memory dev/test backend)
│   ├── tests/                      # 27 FastAPI integration & unit tests
│   ├── Dockerfile                  # Production container (builds from repo root)
│   ├── render.yaml                 # Render Blueprint
│   ├── requirements.txt
│   └── .env.example
├── supabase/
│   └── migrations/
│       └── 001_initial_schema.sql  # Tables (audits, audit_frames, detected_violations, benchmark_runs), RPC, RLS, Storage
└── frontend/                       # React 19 + Vite + TypeScript + Tailwind editorial workbench
```

### Multi-Stage Production Pipeline

1. **Media Ingestion & Hashing**: Magic-byte verification (`PNG`, `JPEG`, `WebP`, `MP4`), OpenCV 2 FPS decoding + SSIM (`0.92`) keyframe deduplication for MP4 recordings, Pillow EXIF/RGB normalization, and SHA-256 digests (`source_sha256` + canonical PNG `sha256_hash`).
2. **Vision-Language Extraction**: `google-genai` structured JSON output validated against `ScreenExtractionSchema` with up to 2 schema-repair retries and pixel-measured WCAG contrast & visual weight.
3. **Graph & Metrics Engine**: Directed state-transition graph `G = (V, E)`, deterministic Choice Asymmetry Index (`CAI ∈ [1, 10]`), click-depth disparity, and cross-step INR price drift.
4. **Adaption Statutory Classifier**: `ai_pipeline/adaption_client.py` calls the fine-tuned Adaption endpoint (`ADAPTION_API_KEY` + `ADAPTION_MODEL_ID`), or routes to structured LLM inference (`BASE_LLM_MODEL_ID` or `GEMINI_API_KEY`) when `ADAPTION_MODEL_ID` is unset, strictly mapped to `shared/ccpa_clauses.py`.
5. **Persistence & Dossier**: Annotated evidence PNGs and ReportLab NCH PDFs are uploaded to Supabase Storage; relational rows are persisted atomically via `public.persist_audit` RPC in Supabase PostgreSQL.

---

## Statutory Coverage (India Law Only)

| Clause | Pattern | Citation |
| --- | --- | --- |
| 1 | False Urgency | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 1 |
| 2 | Basket Sneaking | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 2 |
| 3 | Confirm Shaming | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 3 |
| 4 | Forced Action | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 4 |
| 5 | Subscription Trap | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 5 |
| 6 | Interface Interference | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 6 |
| 7 | Bait and Switch | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 7 |
| 8 | Drip Pricing | Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 8 |
| DPDP | Consent Withdrawal Asymmetry | `DPDP Act, 2023 — Section 6(4)` (commences 13 May 2027) |

---

## Supabase Setup & Migration

1. Create a Supabase project and open **SQL Editor**.
2. Execute [`supabase/migrations/001_initial_schema.sql`](supabase/migrations/001_initial_schema.sql). This idempotently creates:
   - Tables: `public.audits`, `public.audit_frames`, `public.detected_violations`, `public.benchmark_runs`
   - Atomic persistence RPC: `public.persist_audit(jsonb, jsonb, jsonb)`
   - Private storage bucket: `forensic-evidence` (30 MB limit, `image/png` + `application/pdf`)
   - Row-level security policies allowing public read of `is_reference_case` audits while restricting writes to `service_role`.
3. On API startup (`SEED_PRESETS_ON_STARTUP=true`), the 3 Golden Case Studies (`qc-497`, `fin-enach`, `ott-roach`) are rendered as real 1080×2280 PNGs, hashed, analyzed, compiled to PDF, and seeded into Supabase PostgreSQL + Storage.

---

## Environment Variables

### Backend (`backend/.env` — see [`backend/.env.example`](backend/.env.example))

| Variable | Required | Description |
| --- | --- | --- |
| `SUPABASE_URL` | Prod | Supabase project URL (`https://<ref>.supabase.co`) |
| `SUPABASE_SERVICE_ROLE_KEY` | Prod | Supabase service-role key (server-side only) |
| `SUPABASE_STORAGE_BUCKET` | No | Storage bucket name (default `forensic-evidence`) |
| `GEMINI_API_KEY` | Live uploads | Google AI Studio key for Gemini VLM extraction |
| `GEMINI_MODEL` | No | Gemini model ID (default `gemini-2.5-flash`) |
| `ADAPTION_BASE_URL` | Adaption | OpenAI-compatible Adaption endpoint base URL |
| `ADAPTION_API_KEY` | Adaption | Adaption bearer token |
| `ADAPTION_MODEL_ID` | Adaption | Fine-tuned Adaption model ID (routes to `BASE_LLM_MODEL_ID` or Gemini if unset) |
| `BASE_LLM_MODEL_ID` | Optional | Unadapted base model ID for benchmarks / fallback |
| `ALLOWED_ORIGINS` | Prod | Comma-separated allowed CORS origins |
| `PUBLIC_API_BASE_URL` | Prod | Public origin of the API (used for absolute frame/dossier URLs) |
| `ANALYZE_RATE_LIMIT_PER_MINUTE` | No | Per-IP rate limit on `POST /api/v1/audits/analyze` (default `12`) |

### Frontend (`frontend/.env.local` — see [`frontend/.env.example`](frontend/.env.example))

| Variable | Description |
| --- | --- |
| `VITE_API_BASE_URL` | Absolute backend origin without trailing slash (empty = same-origin `/api/v1/*` via Vite proxy) |
| `API_PROXY_TARGET` | Local Vite dev proxy target (default `http://localhost:8000`) |
| `VITE_API_TIMEOUT_MS` | Request timeout in ms (default `30000`) |

---

## Local Development

### 1. Backend API

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate
pip install -r backend/requirements.txt -r ai_pipeline/requirements.txt

cp backend/.env.example backend/.env
# Add GEMINI_API_KEY, SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, ADAPTION_* as needed

uvicorn app.main:app --app-dir backend --reload --host 0.0.0.0 --port 8000
```

### 2. Frontend Workbench

```bash
cd frontend
npm install
cp .env.example .env.local
npm run dev      # http://localhost:5173
```

### 3. Tests & Builds

```bash
# Run full AI pipeline + backend test suite from repository root
python -m pytest ai_pipeline/tests backend/tests -v

# Verify dataset integrity and clause alignment
python -m ai_pipeline.generate_dataset --verify-clauses

# Typecheck & build frontend production bundle
cd frontend && npm run build
```

---

## Adaption Fine-Tuning & Evaluation Protocol (`n=11`)

1. Verify the hash-locked split (`45` train / `11` held-out, stratified across labels `0–8`, verified by `data/heldout_test.lock.json`):
   ```bash
   python -m ai_pipeline.generate_dataset --verify-clauses
   ```
2. Fine-tune on Adaption (writes `data/adaption_manifest.json`):
   ```bash
   python -m ai_pipeline.train_adaption --base-model <base-model-id>
   ```
3. Run the live held-out benchmark (`n=11` flows, reporting `k/n` metrics + 9×9 confusion matrix + `INV` column):
   ```bash
   python -m ai_pipeline.evaluate_benchmark --systems base fine_tuned
   ```
   The API endpoint `GET /api/v1/metrics/adaption-benchmark` executes this exact evaluation against `data/heldout_test.jsonl` and persists results in `benchmark_runs`.

---

## Deployment (Render + Vercel)

### Backend on Render

1. Connect this repository in Render and create a Blueprint pointing to `backend/render.yaml` (Docker build context = `.`, Dockerfile = `backend/Dockerfile`).
2. Set secret env vars in Render: `PUBLIC_API_BASE_URL`, `ALLOWED_ORIGINS`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `GEMINI_API_KEY`, `ADAPTION_BASE_URL`, `ADAPTION_API_KEY`, `ADAPTION_MODEL_ID`.
3. Health check path `/health` verifies Supabase connectivity, VLM readiness, Adaption configuration, and preset seeding.

### Frontend on Vercel

1. Set Root Directory to `frontend` in Vercel (`vercel.json` configures Vite build + SPA rewrites for `/audit/:auditId` deep links).
2. Set `VITE_API_BASE_URL` to your Render API origin (e.g. `https://consent-forensics-api.onrender.com`).

---

## OxCode Commit Workflow

```bash
git status
git add shared/ ai_pipeline/ data/ backend/ supabase/ frontend/ pyproject.toml README.md
git commit -m "chore: unify Consent-Forensics full-stack pipeline and production hardening"
```
