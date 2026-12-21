# Web UI

React 18 + TypeScript + Vite + Tailwind. Source in `web-ui/`. Detailed UI-specific README at `web-ui/README.md`.

## Stack

- React 18 + TypeScript
- Vite (HMR dev server)
- Tailwind CSS
- React Query (server state) + `useState` (local)
- Axios (HTTP)
- Mark.js (hover-based text highlighting)
- Lucide React (icons)

## Running

**Hot-reload dev**:
```bash
# Terminal 1: backend
./scripts/dev_up.ps1
# Terminal 2: frontend
cd web-ui && npm install && npm run dev
# → http://localhost:5173
```

**Production via dev scripts**: `./scripts/dev_up.ps1` brings the UI up at `http://localhost:3030`.

Scripts (`web-ui/`):
```bash
npm run dev      # Vite dev server at :5173
npm run build    # outputs to dist/
npm run preview
npm run lint
```

## Environment

`web-ui/.env`:
```
VITE_API_BASE_URL=http://localhost:8030
```

Variables must be prefixed `VITE_` to be exposed to the client.

## Structure

```
web-ui/src/
├── components/
│   ├── ProjectInput.tsx     # textarea + attachments + editable form
│   ├── SearchResults.tsx    # results grid + summary
│   ├── ProgramCard.tsx      # expandable card with lazy detail fetch
│   ├── AdvisorPanel.tsx     # right-side slide-in chat with the advisor agent
│   ├── AdminPage.tsx        # /admin ingestion/curation panel
│   ├── References.tsx       # source/reference cards (icon + title + domain)
│   └── Markdown.tsx         # shared markdown renderer (react-markdown)
├── services/api.ts          # Axios client + SSE streamer for advisor
├── hooks/
│   ├── useApi.ts            # React Query hooks (search, programs, ingestion)
│   └── useAdvisor.tsx       # advisor context + actions (clarify, sendMessage)
├── types/api.ts             # TS types mirroring backend
├── App.tsx                  # search flow (route /)
└── main.tsx                 # BrowserRouter: / → App, /admin → AdminPage
```

## API Surface Used

| Endpoint | Method | Used by |
|---|---|---|
| `/project/extract` | POST | ProjectInput |
| `/matching/search` | POST | App (handleSearch) |
| `/programs/{id}` | GET | ProgramCard (lazy load on expand) |
| `/attachments/parse` | POST | ProjectInput (file upload) |
| `/advisor/sessions` | POST (SSE) | AdvisorPanel (Clarify button) |
| `/advisor/sessions/{id}/messages` | POST (SSE) | AdvisorPanel (follow-up turns) |
| `/programs/search` | GET | AdvisorPanel (@-mention), AdminPage (pick update target) |
| `/ingest/jobs` | POST / GET | AdminPage (enqueue + live job list) |
| `/ingest/staging[/{id}]` | GET | AdminPage (review queue + detail) |
| `/ingest/promote`, `/ingest/reject` | POST | AdminPage (promote / reject) |

## File Attachment Feature

- Up to **3 attachments** per request alongside (or instead of) the textarea.
- Formats: `.txt`, `.md`, `.pdf`, `.docx`.
- Each file is uploaded immediately via `POST /attachments/parse` — no storage; text returned to the client.
- Limits: textarea **2,000 chars** (counter; Extract disabled over limit); per attachment **10,000 chars** server-side (~4 pages).
- Re-attaching a file with the same filename **replaces** it.
- Paperclip button disables at 3 attachments.
- Errors (wrong format, scanned image PDF, length) shown inline below the textarea.

**Composition** — the client sends `text` and `attachments` separately to both `/project/extract`
and `/matching/search`; the backend combines them (`build_context_text` in
`src/api/routers/attachments.py`, each attachment wrapped as `<ANHANG datei="…">…</ANHANG>`), so
extraction and retrieval see the same context.

Backend deps: `python-multipart` (required by FastAPI `UploadFile`/`File`), `pypdf`, `python-docx`.

## Hover Highlighting (Extraction Traceability)

- Hover any form field → its source quote pulses inside the description display div.
- Uses Mark.js; CSS animation `.quote-highlight` adds a yellow pulse.
- `descriptionRef` points at the display div; instance initialized when entering form mode; `highlightQuote()` fires on field hover/leave.
- Works for all project fields, including the nested applicant fields.
- **Limitation**: only highlights inside the textarea text. Quotes sourced from attachments are not highlighted because attachment text is not rendered in the display div.

## Component Notes

**`ProjectInput`** — textarea → "Extract Project Details" calls `POST /project/extract`, shows editable form → "Search for Matching Programs". "Start Over" resets.

**`SearchResults`** — header with status counts (Eligible / Needs Review / Ineligible). Responsive grid (2-col desktop, 1-col mobile). Preserves API ranking order. Shows missing-fields notification.

