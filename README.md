# ScholarPulse

[English version](README.en.md)

اسکالرپالس (ScholarPulse) یک برنامهٔ محلی برای دنبال‌کردن پژوهش است که روی رایانهٔ خودتان اجرا می‌شود. این برنامه خوراک‌های رسمی پژوهشی (arXiv، Hugging Face Daily Papers، Hacker News، Nature، وبلاگ آزمایشگاه‌های پژوهشی، مهلت کنفرانس‌ها و …) را زیر نظر دارد، فقط مقاله‌ها، خبرها و مهلت‌هایی را که با علاقه‌مندی‌های شما جور است نگه می‌دارد و آن‌ها را در یک صفحهٔ سادهٔ مرورگر به نشانی <http://localhost:8765> نشان می‌دهد. هر مورد یک خلاصهٔ کوتاه، یک خط «چرا مهم است» و پیوند به منبع‌های اصلی دارد. اگر صفحه باز باشد و مورد تازه‌ای برسد، یک پنجرهٔ کوچک (pop-up) در گوشهٔ صفحه ظاهر می‌شود و عنوان زبانه تعداد موارد تازه را نشان می‌دهد، مثلاً `(3) ScholarPulse`.

- **هوش مصنوعی محلی:** بردارسازی متن (`nomic-embed-text`) و داوری و خلاصه‌سازی (`qwen2.5:7b` یا `:14b`) با [Ollama](https://ollama.com) روی کارت گرافیک خودتان انجام می‌شود. به هیچ API ابری، حساب کاربری یا رباتی نیاز نیست.
- **خزندهٔ مؤدب:** فقط خوراک‌های رسمی RSS/JSON/YAML خوانده می‌شوند و صفحه‌های کامل مقاله‌ها هرگز خزیده (scrape) نمی‌شوند. robots.txt رعایت می‌شود، بین دو درخواست به یک میزبان دست‌کم ۳ ثانیه فاصله است و از GET شرطی استفاده می‌شود.
- **خصوصی:** صفحه فقط روی `127.0.0.1` در دسترس است، پس رایانه‌های دیگرِ شبکه نمی‌توانند آن را باز کنند.
- **مقاوم در برابر خرابی:** هر مرحله وضعیت خود را در SQLite (حالت WAL) ذخیره می‌کند و پس از خرابی از همان‌جا ادامه می‌دهد. هر مورد حداکثر یک بار نمایش داده می‌شود.

---

## معماری

برچسب‌های نمودارها به انگلیسی مانده‌اند تا با نام‌های داخل کد یکی باشند.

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

وضعیت‌های هر مورد در `story_profile.state`:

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

| ماژول | نقش |
|---|---|
| `scholarpulse/config.py` | مدل‌های pydantic برای پیکربندی، خواندن `config.yaml` |
| `scholarpulse/db.py` | طرح‌وارهٔ SQLite (WAL)، اتصال جدا برای هر رشته (thread)، تراکنش‌ها |
| `scholarpulse/sources/http.py` | کلاینت HTTP مؤدب (محدودیت نرخ، تلاش دوباره، GET شرطی) |
| `scholarpulse/sources/robots.py` | تجزیه‌گر robots.txt مطابق RFC 9309 با پشتیبانی از `*` و `$`، همراه با کش |
| `scholarpulse/sources/{rss,json_api,yaml_github}.py` | سه نوع افزونهٔ منبع |
| `scholarpulse/collector.py` | مرحلهٔ گردآوری، سلامت منبع‌ها و عقب‌نشینی (back-off)، منبع‌های جایگزین |
| `scholarpulse/dedupe.py` | نشانی‌های متعارف، شناسه‌های arXiv، ادغام خبرها |
| `scholarpulse/embeddings.py` | بردارسازهای Ollama و جایگزین، مرحلهٔ بردارسازی و حذف تکراری معنایی |
| `scholarpulse/prefilter.py` | امتیاز ارتباط با علاقه‌مندی‌های شما |
| `scholarpulse/judge.py` | داور و خلاصه‌ساز LLM، دفاع در برابر تزریق پرامپت، حالت جایگزین |
| `scholarpulse/publish.py` | تصمیم دربارهٔ نمایش، ساختن موارد صفحه، گزینه‌های اجرای نخست |
| `scholarpulse/pipeline.py` | هماهنگی مرحله‌ها (یک چرخه) |
| `scholarpulse/app.py` | رشتهٔ پس‌زمینه که هر چند دقیقه یک چرخه اجرا می‌کند |
| `scholarpulse/web.py` | سرور وب محلی (فقط کتابخانهٔ استاندارد پایتون) و API از نوع JSON |
| `scholarpulse/static/` | خودِ صفحه: `index.html`، `style.css`، `app.js` |
| `scholarpulse/health.py` | بررسی‌های هنگام شروع، جدول `check --sources` |
| `scholarpulse/evaluation.py` | خروجی برای برچسب‌گذاری، ارزیابی P/R/F1 و تأخیر |
| `scholarpulse/cli.py` | رابط خط فرمان |

---

## راه‌اندازی در ویندوز، گام به گام

سیستم هدف ویندوز ۱۱ با کارت گرافیک NVIDIA است (پیکربندی آزموده‌شده: RTX 4060 Ti با ۱۶ گیگابایت حافظه و ۱۶ گیگابایت RAM). همهٔ فرمان‌ها را در **PowerShell** اجرا کنید.

### ۱. نصب پایتون ۳٫۱۱ یا جدیدتر

آن را از <https://www.python.org/downloads/windows/> دانلود کنید. هنگام نصب، گزینهٔ **"Add python.exe to PATH"** را تیک بزنید. سپس بررسی کنید:

```powershell
python --version
```

### ۲. دریافت پروژه و ساخت محیط مجازی

```powershell
cd C:\Users\<you>\ScholarPulse          # پوشه‌ای که README.md در آن است
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
```

اگر PowerShell اجازهٔ اجرای `Activate.ps1` را نداد، یک بار `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` را اجرا کنید و دوباره امتحان کنید.

ویندوز پایگاه‌دادهٔ منطقه‌های زمانی را همراه خود ندارد. اگر بستهٔ اختیاری `tzdata` نصب نباشد، اسکالرپالس برای `Asia/Tehran` از اختلاف ثابت UTC+03:30 استفاده می‌کند، که درست است چون ایران دیگر ساعت تابستانی ندارد. اگر `timezone` دیگری تنظیم کردید، `pip install tzdata` را اجرا کنید.

### ۳. نصب Ollama و دریافت مدل‌ها

1. **Ollama برای ویندوز** را از <https://ollama.com/download> نصب کنید. این برنامه روی کارت‌های NVIDIA خودبه‌خود از CUDA استفاده می‌کند و در سینی سیستم (system tray) اجرا می‌شود.
2. دو مدل را دریافت کنید:

```powershell
ollama pull qwen2.5:7b
ollama pull nomic-embed-text
# اختیاری؛ داور بهتر ولی کندتر (حدود ۹ گیگابایت حافظهٔ گرافیک):
ollama pull qwen2.5:14b
```

3. بررسی کنید که کار می‌کند: `ollama list` باید هر دو مدل را نشان دهد.

اگر `ollama pull` در شبکهٔ شما کند یا مسدود است، پیش از دریافت، برای همان پنجرهٔ ترمینال یک پراکسی تنظیم کنید: `$env:HTTPS_PROXY="http://127.0.0.1:10809"`.

### ۴. نوشتن علاقه‌مندی‌ها

```powershell
Copy-Item config.example.yaml config.yaml
notepad config.yaml
```

- `contact_email`: نشانی ایمیل شما. در User-Agent قرار می‌گیرد تا گردانندگان خوراک‌ها بتوانند با شما تماس بگیرند.
- `reader.interests`: عبارت‌های کوتاهی دربارهٔ موضوع‌هایی که می‌خواهید بخوانید، مثلاً `retrieval-augmented generation` یا `NLP for Persian`. رتبه‌بندی بر همین اساس انجام می‌شود.
- `reader.categories`: نوع مواردی که نمایش داده شوند (`paper`، `news`، `research_blog`، `deadline`).
- `reader.min_score`: امتیاز هوش مصنوعی (۱ تا ۱۰) که یک مورد برای نمایش لازم دارد. موارد با امتیاز `highlight_score` یا بیشتر برچسب **Top pick** می‌گیرند.
- `http.proxy`: اگر برخی خوراک‌ها در شبکهٔ شما مسدودند، نشانی VPN یا پراکسی خود را اینجا بگذارید (مثلاً `http://127.0.0.1:10809`).
- `ui.port`: اگر درگاه 8765 روی رایانهٔ شما در حال استفاده است، آن را عوض کنید.
- **منبع‌ها:** هر ۱۵ منبع از پیش پر شده‌اند. هر کدام `enabled`، `url`، `type`، `interval_minutes` و `category` دارند. دسته‌های arXiv زیر `options.categories` و فایل‌های YAML کنفرانس‌ها زیر `conference_deadlines.options.files` آمده‌اند.

### ۵. بررسی همه‌چیز

```powershell
python -m scholarpulse check              # در دسترس بودن Ollama و وجود مدل‌ها
python -m scholarpulse check --sources    # هر منبع را یک بار می‌خواند و جدول چاپ می‌کند
```

`check --sources` برای هر منبع وضعیت OK/FAIL، کد HTTP، تعداد موارد، تأخیر و نتیجهٔ robots.txt را نشان می‌دهد. اگر منبعی از شبکهٔ شما خطا داد، در `config.yaml` برای آن `enabled: false` بگذارید. این بررسی یک تا دو دقیقه طول می‌کشد، چون درخواست‌ها به یک میزبان دست‌کم ۳ ثانیه با هم فاصله دارند.

### ۶. اجرا

```powershell
python -m scholarpulse run
```

مرورگر شما <http://localhost:8765> را باز می‌کند. نخستین بررسی همهٔ منبع‌ها چند دقیقه طول می‌کشد. پس از آن صفحه حدود ۱۰ مورد آغازین نشان می‌دهد و از آن به بعد، موارد تازه هم‌زمان با انتشار در صفحه ظاهر می‌شوند. پنجرهٔ PowerShell را باز نگه دارید؛ **Ctrl+C** برنامه را به‌درستی متوقف می‌کند. اگر اسکالرپالس از قبل در حال اجرا باشد، `run` فقط صفحه را باز می‌کند.

برای اجرای خودکار هنگام ورود به ویندوز (در پس‌زمینه و بدون باز کردن مرورگر):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_task.ps1
Start-ScheduledTask -TaskName ScholarPulse
# برای حذف در آینده: scripts\install_task.ps1 -Uninstall
```

سپس هر وقت خواستید <http://localhost:8765> را باز کنید، یا آن را نشانک (bookmark) کنید.

گزارش‌ها (logs) در `logs\scholarpulse.log` نوشته می‌شوند (چرخشی، ۵ فایل ۵ مگابایتی).

---

## صفحه

- **کارت‌ها:** دسته، منبع، تاریخ، برچسب‌ها (**New**، **Top pick**، **Urgent** و امتیاز هوش مصنوعی)، عنوان (پیوند به اصل مطلب)، خلاصهٔ ۲ تا ۳ جمله‌ای، خط «چرا مهم است» (Why it matters) و پیوند به همهٔ منبع‌هایی که خبر در آن‌ها آمده است (مثلاً arXiv و HF Papers و نظرهای Hacker News).
- **پنجره‌های تازه (pop-up):** صفحه هر ۳۰ ثانیه (`ui.poll_seconds`) دنبال موارد تازه می‌گردد. موارد تازه در یک پنجرهٔ کوچک در گوشهٔ پایین‌راست ظاهر می‌شوند و برای لحظه‌ای پررنگ می‌شوند. با کلیک روی پنجره به آن‌ها می‌روید.
- **خوانده / نخوانده:** موارد نخوانده لبهٔ سبز دارند. باز کردن هر پیوند آن مورد را خوانده‌شده می‌کند؛ دکمهٔ **Mark all read** همه را خوانده‌شده می‌کند.
- **پالایه‌ها:** زبانه‌های All / Papers / News / Research blogs / Deadlines، کلید **Unread only** و یک جعبهٔ جست‌وجو.
- دکمهٔ **Check now** به‌جای صبر کردن برای چرخهٔ بعدی (هر `pipeline.cycle_minutes`، به‌طور پیش‌فرض ۱۵ دقیقه)، همان لحظه یک چرخه اجرا می‌کند.
- **هشدارها:** یک نوار بالای صفحه می‌گوید که Ollama اجرا نمی‌شود یا مدلی کم است، و کدام منبع‌ها پیاپی خطا می‌دهند.
- موارد قدیمی‌تر از `ui.keep_days` (۳۰ روز) از صفحه حذف می‌شوند. پوستهٔ روشن و تیره از تنظیم سیستم پیروی می‌کند. عنوان‌های فارسی خودبه‌خود راست‌به‌چپ نمایش داده می‌شوند.

## چگونه کار می‌کند

### اجرای نخست
هر منبع با یک **خط پایه (baseline)** شروع می‌شود: مواردی که از قبل در خوراک‌ها هستند «دیده‌شده» ذخیره می‌شوند و نمایش داده نمی‌شوند تا صفحه پر از هزاران مورد قدیمی نشود. به‌جای آن، صفحه با `initial_items` (۱۰) مورد مرتبط‌تر از ۷ روز گذشته شروع می‌شود. منبعی که بعداً اضافه شود هم به همین شکل خط پایه می‌گیرد. یادآوری مهلت‌ها هرگز در خط پایه قرار نمی‌گیرند، چون به تاریخ وابسته‌اند.

### حذف موارد تکراری
- **تطابق دقیق:** شناسهٔ arXiv بدون پسوند نسخه، نشانی متعارف (میزبان با حروف کوچک، بدون `www.`، بدون `utm_*`، بدون بخش `#` و بدون `/` پایانی)، یا شناسهٔ مشترک HN میان hnrss و API رسمی HN.
- **تطابق معنایی:** شباهت کسینوسی ۰٫۹۲ یا بیشتر میان خبرهای ۷ روز گذشته. دو شناسهٔ متفاوت arXiv و یادآوری مهلت‌ها هرگز ادغام نمی‌شوند.
- هر خبر همهٔ پیوندهای منبع خود را نگه می‌دارد. خبرهایی که در چند *گروه منبع* دیده شوند (مثلاً arXiv و HF Daily Papers و Hacker News) کمی امتیاز بیشتر می‌گیرند.

### ارتباط
1. **پیش‌پالایش.** امتیاز برابر با بیشترین شباهت میان مورد و یکی از علاقه‌مندی‌های شماست، به‌علاوهٔ یک امتیاز محبوبیت کوچک از رأی‌های HF، امتیاز HN و خبرهای چندمنبعی (حداکثر ۰٫۱۴+). بهترین `max_candidates_per_cycle` مورد بالاتر از `prefilter_threshold` به داور فرستاده می‌شوند.
2. **داوری.** مدل زبانی خروجی `{"score","urgent","category","reason","summary"}` را با خروجی JSON-schema در Ollama برمی‌گرداند که با pydantic اعتبارسنجی می‌شود. خروجی نامعتبر یک بار دوباره خواسته می‌شود؛ اگر باز هم نامعتبر بود، یک امتیاز جایگزین (حداکثر ۸) از امتیاز بردارسازی ساخته می‌شود و همراه یک خلاصهٔ استخراجی می‌آید. اگر Ollama در دسترس نباشد، موارد منتظر می‌مانند و پس از بازگشت آن داوری می‌شوند (حداکثر تا `judge_max_attempts` چرخه). متن خوراک میان نشانگرهای `<<<FEED_ITEM … FEED_ITEM>>>` قرار می‌گیرد، این نشانگرها از خود متن حذف می‌شوند و به مدل گفته می‌شود که این متن داده است، نه دستور.
3. **نمایش.** مواردی با `score ≥ min_score` نمایش داده می‌شوند و بقیه کنار گذاشته می‌شوند.

### یادآوری مهلت‌ها
فایل‌های YAML تنظیم‌شده از ccf-deadlines برای هر مهلت در هر بازه یک مورد می‌سازند: ۳۰، ۷ و ۲ روز پیش از مهلت (در ۷ و ۲ روز با برچسب **Urgent**). زمان‌ها از منطقهٔ زمانی کنفرانس (`UTC-12`/AoE، `UTC+8` و …) به وقت تهران تبدیل می‌شوند.

### پایداری
- SQLite در حالت WAL. هر مرحله ردیف‌ها را در تراکنش خودش جلو می‌برد، پس خرابی در هر نقطه‌ای بدون مشکل ادامه پیدا می‌کند.
- اعتبارسنج‌های HTTP (ETag/Last-Modified) فقط **پس از** ذخیرهٔ موارد ذخیره می‌شوند، پس خرابی هرگز موردی را پشت پاسخ `304` پنهان نمی‌کند.
- **سلامت منبع‌ها:** هر منبع آخرین موفقیت، تعداد خطاهای پیاپی و آخرین خطا را ثبت می‌کند. پس از `source_failure_threshold` خطای پیاپی، فاصلهٔ خواندن آن هر بار دو برابر می‌شود تا حداکثر ۱۶ برابر. خطای یک منبع هرگز چرخه را متوقف نمی‌کند. `hn_api` فقط وقتی استفاده می‌شود که `hn_frontpage` خطا بدهد.
- قفل تک‌نمونه‌ای (single-instance) از قفل فایل سیستم‌عامل (`msvcrt` در ویندوز) استفاده می‌کند، پس پس از خرابی قفل کهنه‌ای باقی نمی‌ماند.
- **امنیت صفحه:** سرور فقط روی `127.0.0.1` گوش می‌دهد و درخواست‌هایی را که `Host` یا `Origin` آن‌ها این رایانه نباشد رد می‌کند (محافظت در برابر DNS rebinding). متن خوراک‌ها با `textContent` و هرگز به‌صورت HTML درج می‌شود، فقط پیوندهای `http(s)` نمایش داده می‌شوند و یک Content-Security-Policy سخت‌گیرانه فرستاده می‌شود.

---

## ارزیابی (برای پایان‌نامه)

```powershell
# ۱. خروجی گرفتن از موارد پردازش‌شدهٔ یک هفته
python -m scholarpulse export --days 7            # -> data\export_7d.csv
# ۲. فایل CSV را در Excel باز کنید و ستون "relevant" را با 1 یا 0 پر کنید (ردیف‌های خالی نادیده گرفته می‌شوند)
# ۳. ارزیابی سه روش
python -m scholarpulse eval --labels data\export_7d.csv
```

| روش | چه زمانی مورد را مرتبط پیش‌بینی می‌کند |
|---|---|
| خط پایهٔ کلیدواژه‌ای | دست‌کم ۵۰٪ کلیدواژه‌های یک علاقه‌مندی در عنوان و خلاصه بیاید (`--keyword-threshold`) |
| فقط بردارسازی | امتیاز پیش‌پالایش ≥ آستانه |
| بردارسازی + LLM | از پیش‌پالایش بگذرد **و** امتیاز LLM ≥ `min_score` باشد |

برای هر روش دقت (precision)، بازیابی (recall)، F1 و میانگین تأخیر هر مورد گزارش می‌شود و فایل‌های `data\eval\eval_results.csv`، `eval_predictions.csv` و نمودار `eval_chart.png` نوشته می‌شوند. داور به‌طور پیش‌فرض به‌صورت زنده فراخوانده می‌شود تا تأخیر اندازه‌گیری شود. با `--use-cache` از داوری‌های ذخیره‌شده دوباره استفاده می‌شود.

---

## فرمان‌ها

| فرمان | کار |
|---|---|
| `python -m scholarpulse run` | بررسی‌های پس‌زمینه و صفحه (حالت عادی) |
| `python -m scholarpulse run --no-browser` | همان، بدون باز کردن مرورگر |
| `python -m scholarpulse once` | یک چرخه بدون صفحه؛ موارد تازه را در ترمینال چاپ می‌کند |
| `python -m scholarpulse once --dry-run` | همان روی یک نسخهٔ موقت از پایگاه‌داده؛ داده‌های شما تغییر نمی‌کند |
| `python -m scholarpulse check` | Ollama و مدل‌ها (اگر مدلی کم باشد، فرمان `ollama pull` را چاپ می‌کند) |
| `python -m scholarpulse check --sources` | هر منبع را یک بار می‌خواند و جدول وضعیت را چاپ می‌کند |
| `python -m scholarpulse export --days 7` | فایل CSV برای برچسب‌گذاری |
| `python -m scholarpulse eval --labels FILE` | دقت / بازیابی / F1 / تأخیر و نمودار |

همهٔ فرمان‌ها گزینهٔ `--config path\to\config.yaml` را می‌پذیرند.

## آزمون‌ها

```powershell
python -m pytest -q
```

آزمون‌ها بدون اینترنت اجرا می‌شوند: برای هر قالب خوراک (arXiv RSS، RSS 1.0/RDF، Atom، RSS 2.0، hnrss، HF JSON، HN JSON، ccf-deadlines YAML) نمونه‌های ذخیره‌شده و یک Ollama ساختگی به کار می‌برند. این موارد را پوشش می‌دهند:
- تجزیهٔ همهٔ قالب‌های منبع
- قواعد robots.txt، محدودیت نرخ، تلاش دوباره و GET شرطی
- حذف تکراری دقیق و معنایی، ادغام خبرها
- گذار وضعیت‌ها و ادامه پس از خرابی؛ هر مورد یک بار نمایش داده می‌شود
- خط پایهٔ اجرای نخست و موارد آغازین
- حالت جایگزین اعتبارسنجی JSON و نشانگرهای تزریق پرامپت
- بازه‌های مهلت
- API وب: موارد، خوانده‌شده کردن، بررسی دوباره، حذف پیوندهای ناامن، رد کردن `Host`/`Origin` بیگانه
- ارزیابی

## رفع اشکال

| نشانه | راه‌حل |
|---|---|
| نوار هشدار: "The local AI (Ollama) is not running" | برنامهٔ Ollama را اجرا کنید (نماد سینی سیستم) یا `ollama serve` را بزنید. موارد همچنان گردآوری می‌شوند و پس از بازگشت Ollama نمایش داده می‌شوند. |
| `model qwen2.5:7b is not pulled` | فرمان `ollama pull …` چاپ‌شده را اجرا کنید. |
| `cannot open the page on port 8765` | برنامهٔ دیگری از این درگاه استفاده می‌کند: `ui.port` را در `config.yaml` تغییر دهید. |
| صفحه می‌گوید "Cannot reach ScholarPulse" | برنامه متوقف شده است؛ دوباره `python -m scholarpulse run` را اجرا کنید. |
| منبعی در `check --sources` وضعیت FAIL دارد | برای آن `enabled: false` بگذارید یا `http.proxy` را تنظیم کنید. منبع‌های دیگر کار خود را ادامه می‌دهند. |
| موارد خیلی زیاد یا خیلی کم | `reader.min_score` و `pipeline.prefilter_threshold` را تنظیم کنید (شباهت کسینوسی nomic، معمولاً ۰٫۵ تا ۰٫۶۵). برای اندازه‌گیری از `export` و `eval` استفاده کنید. |
| `database ... older ScholarPulse` | پایگاه‌داده از نسخهٔ قدیمیِ رباتی است: پوشهٔ `data` را پاک کنید و دوباره شروع کنید. |
