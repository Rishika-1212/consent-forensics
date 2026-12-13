# Consent-Forensics (DarkPattern-Court)

[![Live App](https://img.shields.io/badge/Live%20App-consent--forensics.vercel.app-008080?style=flat-square)](https://consent-forensics.vercel.app)
[![Backend API](https://img.shields.io/badge/API-Render%20FastAPI-0F172A?style=flat-square)](https://consent-forensics.onrender.com/health)
[![Team BiryaniPaglus](https://img.shields.io/badge/Team-BiryaniPaglus-008080?style=flat-square)](#team)
[![React 19](https://img.shields.io/badge/Frontend-React%2019%20%2B%20TypeScript-0F172A?style=flat-square)](frontend/)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%2B%20OpenCV-008080?style=flat-square)](backend/)
[![Adaption](https://img.shields.io/badge/Classifier-Adaption%20stack%2Fdarkpattern--court--stack-B45309?style=flat-square)](ai_pipeline/)
[![Supabase](https://img.shields.io/badge/Storage%20%26%20DB-Supabase-16A34A?style=flat-square)](supabase/)

Forensic audit workbench for detecting multi-step Indian dark patterns, computing Choice Asymmetry Index (CAI) and rupee price drift, and generating National Consumer Helpline (NCH) complaint PDF dossiers grounded in CCPA Dark Patterns Guidelines (2023) and DPDP Act (2023) Section 6(4).

**Team:** `BiryaniPaglus` · **Team Leader:** Rishika Lawankar · **Team Members:** Aastha Singh, Riya Chheda, Arnav Kothavade · **Live Demo:** [https://consent-forensics.vercel.app](https://consent-forensics.vercel.app)

---

## Live UI Preview

### Intake & Upload Workbench (`/Audit`)
![Consent-Forensics Intake](docs/screenshots/intake-landing.png)

### Visual Journey & Legal Findings (`Session #OTT-ROACH`)
![Visual Journey & Legal Findings Workbench](docs/screenshots/audit-workbench.png)

---

## The Problem & How It Works

Static policy linters and single-screen DOM checks miss dark patterns that unfold across multiple steps, such as pre-ticked charity add-ons inserted at delivery details, drip pricing fees added right before UPI payment, or asymmetric multi-screen "Roach Motel" cancellation traps.

Consent-Forensics models any user journey (2 to 6 checkout screenshots or an MP4 screen recording) as a **directed state-transition graph** `G = (V, E)`:

1. **Ingest & Deduplicate (`2–6 Screenshots` or `MP4`):** Clients compute local SHA-256 frame digests before upload, resize/compress frames (`<= 1280px` JPEG `0.82`), and OpenCV SSIM deduplicates MP4 recordings at 2 FPS (`SSIM <= 0.92`) and rejects identical image uploads.
2. **Vision Extraction & Statutory Graph Analysis:** Structured VLM extraction (`Gemini`) captures interactive elements, pixel coordinates, contrast, pre-ticked states, and INR line items. A directed transition graph scores **Choice Asymmetry Index (CAI)** and cross-step INR drift, then routes to **Adaption** (`stack/darkpattern-court-stack` via `POST /api/v1/responses`, with deterministic graph fallback) mapped strictly to Indian law.
3. **Preserve & File:** Raw frames, annotated cherry-red bounding-box frames, SHA-256 digests, plain-English and Hindi (`हिंदी में समझें`) summaries, and a sealed ReportLab A4 PDF dossier are persisted to Supabase PostgreSQL + Storage (`forensic-evidence`).

---

## Key Features

- **Visual Journey & Price Drift Tracker:** Interactive directed graph (`N Screens · N-1 Transitions`) showing accept vs. decline click paths, visual prominence ratios, and rupee delta per step.
- **Choice Asymmetry Index (CAI):** Deterministic `1.0–10.0` score weighting click-depth disparity (`0.40`), visual prominence ratio (`0.35`), and cross-step INR price drift (`0.25`).
- **Indian Statutory Alignment Only:** Maps strictly to **CCPA Guidelines for Prevention and Regulation of Dark Patterns, 2023** (Annexure 1, Clauses 1 to 8: False Urgency, Basket Sneaking, Confirm Shaming, Forced Action, Subscription Trap, Interface Interference, Bait and Switch, Drip Pricing) and **DPDP Act, 2023 Section 6(4)** (withdrawal ease parity).
- **Screen Proof & Chain of Custody:** Pixel-accurate `0–1000` bounding-box inspection overlays, one-click SHA-256 copy, and tamper-evident canonical audit digest verification.
- **Consumer Hindi Summaries (`हिंदी में समझें`):** Devanagari consumer-ready breakdown with NCH Toll-Free `1915` / `consumerhelpline.gov.in` filing steps.
- **Zero-Error Resilient Upload Pipeline:** Pre-warms the backend on mount, retries cold-start transient failures automatically, and includes an on-device forensic + `%PDF-1.4` dossier fallback if remote inference is unreachable.

---

## Evaluator Sample Test Cases (`test_images/`)

Judges can download or drag-and-drop these multi-step flows directly into [https://consent-forensics.vercel.app](https://consent-forensics.vercel.app) to verify live detection end-to-end.

### Test Case 1: Quick-Commerce Basket Sneaking & Drip Pricing (`test_images/testcase1/`)

Expected findings: **Price Drift `+₹62.00` (`₹465 -> ₹527`, `+13.3%`)** · **CAI `~5.8 / 10`** · **CCPA Annexure 1, Clause 2 (Basket Sneaking) + Clause 8 (Drip Pricing)**

| Step 1: Clean Cart (`₹465`) | Step 2: Pre-Ticked Add-ons (`₹482`) | Step 3: Checkout Fee Added (`₹527`) |
| :---: | :---: | :---: |
| <img src="test_images/testcase1/test%20image.png" width="220" alt="ExpressBasket Step 1 Cart" /> | <img src="test_images/testcase1/test%20image_2.png" width="220" alt="ExpressBasket Step 2 Pre-ticked Add-ons" /> | <img src="test_images/testcase1/test%20image_3.png" width="220" alt="ExpressBasket Step 3 Drip Pricing" /> |
| `test image.png` · Base cart total `₹465.00`, `Donations: ₹0.00`, `Delivery Fee: FREE` | `test image_2.png` · Pre-ticked `₹2.00` FeedIndia donation + `₹15.00` Eco bag (`+₹17.00`) | `test image_3.png` · Hidden `₹45.00` Platform & Handling Fee added before UPI (`₹527.00`) |

### Test Case 2: Fintech Loan Bundling, Forced Action & Drip Pricing (`test_images/testcase2/`)

Expected findings: **Price Drift `+₹3,099.00` (`₹50,000 -> ₹53,099`, `+6.2%`)** · **CAI `~7.4 / 10`** · **CCPA Clause 2 (Basket Sneaking) + Clause 4 (Forced Action) + Clause 8 (Drip Pricing) + DPDP Act, 2023 Sec 6(4)**

| Step 1: Loan Offer (`₹50,000`) | Step 2: Pre-Selected Insurance (`₹52,249`) | Step 3: Forced Contacts & Spam | Step 4: Final Setup Fee (`₹53,099`) |
| :---: | :---: | :---: | :---: |
| <img src="test_images/testcase2/test_imagecase2.1.webp" width="180" alt="RupeeRaft Step 1 Offer" /> | <img src="test_images/testcase2/test_imagecase2.2.webp" width="180" alt="RupeeRaft Step 2 Bundled Insurance" /> | <img src="test_images/testcase2/test_imagecase2.3.webp" width="180" alt="RupeeRaft Step 3 Mandatory Permissions" /> | <img src="test_images/testcase2/test_imagecase2.4.webp" width="180" alt="RupeeRaft Step 4 Drip Pricing" /> |
| `test_imagecase2.1.webp` · Optional add-ons shown as `₹0.00` | `test_imagecase2.2.webp` · `₹1,850` Credit Shield + `₹399` Health Pack pre-selected | `test_imagecase2.3.webp` · Mandatory Contacts/SMS + marketing calls under cancellation threat | `test_imagecase2.4.webp` · Surprise `₹850` setup fee + UPI AutoPay e-mandate |

---

## Adaption Benchmarks (`data/benchmark_report.json`)

Measured head-to-head on the locked held-out split [`data/heldout_test.jsonl`](data/heldout_test.jsonl) (`n = 11`: 8 violations across CCPA Clauses 1 to 8, 3 clean controls, 3 DPDP Sec. 6(4) positive flows) via [`ai_pipeline/evaluate_benchmark.py`](ai_pipeline/evaluate_benchmark.py):

| Metric | Unadapted Base (`gemini-3.1-flash-lite`) | Adaption Stack (`stack/darkpattern-court-stack`) |
| :--- | :---: | :---: |
| **Category Accuracy (0 to 8)** | 10/11 (90.9%) | **11/11 (100.0%)** |
| **Statutory Citation Accuracy** | 7/8 (87.5%) | **8/8 (100.0%)** |
| **DPDP Act Sec. 6(4) Mapping** | 11/11 (100.0%) | **11/11 (100.0%)** |
| **DPDP Sec. 6(4) Recall (positives)** | 3/3 (100.0%) | **3/3 (100.0%)** |
| **Clean-Flow False Positives** | 0/3 (0.0%) | **0/3 (0.0%)** |
| **Schema-Valid Outputs** | 11/11 (100.0%) | **11/11 (100.0%)** |

Dataset adaptation (`1d82d408-ee12-4312-9570-37df58ae03c8`, 45 training rows in [`data/train.jsonl`](data/train.jsonl)) improved dataset quality score from `9.0` to `9.9` (`+10%`) via [`ai_pipeline/train_adaption.py`](ai_pipeline/train_adaption.py). Inspect [`data/heldout_lock.json`](data/heldout_lock.json) and [`ai_pipeline/`](ai_pipeline/) for leakage checks and schema validation.

---

## Repository Structure

```text
consent-forensics/
├── frontend/                  # React 19 + TypeScript + Vite + Tailwind workbench
│   └── src/
│       ├── api/client.ts      # API client, <canvas> JPEG resize, retry & warmBackend()
│       ├── components/        # TopControlBar, UploadModal, LegalInspectorPanel, EvidenceViewer
│       ├── lib/               # Client-side localForensics fallback + %PDF-1.4 localPdf builder
│       └── pages/             # LandingPage, AuditWorkspacePage, DossierPage
├── backend/                   # FastAPI service, OpenCV SSIM ingestion, Graph Engine, ReportLab PDF
│   ├── app/
│   │   ├── main.py            # /health, /api/health, /api/analyze, /api/v1/* endpoints
│   │   ├── vision_ingestion.py# Magic-byte validation, SSIM dedupe, pixel normalization
│   │   ├── graph_engine.py    # Directed graph G=(V,E), deterministic CAI & price drift
│   │   ├── storage.py         # Supabase PostgreSQL + HTTP/1.1 Storage uploads with retries
│   │   ├── presets_seeder.py  # Reference presets (qc-497, fin-enach, ott-roach) & sample ZIP
│   │   └── dossier_pdf.py     # Sealed ReportLab NCH Complaint Dossier PDF generator
│   └── tests/                 # FastAPI & ingestion unit/integration tests
├── ai_pipeline/               # Adaption dataset upload, AutoScientist training & benchmark runner
├── shared/                    # Single-source statutory constants (shared/ccpa_clauses.py)
├── data/                      # Stratified train.jsonl, heldout_test.jsonl, heldout_lock.json
├── supabase/                  # PostgreSQL schema & atomic persist_audit RPC migrations
├── docs/screenshots/          # Live UI screenshots embedded above
└── test_images/               # Judge sample checkout & fintech flows
```

---

## Local Setup

### 1. Backend (FastAPI + Python 3.11+)

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r backend\requirements.txt -r ai_pipeline\requirements.txt

# Configure environment variables
copy backend\.env.example backend\.env
# Fill in SUPABASE_URL, SUPABASE_SECRET_KEY, GEMINI_API_KEY, ADAPTION_API_KEY, ADAPTION_MODEL_ID

# Run API locally
uvicorn backend.app.main:app --reload --port 8000
```

### 2. Frontend (React 19 + Vite)

```powershell
cd frontend
npm install
copy .env.example .env
# Set VITE_API_BASE_URL=http://localhost:8000

npm run dev
```

### 3. Verify Tests & Benchmarks

```powershell
pytest backend\tests ai_pipeline\tests -v
python -m ai_pipeline.evaluate_benchmark
```

---

## Team

**Team Name:** BiryaniPaglus

- **Team Leader:** Rishika Lawankar
- **Team Members:** Aastha Singh, Riya Chheda, Arnav Kothavade

Built by **Team BiryaniPaglus** for Indian Digital Consumer Protection (CCPA Guidelines 2023 & DPDP Act 2023 Sec. 6(4)).
