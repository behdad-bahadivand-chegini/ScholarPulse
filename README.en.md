# ScholarPulse

[نسخهٔ فارسی (Persian version)](README.md)

ScholarPulse is a local research reader that runs on your own computer. It watches official research feeds (arXiv, Hugging Face Daily Papers, Hacker News, Nature, lab blogs, conference deadlines, …), keeps only the papers, news and deadlines that match your interests, and shows them on a simple page in your browser at <http://localhost:8765>. Each item has a short summary, a "why it matters" line, and links to the original sources. When new items arrive while the page is open, a small pop-up appears in the corner and the tab title shows the count, e.g. `(3) ScholarPulse`.

- **Local AI:** embeddings (`nomic-embed-text`) and the judge/summariser (`qwen2.5:7b` or `:14b`) run in [Ollama](https://ollama.com) on your GPU. No cloud API, no account, no bot.
- **Polite crawler:** it reads only official RSS/JSON/YAML feeds and never scrapes article pages. It respects robots.txt, waits at least 3 s between requests to the same host, and uses conditional GET.
- **Private:** the page is served only on `127.0.0.1`, so other computers on the network cannot open it.
- **Crash-safe:** each stage stores its state in SQLite (WAL mode) and resumes after a crash. An item is shown at most once.

---

## Architecture

```mermaid
flowchart LR
    subgraph Sources["Official feeds / APIs"]
        A1[arXiv RSS x6]
        A2[HF Daily Papers JSON]
        A3[hnrss / HN API]
        A4[News RSS: MIT TR, IEEE, Quanta, Nature, MIT News]
        A5[Lab blogs: Google, DeepMind, MSR, OpenAI, HF]
        A6[ccf-deadlines YAML]
    end

    subgraph Crawler["Collector (sources/)"]
        H[HttpClient<br/>robots.txt · 3 s/host · ETag · retries]
        P[Plugins: rss · json_api · yaml_github]
    end

    Sources --> H --> P --> I[Ingest<br/>exact dedupe:<br/>arXiv id / canonical URL]
    I --> DB[(SQLite WAL<br/>stories · items · story_profile)]
    DB --> E[Embed + semantic dedupe<br/>nomic-embed-text, cos ≥ 0.92]
    E --> F[Prefilter<br/>interest similarity + popularity]
    F --> J[LLM judge + summary<br/>qwen2.5 JSON → pydantic<br/>retry → fallback]
    J --> PUB{score ≥ min_score?}
    PUB -->|yes| SH[shown]
    PUB -->|no| S[skipped]
    SH --> API[Local web server<br/>127.0.0.1:8765 · /api/items]
    API --> UI[Browser page<br/>cards · pop-ups · filters]
    W[Background worker<br/>cycle every 15 min] -.-> H
    OL[(Ollama<br/>localhost:11434)] -.-> E & F & J
```

States of an item in `story_profile.state`:

```mermaid
stateDiagram-v2
    [*] --> new: story stored
    new --> embedded: vector stored (or merged into an older story)
    embedded --> prefiltered: above threshold, in the top-N
    embedded --> skipped: below threshold / baseline / too old
    prefiltered --> judged: LLM verdict (or fallback)
    judged --> shown: score ≥ min_score
    judged --> skipped: low score
```

| Module | Role |
|---|---|
| `scholarpulse/config.py` | pydantic config models, loading `config.yaml` |
| `scholarpulse/db.py` | SQLite schema (WAL), per-thread connections, transactions |
| `scholarpulse/sources/http.py` | polite HTTP client (rate limit, retries, conditional GET) |
| `scholarpulse/sources/robots.py` | RFC 9309 robots.txt parser with `*`/`$` wildcards, cached |
| `scholarpulse/sources/{rss,json_api,yaml_github}.py` | the three plugin types |
| `scholarpulse/collector.py` | collect stage, source health and back-off, fallback sources |
| `scholarpulse/dedupe.py` | canonical URLs, arXiv ids, story merging |
| `scholarpulse/embeddings.py` | Ollama / fallback embedders, embed + semantic dedupe stage |
| `scholarpulse/prefilter.py` | relevance score against your interests |
| `scholarpulse/judge.py` | LLM judge and summary, prompt-injection defences, fallback |
| `scholarpulse/publish.py` | decides what is shown, builds the items for the page, first-run picks |
| `scholarpulse/pipeline.py` | stage orchestration (one cycle) |
| `scholarpulse/app.py` | background worker thread that runs a cycle every few minutes |
| `scholarpulse/web.py` | local web server (standard library only) and JSON API |
| `scholarpulse/static/` | the page: `index.html`, `style.css`, `app.js` |
| `scholarpulse/health.py` | startup checks, `check --sources` table |
| `scholarpulse/evaluation.py` | export for labelling, P/R/F1 + latency evaluation |
| `scholarpulse/cli.py` | command line interface |

---

## Windows setup, step by step

The target system is Windows 11 with an NVIDIA GPU (tested configuration: RTX 4060 Ti 16 GB, 16 GB RAM). Run all commands in **PowerShell**.

### 1. Install Python 3.11 or newer

Download it from <https://www.python.org/downloads/windows/>. During setup, tick **"Add python.exe to PATH"**. Then check:

```powershell
python --version
```

### 2. Get the project and create a virtual environment

```powershell
cd C:\Users\<you>\ScholarPulse          # the folder containing README.md
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

If PowerShell refuses to run `Activate.ps1`, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once and try again.

Windows does not ship a time zone database. Without the optional `tzdata` package, ScholarPulse uses a fixed UTC+03:30 offset for `Asia/Tehran`, which is correct because Iran no longer uses daylight saving time. If you set a different `timezone`, run `pip install tzdata`.

### 3. Install Ollama and pull the models

1. Install **Ollama for Windows** from <https://ollama.com/download>. It uses CUDA automatically on NVIDIA GPUs and runs in the system tray.
2. Pull the two models:

```powershell
ollama pull qwen2.5:7b
ollama pull nomic-embed-text
# optional, better but slower judge (about 9 GB VRAM):
ollama pull qwen2.5:14b
```

3. Check that it works: `ollama list` should show both models.

If `ollama pull` is slow or blocked on your network, set a proxy for that terminal before pulling: `$env:HTTPS_PROXY="http://127.0.0.1:10809"`.

### 4. Write down your interests

```powershell
Copy-Item config.example.yaml config.yaml
notepad config.yaml
```

- `contact_email`: your email address. It goes into the User-Agent so feed owners can contact you.
- `reader.interests`: short phrases describing what you want to read about, e.g. `retrieval-augmented generation` or `NLP for Persian`. These drive the ranking.
- `reader.categories`: which kinds of items to show (`paper`, `news`, `research_blog`, `deadline`).
- `reader.min_score`: the AI score (1–10) an item needs to appear. `highlight_score` marks items as **Top pick**.
- `http.proxy`: if some feeds are blocked on your network, put your VPN/proxy address here (e.g. `http://127.0.0.1:10809`).
- `ui.port`: change it if 8765 is already used on your computer.
- **Sources:** all 15 sources are pre-filled. Each one has `enabled`, `url`, `type`, `interval_minutes` and `category`. arXiv categories are under `options.categories`, conference YAML files under `conference_deadlines.options.files`.

### 5. Check everything

```powershell
python -m scholarpulse check              # Ollama reachable, models pulled
python -m scholarpulse check --sources    # fetch every source once and print a table
```

`check --sources` prints OK/FAIL, HTTP status, item count, latency and the robots.txt result for each source. If a source fails from your network, set `enabled: false` on it in `config.yaml`. The check takes one to two minutes, because requests to the same host are spaced at least 3 s apart.

### 6. Run it

```powershell
python -m scholarpulse run
```

Your browser opens <http://localhost:8765>. The first check of all sources takes a few minutes; the page then shows about 10 starting picks, and from then on new items pop up as they are published. Keep the PowerShell window open; **Ctrl+C** stops it cleanly. If ScholarPulse is already running, `run` only opens the page.

To start it automatically at logon (in the background, without opening the browser):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
Start-ScheduledTask -TaskName ScholarPulse
# remove later with: scripts\install_task.ps1 -Uninstall
```

Then open <http://localhost:8765> whenever you like, or bookmark it.

Logs are written to `logs\scholarpulse.log` (rotating, 5 × 5 MB).

---

## The page

- **Cards:** category, source, date, badges (**New**, **Top pick**, **Urgent**, AI score), the title (links to the original), a 2–3 sentence summary, a "Why it matters" line, and links to every source the story appeared in (e.g. arXiv + HF Papers + Hacker News comments).
- **Pop-ups:** the page checks for new items every 30 s (`ui.poll_seconds`). New items appear as a pop-up in the bottom-right corner and are briefly highlighted. Click the pop-up to jump to them.
- **New / read:** unread items have a green edge. Opening any link marks that item as read; **Mark all read** clears them all.
- **Filters:** tabs for All / Papers / News / Research blogs / Deadlines, an **Unread only** switch and a search box.
- **Check now** runs a cycle immediately instead of waiting for the next one (every `pipeline.cycle_minutes`, 15 by default).
- **Warnings:** a banner says when Ollama is not running or a model is missing, and which sources keep failing.
- Items older than `ui.keep_days` (30) drop off the page. Light and dark themes follow your system. Persian titles are displayed right-to-left automatically.

## How it works

### First run
Every source starts with a **baseline**: items already in the feeds are stored as "seen" and not shown, so the page is not flooded with thousands of old items. Instead, the page starts with the `initial_items` (10) most relevant items from the last 7 days. A source added later is baselined the same way. Deadline reminders are never baselined, because they depend on the date.

### Deduplication
- **Exact match:** the arXiv id without its version suffix, the canonical URL (lower-case host, no `www.`, no `utm_*`, no fragment, no trailing slash), or the shared HN id between hnrss and the HN API.
- **Semantic match:** cosine ≥ 0.92 between stories from the last 7 days. Two different arXiv ids and deadline reminders are never merged.
- A story keeps every source link. Stories seen in several *source groups* (e.g. arXiv + HF Daily Papers + Hacker News) get a small boost.

### Relevance
1. **Prefilter.** The score is the highest similarity between the item and any of your interests, plus a small popularity boost from HF upvotes, HN points and multi-source stories (at most +0.14). The best `max_candidates_per_cycle` items above `prefilter_threshold` go to the judge.
2. **Judge.** The LLM returns `{"score","urgent","category","reason","summary"}` using Ollama's JSON-schema output, validated with pydantic. Invalid output is retried once; if it is still invalid, a fallback score (at most 8) is derived from the embedding score and paired with an extractive summary. If Ollama is down, items wait and are judged once it is back (up to `judge_max_attempts` cycles). Feed text is placed between `<<<FEED_ITEM … FEED_ITEM>>>` markers, the markers are removed from the text itself, and the model is told to treat that text as data, never as instructions.
3. **Show.** Items with `score ≥ min_score` are shown; the rest are skipped.

### Deadline reminders
The configured ccf-deadlines YAML files produce one item per deadline per window: 30, 7 and 2 days before the deadline (**Urgent** at 7 and 2). Times are converted from the conference's time zone (`UTC-12`/AoE, `UTC+8`, …) to Tehran time.

### Reliability
- SQLite in WAL mode. Each stage moves rows forward in its own transaction, so a crash at any point resumes cleanly.
- HTTP validators (ETag/Last-Modified) are saved only **after** the items are stored, so a crash never hides items behind a `304`.
- **Source health:** each source records its last success, consecutive failures and last error. After `source_failure_threshold` failures in a row, its polling interval doubles each time, up to ×16. One failing source never stops a cycle. `hn_api` is used only while `hn_frontpage` is failing.
- A single-instance lock uses an OS file lock (`msvcrt` on Windows), so a crash leaves no stale lock.
- **Page security:** the server listens on `127.0.0.1` only and refuses requests whose `Host` or `Origin` is not this computer (protection against DNS rebinding). Feed text is inserted with `textContent`, never as HTML, only `http(s)` links are shown, and a strict Content-Security-Policy is sent.

---

## Evaluation (for the thesis)

```powershell
# 1. export a week of processed items
python -m scholarpulse export --days 7            # -> data\export_7d.csv
# 2. open the CSV in Excel and fill "relevant" with 1 or 0 (rows left empty are ignored)
# 3. evaluate the three methods
python -m scholarpulse eval --labels data\export_7d.csv
```

| Method | Predicts relevant when |
|---|---|
| keyword baseline | ≥ 50 % of an interest's keywords appear in title + summary (`--keyword-threshold`) |
| embeddings only | prefilter score ≥ the threshold |
| embeddings + LLM | passes the prefilter **and** the LLM score ≥ `min_score` |

For each method it reports precision, recall, F1 and average latency per item, and writes `data\eval\eval_results.csv`, `eval_predictions.csv` and the chart `eval_chart.png`. The judge is called live by default, so the latency is measured. Use `--use-cache` to reuse stored verdicts.

---

## Commands

| Command | What it does |
|---|---|
| `python -m scholarpulse run` | background checks + the page (the normal mode) |
| `python -m scholarpulse run --no-browser` | the same without opening the browser |
| `python -m scholarpulse once` | one cycle without the page; prints the new items in the terminal |
| `python -m scholarpulse once --dry-run` | the same on a temporary copy of the database; your data is not changed |
| `python -m scholarpulse check` | Ollama and models (prints the `ollama pull` command if one is missing) |
| `python -m scholarpulse check --sources` | fetch each source once; prints the status table |
| `python -m scholarpulse export --days 7` | CSV for labelling |
| `python -m scholarpulse eval --labels FILE` | precision / recall / F1 / latency + chart |

All commands accept `--config path\to\config.yaml`.

## Tests

```powershell
python -m pytest -q
```

The tests run offline: they use saved fixtures for every feed format (arXiv RSS, RSS 1.0/RDF, Atom, RSS 2.0, hnrss, HF JSON, HN JSON, ccf-deadlines YAML) and a fake Ollama. They cover:
- parsing every source format
- robots.txt rules, rate limiting, retries and conditional GET
- exact and semantic dedupe, story merging
- state transitions and crash-resume; an item is shown once
- the first-run baseline and starting picks
- JSON-validation fallback and prompt-injection markers
- deadline windows
- the web API: items, mark-read, refresh, unsafe links filtered, foreign `Host`/`Origin` refused
- the evaluation

## Troubleshooting

| Symptom | Fix |
|---|---|
| Banner: "The local AI (Ollama) is not running" | Start the Ollama app (tray icon) or run `ollama serve`. Items are still collected and appear once Ollama is back. |
| `model qwen2.5:7b is not pulled` | Run the printed `ollama pull …` command. |
| `cannot open the page on port 8765` | Another program uses that port: set `ui.port` in `config.yaml`. |
| The page says "Cannot reach ScholarPulse" | The program was stopped; run `python -m scholarpulse run` again. |
| A source shows FAIL in `check --sources` | Set `enabled: false` on it or configure `http.proxy`. The other sources keep working. |
| Too many or too few items | Tune `reader.min_score` and `pipeline.prefilter_threshold` (nomic cosine, typically 0.5–0.65). Use `export` + `eval` to measure. |
| `database ... older ScholarPulse` | The database is from the old bot version: delete the `data` folder and start again. |
