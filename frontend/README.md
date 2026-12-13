# Consent-Forensics // DarkPattern-Court — Frontend

React 19 + Vite + TypeScript + Tailwind CSS workbench for Indian digital consumer protection against **CCPA Dark Patterns Guidelines, 2023 (Annexure 1, Clauses 1–8)** and **DPDP Act, 2023 — Section 6(4)**.

## Quick start

```bash
npm install
cp .env.example .env.local
npm run dev                  # http://localhost:5173
npm run build && npm run preview
```

Node >= 20.19 is required.

## Routes

| Path | View |
| --- | --- |
| `/` | Audit intake: drag-and-drop uploader, seeded Golden Case Studies, legal reference |
| `/audit/:auditId` | Visual journey graph `G=(V,E)`, INR price-drift waterfall, tap-effort disparity, legal findings |
| `/audit/:auditId/dossier` | Interactive SVG Screen Proof inspector (`0–1000` coords), SHA-256 custody, NCH PDF dossier |

`vercel.json` rewrites `/audit/:path*` and all non-asset routes to `/index.html` so deep links reload cleanly from the backend API.

## Environment

| Variable | Purpose |
| --- | --- |
| `VITE_API_BASE_URL` | Absolute backend origin, no trailing slash. Empty = same-origin `/api/v1/*`. |
| `API_PROXY_TARGET` | Dev/preview proxy target for `/api` when `VITE_API_BASE_URL` is empty (default `http://localhost:8000`). |
| `VITE_API_TIMEOUT_MS` | Request timeout in ms (default `30000`). |

## API endpoints consumed

- `GET /health`
- `GET /api/v1/cases/presets`
- `GET /api/v1/cases/sample-bundle.zip`
- `GET /api/v1/audits`
- `POST /api/v1/audits/analyze`
- `GET /api/v1/audits/{audit_id}`
- `GET /api/v1/audits/{audit_id}/dossier.pdf`
- `GET /api/v1/metrics/adaption-benchmark`
