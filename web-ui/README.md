# ROBIN Web UI

React 18 + TypeScript + Vite + Tailwind front-end (German UI) for searching funding programs and
for the `/admin` curation panel. Components, the search flow, hover highlighting and the admin
panel are documented in [`../docs/web-ui.md`](../docs/web-ui.md).

## Local development

Requires Node.js 20+ and a running API (see the root [README](../README.md)).

```bash
cd web-ui
npm install
cp .env.example .env     # set VITE_API_BASE_URL / VITE_DATASET if needed
npm run dev              # http://localhost:5173 with hot reload
```

| Variable | Default | Meaning |
|---|---|---|
| `VITE_API_BASE_URL` | `http://localhost:8030` | Base URL of the API |
| `VITE_DATASET` | `default` | Dataset the UI searches and curates (`funding_programs.dataset`) |

Both are read at **build time** (Vite inlines `VITE_*` variables).

## Scripts

- `npm run dev` — Vite dev server with hot reload
- `npm run build` — type-check and build into `dist/`
- `npm run preview` — serve the production build locally
- `npm run lint` — ESLint

## Docker

```bash
# from the repository root
docker compose -f docker-compose.ui-dev.yaml up   # dev server with hot reload, :5173
docker compose -f docker-compose.ui.yaml up       # production build behind nginx, :3030
```

The production image takes `VITE_API_BASE_URL` and `VITE_DATASET` as build arguments.
