

[نسخهٔ فارسی (Persian version)](README.md)

# ScholarPulse
## A Local Intelligent Agent for Research Monitoring and Prioritization

[Research note](paper/article.md) · [PDF](paper/ScholarPulse.pdf) · [Reproduction and results](paper/)

**ScholarPulse** is a locally running research monitoring system designed to collect, analyze, and prioritize scientific publications and research-related information automatically.

The application continuously monitors multiple research sources, including arXiv, Hugging Face Daily Papers, Hacker News, scientific publications, research laboratory blogs, and conference deadlines.

Its primary objective is to reduce the time researchers spend monitoring multiple information sources and help them identify publications and developments relevant to their research interests.

After collecting information, ScholarPulse removes duplicates, evaluates the relevance of each item against the user's research interests, and uses locally running AI models to assess and summarize selected content.

The resulting information is presented through a lightweight local web dashboard available at:

`http://localhost:8765`

Each published item includes a title, source, short summary, an explanation of why it matters, and links to the original material.

When new items arrive while the dashboard is open, a notification appears in the corner of the page. The number of new items is also displayed in the browser tab title, for example: `(3) ScholarPulse`.

---

## 1. Main Objectives and Features

### 1.1. Local AI Processing

All AI-related operations, including text embeddings, semantic relevance analysis, LLM-based evaluation, and summarization, are performed locally through [Ollama](https://ollama.com).

The primary models are:

- `nomic-embed-text`: Generates semantic text embeddings.
- `Qwen3-4B`: Evaluates research relevance and generates summaries.
- `qwen2.5:14b`: An optional alternative for more capable, but generally slower, LLM evaluation.

The system does not depend on paid cloud AI APIs or external AI accounts. Research content is processed locally rather than being submitted to cloud-based language models.

Internet access is still required to retrieve information from external research feeds and APIs.

### 1.2. Polite and Responsible Data Collection

ScholarPulse retrieves information through official RSS feeds and APIs. It does not crawl or scrape full article pages.

The collection system follows several safeguards:

- Respects `robots.txt` rules.
- Maintains at least a three-second interval between consecutive requests to the same host.
- Uses conditional HTTP requests, including `ETag` and `Last-Modified`.
- Implements retries and exponential back-off when errors occur.

### 1.3. Privacy and Local Access

The web server listens exclusively on `127.0.0.1`. Therefore, other computers on the local network cannot directly access the dashboard.

AI processing is performed locally, without requiring research content to be sent to external AI services.

### 1.4. Reliability and Crash Recovery

The system uses SQLite with Write-Ahead Logging (WAL) to persist collected information and processing states.

Each processing stage records its state in the database, allowing the application to resume from the last successfully completed stage after an unexpected interruption.

Additional deduplication mechanisms prevent the same item from being published multiple times.

---

## 2. System Architecture

ScholarPulse consists of several independent components responsible for information collection, processing, evaluation, and presentation.

### 2.1. High-Level Architecture

Diagram labels remain in English to match the component names used in the source code.

```mermaid
flowchart LR
    subgraph Sources["Official Feeds / APIs"]
        A1["arXiv RSS x6"]
        A2["HF Daily Papers JSON"]
        A3["hnrss / HN API"]
        A4["News RSS: MIT TR, IEEE, Quanta, Nature, MIT News"]
        A5["Lab Blogs: Google, DeepMind, MSR, OpenAI, HF"]
        A6["ccf-deadlines YAML"]
    end

    subgraph Crawler["Collector (sources/)"]
        H["HttpClient<br/>robots.txt · 3 s/host · ETag · retries"]
        P["Plugins: RSS · JSON API · YAML GitHub"]
    end

    Sources --> H --> P --> I["Ingest<br/>Exact Deduplication:<br/>arXiv ID / Canonical URL"]

    I --> DB[("SQLite WAL<br/>stories · items · story_profile")]
    DB --> E["Embeddings + Semantic Deduplication<br/>nomic-embed-text · cosine ≥ 0.92"]
    E --> F["Prefilter<br/>Interest Similarity + Popularity"]
    F --> J["LLM Judge + Summary<br/>Qwen2.5 JSON → Pydantic<br/>Retry → Fallback"]
    J --> PUB{"Score ≥ min_score?"}

    PUB -->|Yes| SH["Shown"]
    PUB -->|No| S["Skipped"]

    SH --> API["Local Web Server<br/>127.0.0.1:8765 · /api/items"]
    API --> UI["Browser Dashboard<br/>Cards · Pop-ups · Filters"]

    W["Background Worker<br/>Cycle Every 15 Minutes"] -.-> H
    OL[("Ollama<br/>localhost:11434")] -.-> E
    OL -.-> F
    OL -.-> J
```

### 2.2. Information Processing Pipeline

Each collected item passes through the following processing stages:

1. **Collection:** Retrieves information from configured sources using RSS, JSON API, and YAML plugins.

2. **Ingestion and Exact Deduplication:** Checks identifiers and canonical URLs to prevent identical content from being stored multiple times.

3. **Embedding and Semantic Deduplication:** Converts text into semantic vectors and identifies content that is highly similar to previously collected items.

4. **Prefiltering:** Calculates the relevance of each item against the user's research interests and selects suitable candidates for further evaluation.

5. **LLM Judging and Summarization:** Uses a locally running language model to evaluate selected items and generate summaries and relevance explanations.

6. **Publishing:** Publishes items whose relevance scores meet or exceed the configured minimum score.

7. **Dashboard Presentation:** Delivers the processed information through a local web server and browser-based interface.

### 2.3. Item Processing States

To manage the processing lifecycle, each item's state is stored in the `story_profile.state` database field.

```mermaid
stateDiagram-v2
    [*] --> new: Story stored
    new --> embedded: Vector stored / merged
    embedded --> prefiltered: Above threshold and in top-N
    embedded --> skipped: Below threshold / baseline / too old
    prefiltered --> judged: LLM verdict or fallback
    judged --> shown: Score >= min_score
    judged --> skipped: Low score
```

These states make it possible to track processing progress and resume interrupted operations without restarting the entire pipeline.

---

## 3. Software Structure and Modules

The project follows a modular architecture in which each component has a clearly defined responsibility. This design makes individual components easier to maintain, test, and extend.

| Module | Responsibility |
|---|---|
| `scholarpulse/config.py` | Defines configuration models using Pydantic and loads `config.yaml`. |
| `scholarpulse/db.py` | Manages the SQLite database, WAL mode, thread-specific connections, and transactions. |
| `scholarpulse/sources/http.py` | Handles HTTP requests, rate limiting, retries, and conditional requests. |
| `scholarpulse/sources/robots.py` | Parses `robots.txt` according to RFC 9309, including `*` and `$` pattern support and caching. |
| `scholarpulse/sources/{rss,json_api,yaml_github}.py` | Implements the three source plugin types. |
| `scholarpulse/collector.py` | Manages information collection, source health, back-off, and fallback sources. |
| `scholarpulse/dedupe.py` | Handles URL canonicalization, arXiv identifiers, and duplicate story merging. |
| `scholarpulse/embeddings.py` | Integrates with Ollama, generates semantic embeddings, and performs semantic deduplication. |
| `scholarpulse/prefilter.py` | Calculates relevance scores and selects candidate items. |
| `scholarpulse/judge.py` | Implements LLM-based evaluation, summarization, prompt-injection protection, and fallback handling. |
| `scholarpulse/publish.py` | Determines which items should be published and prepares dashboard data. |
| `scholarpulse/pipeline.py` | Coordinates the individual processing stages within each cycle. |
| `scholarpulse/app.py` | Manages background execution and schedules processing cycles. |
| `scholarpulse/web.py` | Implements the local web server and JSON-based API. |
| `scholarpulse/static/` | Contains the frontend files: `index.html`, `style.css`, and `app.js`. |
| `scholarpulse/health.py` | Implements application health checks and source diagnostics. |
| `scholarpulse/evaluation.py` | Prepares evaluation datasets and calculates Precision, Recall, F1, and latency. |
| `scholarpulse/cli.py` | Provides the command-line interface and application commands. |

---

## 4. Information Sources

ScholarPulse collects information from multiple scientific and research-oriented sources.

The selected sources aim to cover scientific publications, technology developments, laboratory research, and academic opportunities.

The initial configuration includes:

| Source Category | Examples | Information Type |
|---|---|---|
| Scientific publications | arXiv | New research papers across multiple scientific disciplines |
| Daily research papers | Hugging Face Daily Papers | Selected and highlighted AI research papers |
| Technology news and discussions | Hacker News / hnrss | Technology-related news and research discussions |
| Scientific publications and media | MIT Technology Review, IEEE, Quanta, Nature, MIT News | Scientific developments and research news |
| Research laboratory blogs | Google, DeepMind, Microsoft Research, OpenAI, Hugging Face | Research updates and laboratory announcements |
| Conference deadlines | ccf-deadlines | Paper submission deadlines and important conference dates |

The initial configuration contains 15 predefined sources.

Each source can be individually enabled or disabled, and its URL, source type, retrieval interval, and category can be modified through `config.yaml`.

---

## 5. Relevance Detection and Prioritization

One of ScholarPulse's central components is its ability to identify information relevant to the user's research interests.

For this purpose, the system uses a two-stage process consisting of semantic prefiltering followed by LLM-based evaluation.

### 5.1. Duplicate Detection

ScholarPulse uses two complementary approaches to prevent duplicate content.

**A. Exact Deduplication**

At this stage, identifiers and URLs are checked using the following rules:

- arXiv identifiers are compared without considering version suffixes.
- Canonical URLs are normalized by removing unnecessary differences, including `www`, tracking parameters such as `utm_*`, URL fragments, and trailing slashes.
- Shared Hacker News identifiers are used to recognize the same stories received through hnrss and the official Hacker News API.

**B. Semantic Deduplication**

Semantic embeddings are compared using cosine similarity.

When the cosine similarity between two items is greater than or equal to `0.92`, they are considered highly similar and may be merged into a single story.

This comparison is performed against items from the previous seven days.

Different arXiv identifiers and conference deadline reminders are excluded from semantic merging.

When an item appears in multiple sources, all associated source links are preserved.

Additionally, items appearing across multiple source groups, such as arXiv, Hugging Face Daily Papers, and Hacker News, can receive a small relevance boost.

### 5.2. Stage One: Semantic Prefiltering

First, collected items are converted into semantic vectors using `nomic-embed-text`.

The system then calculates the similarity between each item and the user's configured research interests.

The initial relevance score is based on the highest similarity between the item and any one of the user's interests.

A limited popularity bonus is also applied using information such as:

- Hugging Face votes.
- Hacker News scores.
- The appearance of the same item across multiple source groups.

The maximum popularity bonus is `0.14`.

Finally, only a limited number of items exceeding `prefilter_threshold` are selected for further LLM evaluation.

The maximum number of candidates processed per cycle is configurable through `max_candidates_per_cycle`.

### 5.3. Stage Two: LLM-Based Evaluation and Summarization

Items selected during prefiltering are evaluated by a locally running language model, such as `qwen2.5:7b`.

The model is expected to return a structured response containing the following fields:

```json
{
  "score": 8,
  "urgent": false,
  "category": "paper",
  "reason": "A concise explanation of its relevance.",
  "summary": "A short summary of the research."
}
```

The response is validated using Pydantic to ensure that its structure and data types match the expected schema.

If the model generates an invalid response, it is prompted again once.

If the second response is also invalid, the system uses a fallback mechanism: a score is estimated from semantic similarity, and an extractive summary is generated.

If Ollama becomes unavailable, items are not discarded. Instead, they remain pending and can be evaluated during subsequent processing cycles.

These retries continue up to the configured `judge_max_attempts` limit.

To reduce the risk of prompt injection, collected feed content is enclosed within dedicated markers. The model is explicitly instructed to treat this content as input data rather than executable instructions.

### 5.4. Final Publishing Decision

After evaluation, each item's score is compared against `reader.min_score`.

Items with scores greater than or equal to the configured minimum are published to the dashboard.

Other items are marked as `skipped`.

Items whose scores reach or exceed `highlight_score` receive the **Top Pick** label.

---

## 6. Conference Deadline Monitoring

ScholarPulse also supports monitoring academic conference deadlines.

Deadline information is collected from configured YAML files associated with the `ccf-deadlines` project.

For each deadline, the system generates three separate reminders:

- 30 days before the deadline.
- 7 days before the deadline.
- 2 days before the deadline.

Reminders at 7 days and 2 days are marked as **Urgent**.

Since conferences may operate in different time zones, deadline timestamps are converted from the conference's configured time zone to Tehran time.

Supported examples include AoE (`UTC-12`) and `UTC+8`.

Deadline reminders are excluded from the initial baseline mechanism because they are date-sensitive. This prevents important upcoming deadlines from being ignored simply because they already exist in the source feed during the first application run.

---

## 7. User Interface and Interaction

ScholarPulse provides access to its functionality through a local web server and browser-based dashboard.

Default address:

`http://localhost:8765`

### 7.1. Research Item Cards

Each published item is displayed as an independent card containing:

- Item category.
- Source name and publication date.
- Title linked to the original source.
- New, Top Pick, and Urgent labels.
- AI-generated relevance score.
- A two-to-three-sentence summary.
- A short explanation titled **Why it matters**.
- Links to other sources reporting the same story.

### 7.2. New Item Notifications

The dashboard checks for new items every 30 seconds through the local API.

When new content arrives, a small notification appears in the bottom-right corner of the page.

New cards are also briefly highlighted to make them easier to identify.

The number of new items is displayed in the browser tab title.

### 7.3. Read and Unread Management

Unread items are marked with a green border.

Opening an item's link marks that item as read.

The **Mark all read** button allows the user to mark all items as read at once.

### 7.4. Filtering and Search

The dashboard includes several filtering and search options:

- **All:** Displays all items.
- **Papers:** Displays scientific papers.
- **News:** Displays news articles.
- **Research Blogs:** Displays research blog posts.
- **Deadlines:** Displays conference deadlines.
- **Unread Only:** Displays unread items.
- **Search:** Searches through collected items.

### 7.5. Manual Processing

The **Check now** button allows users to trigger a new processing cycle without waiting for the next scheduled cycle.

The default automated processing interval is 15 minutes and can be changed through the configuration file.

### 7.6. System Status Monitoring

A status banner at the top of the dashboard displays important system warnings.

These include:

- Ollama is not running.
- A required AI model is missing.
- One or more information sources are experiencing consecutive failures.

Items older than the configured `ui.keep_days` value are removed from the dashboard. The default retention period is 30 days.

The interface automatically follows the operating system's light or dark theme settings.

Right-to-left (RTL) rendering is also supported for Persian titles and content.

---

## 8. Data Management and System Reliability

SQLite with Write-Ahead Logging (WAL) is used to store collected information and processing states.

Each processing stage records its state within its own transaction. This minimizes unnecessary reprocessing and helps prevent information loss.

### 8.1. HTTP Request Management

HTTP validators such as `ETag` and `Last-Modified` are saved only after successfully storing the corresponding items.

This ordering is important.

If HTTP validators were stored before the items themselves, an interruption could occur after receiving new content but before saving it.

On the next request, the server might return `304 Not Modified`, causing the application to miss information that had never been stored.

### 8.2. Source Failure Management

The system maintains health information for each source, including:

- Last successful retrieval time.
- Number of consecutive failures.
- Most recent error.

After reaching `source_failure_threshold`, the retrieval interval for that source is progressively increased through exponential back-off, up to 16 times the original interval.

An individual source failure never stops the entire processing cycle.

Additionally, `hn_api` is used as a fallback when `hn_frontpage` fails.

### 8.3. Single-Instance Protection

ScholarPulse uses an operating-system file lock to prevent multiple application instances from running simultaneously.

On Windows, this mechanism is implemented using `msvcrt`.

This also prevents stale application locks from remaining after an unexpected crash.

### 8.4. Local Server Security

The web server listens exclusively on `127.0.0.1`.

Additional security measures include:

- Rejecting requests with invalid or foreign `Host` and `Origin` headers.
- Validating host information to reduce DNS rebinding risks.
- Rendering collected feed content through `textContent` rather than inserting it as raw HTML.
- Allowing only `HTTP` and `HTTPS` links.
- Applying a restrictive Content Security Policy (CSP).

---

## 9. Evaluation and Performance Measurement

An independent evaluation module is included to measure the effectiveness of the relevance detection system.

The objective is to compare three different approaches to identifying research content relevant to the user's interests:

1. Keyword-based baseline.
2. Embedding-only approach.
3. Combined Embedding + LLM approach.

### 9.1. Evaluation Methods

| Method | Relevance Prediction Criteria |
|---|---|
| Keyword Baseline | At least 50% of the keywords associated with an interest appear in the item's title and summary. |
| Embedding Only | The prefilter relevance score meets or exceeds the configured threshold. |
| Embedding + LLM | The item passes prefiltering and receives an LLM score greater than or equal to `min_score`. |

### 9.2. Evaluation Procedure

First, processed items from a specified time period are exported to a CSV file.

The evaluator then manually labels each item using the `relevant` column:

- `1`: Relevant.
- `0`: Not relevant.

Rows without labels are ignored during evaluation.

After labeling, all three methods are evaluated against the same dataset.

### 9.3. Evaluation Metrics

The following metrics are calculated:

- **Precision:** The proportion of items predicted as relevant that are actually relevant.
- **Recall:** The proportion of all relevant items that the system successfully identifies.
- **F1-Score:** The harmonic mean of Precision and Recall.
- **Average Latency:** The average processing time required per item.

By default, the LLM is called live during evaluation so that actual processing latency can be measured.

The `--use-cache` option allows previously stored LLM judgments to be reused.

The evaluation process generates the following files:

- `data/eval/eval_results.csv`
- `data/eval/eval_predictions.csv`
- `data/eval/eval_chart.png`

### 9.4. Evaluation Commands

```powershell
# 1. Export processed items from the previous seven days
python -m scholarpulse export --days 7

# 2. Open the CSV file and manually complete
#    the "relevant" column with 0 or 1.

# 3. Run the evaluation
python -m scholarpulse eval --labels data\export_7d.csv
```

---

## 10. Installation and Setup on Windows

The target operating system is Windows 11.

The reference development configuration includes:

- NVIDIA RTX 4060 Ti with 16 GB VRAM.
- 16 GB system RAM.
- Python 3.11 or newer.

All commands in this section should be executed in PowerShell.

### 10.1. Install Python

Download Python 3.11 or newer from the official website:

https://www.python.org/downloads/windows/

During installation, enable the **Add python.exe to PATH** option.

Verify the installation:

```powershell
python --version
```

### 10.2. Set Up the Project and Virtual Environment

Navigate to the project directory and create a virtual environment:

```powershell
cd C:\Users\<your-user-name>\ScholarPulse

python -m venv .venv

.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip

pip install -r requirements.txt
```

If PowerShell prevents execution of the activation script, run the following command once:

```powershell
Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
```

Then activate the virtual environment again.

**Time zone note:** Windows does not include the IANA time zone database in the same way as many Unix-based systems.

If the optional `tzdata` package is not installed, ScholarPulse uses a fixed UTC+03:30 offset for `Asia/Tehran`.

This is appropriate for Tehran because Iran no longer observes daylight saving time.

If another time zone is configured, install:

```powershell
pip install tzdata
```

### 10.3. Install Ollama and Download the Models

Download and install the Windows version of Ollama:

https://ollama.com/download

Ollama provides the local model runtime and can use CUDA acceleration on supported NVIDIA GPUs.

After installation, download the required models:

```powershell
ollama pull qwen2.5:7b

ollama pull nomic-embed-text

# Optional: more capable but slower evaluation model
ollama pull qwen2.5:14b
```

Verify the installed models:

```powershell
ollama list
```

If model downloads are blocked or unusually slow because of network restrictions, configure a proxy for the current PowerShell session:

```powershell
$env:HTTPS_PROXY="http://127.0.0.1:10809"
```

### 10.4. Configure Research Interests

Copy the example configuration:

```powershell
Copy-Item config.example.yaml config.yaml

notepad config.yaml
```

The most important configuration parameters are:

| Parameter | Description |
|---|---|
| `contact_email` | User email address included in the HTTP User-Agent. |
| `reader.interests` | Short descriptions of the user's research interests. |
| `reader.categories` | Categories to publish, such as `paper`, `news`, `research_blog`, and `deadline`. |
| `reader.min_score` | Minimum relevance score required for publication, between 1 and 10. |
| `highlight_score` | Score threshold for receiving the Top Pick label. |
| `http.proxy` | Optional proxy address for accessing restricted sources. |
| `ui.port` | Web server port. The default value is 8765. |

For example, research interests can be configured as follows:

```yaml
reader:
  interests:
    - retrieval-augmented generation
    - NLP for Persian
    - large language models
    - AI safety
```

The 15 predefined sources can also be managed through this configuration file.

Each source includes parameters such as:

- `enabled`
- `url`
- `type`
- `interval_minutes`
- `category`

arXiv categories are defined under `options.categories`.

Conference deadline YAML files are configured under `conference_deadlines.options.files`.

### 10.5. Verify the Installation and Sources

First, check whether Ollama is running and whether the required models are installed:

```powershell
python -m scholarpulse check
```

Then verify the configured information sources:

```powershell
python -m scholarpulse check --sources
```

This command checks each source and displays:

- Connection status (OK / FAIL).
- HTTP response code.
- Number of retrieved items.
- Response latency.
- `robots.txt` access status.

Because requests to the same host are rate-limited, this check may take approximately one to two minutes.

If a particular source fails, it can be disabled through `config.yaml`.

A failure in one source does not prevent other sources from continuing to operate.

### 10.6. Run the Application

To start ScholarPulse:

```powershell
python -m scholarpulse run
```

The application opens the browser at:

`http://localhost:8765`

During the first run, the initial source checks and processing may take several minutes.

After the initial baseline process finishes, the dashboard displays approximately 10 relevant items from the previous seven days.

The application then continues monitoring sources in the background using the default 15-minute processing interval.

To stop the application gracefully, press `Ctrl+C`.

If ScholarPulse is already running, executing `run` again simply opens the dashboard.

### 10.7. Run Automatically at Windows Login

ScholarPulse can be configured to run automatically in the background without opening a browser.

Use the following commands:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1

Start-ScheduledTask -TaskName ScholarPulse
```

To remove the scheduled task later:

```powershell
scripts\install_task.ps1 -Uninstall
```

After activation, the application will run in the background, and the dashboard can be opened through the browser whenever needed.

Application logs are written to:

`logs\scholarpulse.log`

Log rotation is enabled, with up to five files of five megabytes each.

---

## 11. Command-Line Interface

In addition to the graphical dashboard, ScholarPulse provides a command-line interface (CLI).

| Command | Description |
|---|---|
| `python -m scholarpulse run` | Starts the application and local dashboard. |
| `python -m scholarpulse run --no-browser` | Starts the application without opening the browser. |
| `python -m scholarpulse once` | Executes one processing cycle without the dashboard and prints new items in the terminal. |
| `python -m scholarpulse once --dry-run` | Runs a test cycle using a temporary database without modifying the main database. |
| `python -m scholarpulse check` | Checks Ollama availability and required models. |
| `python -m scholarpulse check --sources` | Checks configured information sources. |
| `python -m scholarpulse export --days 7` | Exports processed items from a specified time period. |
| `python -m scholarpulse eval --labels FILE` | Evaluates the system and calculates performance metrics. |

All commands support the following option for specifying a custom configuration file:

```powershell
--config path\to\config.yaml
```

---

## 12. Software Testing

ScholarPulse includes an automated test suite implemented using Pytest.

The tests run without an internet connection. Stored feed samples and a mocked Ollama implementation are used to simulate external dependencies.

The following source formats are covered:

- arXiv RSS.
- RSS 1.0 / RDF.
- Atom.
- RSS 2.0.
- hnrss.
- Hugging Face JSON.
- Hacker News JSON.
- ccf-deadlines YAML.

Additional test coverage includes:

- Parsing different information source formats.
- `robots.txt` rules.
- Request rate limiting and retry mechanisms.
- Conditional HTTP requests.
- Exact and semantic deduplication.
- Merging stories from multiple sources.
- State transitions and crash recovery.
- Prevention of duplicate publication.
- Initial baseline behavior.
- Initial item selection.
- LLM JSON response validation.
- Fallback behavior for invalid model outputs.
- Prompt injection protection.
- Conference deadline calculations.
- Web API functionality.
- Read-state management.
- Removal of unsafe links.
- Rejection of foreign `Host` and `Origin` requests.
- Evaluation metrics.

Run the test suite using:

```powershell
python -m pytest -q
```

---

## 13. Troubleshooting

| Problem | Solution |
|---|---|
| `The local AI (Ollama) is not running` | Start Ollama from the system tray or run `ollama serve` in the terminal. Collection continues, and items can be evaluated when Ollama becomes available again. |
| `model qwen2.5:7b is not pulled` | Run `ollama pull qwen2.5:7b`. |
| The dashboard cannot open on port 8765. | Another application may already be using the port. Change `ui.port` in `config.yaml`. |
| `Cannot reach ScholarPulse` | The application may have stopped. Run `python -m scholarpulse run` again. |
| A source shows FAIL in `check --sources`. | Check network connectivity and proxy settings, or disable that source using `enabled: false`. |
| Too many or too few items are displayed. | Adjust `reader.min_score` and `pipeline.prefilter_threshold`. For the nomic embedding model, values around 0.5–0.65 can serve as initial experimental thresholds. |
| `database ... older ScholarPulse` | The database belongs to an older version. Back up any existing data if needed, remove the `data` directory, and start the application again. |

---

## 14. Conclusion

ScholarPulse is designed to simplify the process of monitoring scientific research and identifying relevant academic information.

By combining automated information collection, semantic embeddings, duplicate detection, LLM-based evaluation, and a local dashboard, the system provides an integrated workflow for research discovery and prioritization.

The project focuses on three main principles:

**1. Personalization**

Research content is selected and prioritized according to the user's individual research interests.

**2. Independence and Privacy**

AI processing takes place locally, reducing dependence on cloud-based AI services and external APIs.

**3. Measurable Evaluation**

The system provides an evaluation framework for comparing different relevance detection approaches using established machine learning metrics.

Ultimately, ScholarPulse aims to go beyond a conventional news aggregator and become a local intelligent research assistant: a system that does not simply collect large amounts of information, but attempts to identify the most relevant content and make it easier for researchers to discover and access it.


| A source shows FAIL in `check --sources` | Set `enabled: false` on it or configure `http.proxy`. The other sources keep working. |
| Too many or too few items | Tune `reader.min_score` and `pipeline.prefilter_threshold` (nomic cosine, typically 0.5–0.65). Use `export` + `eval` to measure. |
| `database ... older ScholarPulse` | The database is from the old bot version: delete the `data` folder and start again. |