**`ProgramCard`** — collapsed: badge, match score, name, org, and a short teaser (the `## Kurzbeschreibung` intro, markdown-stripped, clamped). Expanded: full description rendered as **Markdown** (the `Kurzbeschreibung` heading hidden), a **Referenzen** block (source links as icon cards via `References.tsx` — `source_meta.sources` from the detail endpoint), eligibility breakdown (Erfüllt / Unerfüllt / Fehlend / Hinweise), and a **"Clarify with AI"** button that opens the AdvisorPanel seeded with the raw project text + this program. Fetches detail via `GET /programs/{id}` on first expand and caches.

**`AdvisorPanel`** — right-side slide-in chat panel (~420 px on ≥ sm screens, full-width on mobile). Opens when `useAdvisor().clarify(...)` is called from a `ProgramCard`. Streams assistant tokens into the active message bubble via SSE. Multi-turn: the user can keep typing follow-ups against the same session. Clicking Clarify on a different card starts a fresh session (the previous one's history is dropped on the client; the server-side checkpoint remains in memory and is GC'd when the API restarts). Backdrop click or the X closes the panel. Uses `MemorySaver` on the backend — sessions do **not** survive an API restart.

## Dataset

The UI serves a single dataset, fixed at build time by `VITE_DATASET` (default `default`, the dataset of the bundled example seed). It is sent as `dataset` on every search and admin request; the backend routes it to the Milvus collection `programs_{dataset}`. There is no user-facing dataset selector.

## Routing & Admin panel (`/admin`)

`main.tsx` wraps the app in `BrowserRouter`: `/` → the search `App`, `/admin` → `AdminPage`. The nginx SPA-fallback serves `/admin` on refresh. `/admin` is **unlinked** from the main page (reach it by URL; it has no authentication — see [SECURITY.md](../SECURITY.md)). It's one long page with four sections, fully German:

1. **Neuer Auftrag** — enqueue form (one program per job; each row a URL + optional comment; a budget-tier toggle).
2. **Aufträge** — live job list (polls every 3 s; Wartet → Läuft → Fertig/Fehler).
3. **Eingelesene Programme** — staging review: inspect/edit a staged program (Markdown body + Referenzen + generated code/tags), see suspected duplicates, then **promote** (new or update-existing, picked via `/programs/search`) or **reject**.
4. **Bestehende Programme** — browse/search live programs with a freshness badge, a **sort** dropdown (Name / geprüft / bearbeitet / erstellt) and freshness and review filters (Alle / Veraltet / Offline / Manuell / Ungeprüft / Ausgeblendet /
Handlungsbedarf). Expanding a program opens the **freshness reviewer**: the References editor (per-source badge — the Offline tooltip shows „offline seit …"), and per changed source an **„Offene Unterschiede"** per-hunk diff with immediate **Ignorieren** / **Übernehmen** buttons, the agent's inline „KI-Einschätzung", an **„Ignorier-Regeln"** list, and an **„Übernommene Änderungen"** audit log. An unreadable PDF shows a „nur Byte-Vergleich" note. Details: [curator-change-review.md](curator-change-review.md), [change-triage-agent.md](change-triage-agent.md).

Full ingestion reference: [ingestion.md](ingestion.md).

## Styling

Tailwind `theme.extend.colors`:
```js
eligible:    { light: '#D1FAE5', DEFAULT: '#10B981', dark: '#059669' }
review:      { light: '#FEF3C7', DEFAULT: '#F59E0B', dark: '#D97706' }
ineligible:  { light: '#FEE2E2', DEFAULT: '#EF4444', dark: '#DC2626' }
```

Utility classes: `.btn-primary`, `.btn-secondary`, `.input-field`, `.card`.

## State Management

- **Server state (React Query)**: `useProgramDetail`, `useProjectSchema`, `useExtractProject`, `useSearch`. 5-min stale time. 1 retry.
- **Local (`useState`)**: `searchResults`, `expandedCards: Set<string>`, `isSearching`.

## Docker Deployment

Production image is a multi-stage build: builder runs `npm ci && npm run build`, nginx stage serves `dist/`.

Nginx config: listens on container port 3000, SPA routing (all routes → `index.html`), gzip on, static asset cache 1y, `/health` endpoint.

```bash
docker-compose -f docker-compose.ui.yaml up -d        # production
docker-compose -f docker-compose.ui-dev.yaml up -d    # dev with hot reload
```

## Manual Test Flow

1. Open `http://localhost:3030`.
2. Enter project description.
3. Extract → review/edit fields → verify hover highlighting works.
4. Search → confirm badges, status counts, and ordering.
5. Expand a card → verify eligibility breakdown and external link.
