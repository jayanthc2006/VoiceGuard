# VoiceGuard Frontend (M4.1 Foundation)

React 19 + TypeScript + Vite application shell and typed FastAPI integration layer for VoiceGuard.

## Local Development Setup

When running Vite (`http://localhost:5173`) separately from FastAPI (`http://127.0.0.1:8000`), copy `.env.example` to `.env.local` so `VITE_API_BASE_URL=http://127.0.0.1:8000` is loaded:

```powershell
cd frontend
copy .env.example .env.local
npm install
npm run dev
```

For deployments behind a same-origin reverse proxy (where UI and `/api/v1/*` share one host), leave `VITE_API_BASE_URL` unset or empty (`VITE_API_BASE_URL=`) so requests use relative paths.

## Environment Variables

| Variable | Default (if unset) | Local Dev (`.env.example`) | Description |
| --- | --- | --- | --- |
| `VITE_API_BASE_URL` | `""` (same-origin) | `http://127.0.0.1:8000` | FastAPI origin without trailing slash when running separately, or empty for same-origin reverse proxy. No production URL is hardcoded. |
| `VITE_APP_ENV` | `development` | `development` | Environment label displayed in the header (`development`, `staging`, `production`, `test`). |
| `VITE_API_TIMEOUT_MS` | `10000` | `10000` | Default HTTP request timeout in milliseconds (`1000..60000`). |

## Scripts

- `npm run dev` — Start Vite dev server on `http://localhost:5173`.
- `npm run test` — Run Vitest unit and component tests (uses mocked API responses).
- `npm run typecheck` — Strict TypeScript check (`tsc --noEmit`).
- `npm run lint` — ESLint flat-config check.
- `npm run build` — TypeScript project build + Vite production bundle (`dist/`).

## Live Backend Integration Checklist (Run Once Docker Is Started)

1. Start VoiceGuard backend stack (`docker compose up -d --scale worker=2`) and verify `GET http://127.0.0.1:8000/ready` returns HTTP `200`.
2. Ensure `VOICEGUARD_CORS_ALLOWED_ORIGINS` includes `http://localhost:5173` (default in `src/voiceguard/config.py`).
3. Start frontend (`npm run dev`), open `http://localhost:5173/`, and confirm the **Backend Connectivity & Readiness** card displays `Ready`, `Connected`, active policy version, `audit_mode`, and `active_workers`.
4. Confirm browser DevTools Network tab shows clean CORS headers (`Access-Control-Allow-Origin: http://localhost:5173`) and zero console errors.
