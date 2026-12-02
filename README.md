# ⚡ SQLSense — Natural Language to SQL

Ask questions about **any SQLite database** in plain English. SQLSense generates the SQL with Google Gemini, runs it live on your data, and shows the results as a sortable table and an auto-selected chart. If the generated SQL fails, the error is fed back to Gemini and the query is fixed automatically.

**Live demo:** https://sqlsense-frontend.vercel.app
**API docs:** https://sqlsense-backend.onrender.com/docs

> The backend runs on Render's free tier and sleeps after 15 minutes of inactivity. The first load can take 30–60 seconds while it wakes up. The UI shows a loading screen during that time.

---

## Features

- **Plain English to SQL** — type a question, get a query, no SQL knowledge needed
- **Works with any SQLite file** — upload a `.db` file and the schema is read automatically, nothing is hardcoded
- **Self-healing queries** — failed SQL is sent back to Gemini with the exact SQLite error and retried up to 2 times
- **Auto charts** — bar, pie, line, or scatter chosen from the shape of the result
- **Sortable, paginated table** — 10 rows per page
- **Syntax-highlighted SQL** with a copy button and an "auto-corrected" badge when a fix was needed
- **Instant suggested questions** — generated from the uploaded schema in pure Python, no API call
- **Query history** — saved per query, revisit or delete from the sidebar
- **Demo database** — one-click company HR dataset so anyone can try it without uploading
- **Read-only by design** — the uploaded database is opened read-only, so `DROP`, `DELETE`, and `UPDATE` can never run

---

## Architecture

SQLSense uses two completely separate SQLite databases:

| Database | Purpose | Access |
|---|---|---|
| `app.db` | Query history and app metadata | Read-write |
| `uploaded.db` | The user's uploaded database | **Read-only** (`file:uploaded.db?mode=ro`) |

Uploading a new file never touches history, and the user's data can never be modified.

```
┌──────────────────────┐        HTTPS / JSON        ┌────────────────────────────┐
│  React + Vite        │ ─────────────────────────▶ │  FastAPI (Python)          │
│  Tailwind, Recharts  │ ◀───────────────────────── │                            │
│  (Vercel)            │                            │  main.py     routes        │
└──────────────────────┘                            │  gemini.py   AI calls      │
                                                    │  schema_parser.py  PRAGMA  │
                                                    │  formatter.py  chart type  │
                                                    │  db.py       connections   │
                                                    │  (Render)                  │
                                                    └───────┬──────────┬─────────┘
                                                            │          │
                                          read-write        │          │  read-only
                                                    ┌───────▼───┐  ┌───▼──────────┐
                                                    │  app.db   │  │ uploaded.db  │
                                                    └───────────┘  └──────────────┘
                                                            │
                                                    ┌───────▼────────────┐
                                                    │ Google Gemini API  │
                                                    │ generate / correct │
                                                    └────────────────────┘
```

### Query flow

1. User types a question and hits **Run Query**
2. Frontend sends `POST /query` with `{ "question": "..." }`
3. Backend checks that a database is uploaded and validates the question
4. `schema_parser.py` reads the schema with `PRAGMA table_info` and `PRAGMA foreign_key_list`, plus sample values for categorical columns
5. `gemini.py` builds a prompt (role, schema, SQLite rules, few-shot examples) and calls Gemini
6. The returned text is cleaned into a single SQL statement
7. `db.py` runs it on `uploaded.db` through a fresh read-only connection
8. On error, the bad SQL, the SQLite error, the schema, and the question go back to Gemini for a fix (up to 2 retries)
9. `formatter.py` rounds numbers and picks a chart type
10. The query is saved to `app.db` and the JSON response is rendered by the frontend

### Upload flow

1. `DBUploader` posts the file as `multipart/form-data` to `POST /upload-db`
2. The file is saved to `uploaded.db.tmp` first
3. Three checks run: `.db` extension, SQLite magic bytes (`SQLite format 3`), at least one table
4. On success the file is copied to `uploaded.db` with `shutil.copy2` (Windows-safe, no `os.replace`)
5. The response includes the table list, schema, and 3 suggested questions

---

## Tech stack

| Layer | Technology |
|---|---|
| Backend | Python, FastAPI, Uvicorn |
| AI | Google Gemini 2.5 Flash (REST API) |
| Database | SQLite |
| Frontend | React 18, Vite, Tailwind CSS |
| Charts | Recharts |
| HTTP client | Axios |
| Hosting | Render (backend), Vercel (frontend) |
| CI/CD | GitHub → auto-deploy on push |

---

## Project structure

```
sqlsense/
├── backend/
│   ├── main.py             FastAPI app and all routes
│   ├── gemini.py           Prompt engineering, Gemini calls, SQL extraction, retry
│   ├── db.py               app.db / uploaded.db connections, query runner, history CRUD
│   ├── schema_parser.py    Schema reader and instant question suggestions
│   ├── formatter.py        Result formatting and chart type inference
│   ├── demo.db             Built-in company HR sample database
│   ├── requirements.txt
│   └── .env.example
├── frontend/
│   ├── index.html
│   ├── package.json
│   ├── vite.config.js
│   ├── tailwind.config.js
│   └── src/
│       ├── main.jsx
│       ├── App.jsx
│       ├── index.css
│       ├── keepalive.js
│       └── components/
│           ├── QueryInput.jsx
│           ├── SQLDisplay.jsx
│           ├── ResultsTable.jsx
│           ├── Chart.jsx
│           ├── DBUploader.jsx
│           └── QueryHistory.jsx
├── school.db               Optional sample database for testing uploads
└── README.md
```

---

## API reference

| Method | Endpoint | Description |
|---|---|---|
| GET | `/` | Health check |
| GET | `/status` | Active database path and table list |
| GET | `/schema` | Schema of the uploaded database |
| GET | `/suggest` | 3 suggested questions from the schema |
| POST | `/upload-db` | Upload a `.db` file, returns schema and suggestions |
| POST | `/demo` | Load the built-in demo database |
| DELETE | `/upload-db` | Remove the uploaded database |
| POST | `/query` | Natural language question → SQL → results |
| GET | `/history` | Recent queries (`?limit=20`) |
| GET | `/history/{id}` | One history item |
| DELETE | `/history/{id}` | Delete a history item |

Example:

```bash
curl -X POST http://localhost:8000/query \
  -H "Content-Type: application/json" \
  -d '{"question": "top 5 employees by salary"}'
```

```json
{
  "question": "top 5 employees by salary",
  "sql": "SELECT name, salary FROM employees ORDER BY salary DESC LIMIT 5;",
  "was_corrected": false,
  "attempts": 1,
  "columns": [{ "key": "name", "label": "Name" }, { "key": "salary", "label": "Salary" }],
  "rows": [{ "name": "Vikram Patel", "salary": 220000 }],
  "row_count": 5,
  "chart_type": "bar",
  "chart_config": { "type": "bar", "x_key": "name", "y_key": "salary" },
  "error": null,
  "history_id": 1
}
```

---

## Run locally

### Prerequisites

- Python 3.10+
- Node.js 18+
- A free Gemini API key from https://aistudio.google.com/app/apikey

### Backend

```bash
cd backend
pip install -r requirements.txt
cp .env.example .env        # then put your key in .env
```

Set the key and start the server.

**Windows (PowerShell):**
```powershell
$env:GEMINI_API_KEY = "your_key_here"
uvicorn main:app --reload --port 8000
```

**Windows (batch file that reads `.env`):** `run.bat`

**macOS / Linux:**
```bash
export GEMINI_API_KEY="your_key_here"
uvicorn main:app --reload --port 8000
```

Open http://localhost:8000/docs to test the API.

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. The components point at the deployed backend by default. For local development, change the `API` constant at the top of `App.jsx`, `QueryInput.jsx`, `DBUploader.jsx`, and `QueryHistory.jsx` to `http://localhost:8000`.

### Try it

1. Click **Try Demo Database**, or drop in `school.db`
2. Click a suggested question or type your own
3. Hit **Run Query**

---

## Deployment

**Backend → Render**

| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Build command | `pip install -r requirements.txt` |
| Start command | `uvicorn main:app --host 0.0.0.0 --port $PORT` |
| Environment variable | `GEMINI_API_KEY` |

**Frontend → Vercel**

Import the frontend repo. Vite is detected automatically, no settings needed. If Vercel asks you to log in to view the site, turn off *Deployment Protection* in the project settings.

Both platforms redeploy on every push to `main`.

---

## Security notes

- The uploaded database is opened with SQLite URI mode `?mode=ro`, so writes are rejected by SQLite itself
- Uploads are validated by extension, SQLite magic bytes, and table presence before they replace the active database
- Uploads go through a temp file, so a bad upload never damages the current database
- The API key lives only in environment variables. `.env` and `run.bat` are gitignored
- Never commit your key. A key pushed to a public repo is detected and disabled by Google within minutes

---

## Known limitations

- **One shared database.** All visitors share a single `uploaded.db`, so one user's upload replaces another's
- **No persistent disk on Render's free tier.** Uploaded files and history are lost when the service restarts
- **Gemini free-tier quota.** `gemini-2.5-flash` allows about 20 requests/day and 5 requests/minute on the free tier. Check your limits at https://aistudio.google.com/app/apikey
- **Complex queries.** Multi-table joins with ambiguous column names are the most likely to need a rephrased question
- **SQLite only**

---

## Roadmap

- [ ] **Schema RAG** — retrieve only the relevant tables (keyword scoring plus foreign-key expansion) so large databases don't flood the prompt
- [ ] Per-session database isolation
- [ ] Export results as CSV
- [ ] "Explain this query" button
- [ ] Persistent storage for uploads (S3 / Cloudflare R2)
- [ ] Authentication and per-user history
- [ ] Automatic model fallback when one Gemini model hits its quota

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `403 ... API key was reported as leaked` | Create a new key and update `GEMINI_API_KEY`. Never commit keys |
| `429` / quota errors | You hit the free-tier limit for that model. Wait for the daily reset or switch models |
| Site hangs after being idle | Render is waking up. Wait up to a minute |
| `PermissionError (WinError 5)` on upload | Make sure `shutil.copy2` is used, not `os.replace` |
| `export` / `xargs` not recognized | Those are bash commands. Use `run.bat` or `$env:GEMINI_API_KEY = "..."` in PowerShell |
| Truncated SQL | Raise `max_tokens` in `gemini.py` (set to 1024) |
| CORS errors | Check `allow_origins` in `main.py` |

---

## Author

Built by **Vishal Gore** · [GitHub @vsg2375](https://github.com/vsg2375)
