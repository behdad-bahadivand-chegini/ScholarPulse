"""Configuration models and loading (config.yaml)."""
from __future__ import annotations

from datetime import timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator

Category = Literal["paper", "news", "research_blog", "deadline"]
CATEGORIES: tuple[str, ...] = ("paper", "news", "research_blog", "deadline")


def get_timezone(name: str) -> tzinfo:
    """Return a tzinfo for ``name``.

    Windows has no system time-zone database; ``zoneinfo`` then needs the
    ``tzdata`` package. Without it we fall back to a fixed offset for
    Asia/Tehran, which has not observed DST since 2022.
    """
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo(name)
    except Exception:  # ZoneInfoNotFoundError, ImportError
        if name in ("Asia/Tehran", "Iran"):
            return timezone(timedelta(hours=3, minutes=30), "IRST")
        if name.upper() in ("UTC", "GMT"):
            return timezone.utc
        raise ValueError(f"unknown time zone {name!r}; install the 'tzdata' package")


class HttpConfig(BaseModel):
    # None: use the system / environment proxy settings.
    # "direct": ignore system proxies. Otherwise a URL such as http://127.0.0.1:10809
    proxy: str | None = None
    timeout_seconds: float = 20.0
    retries: int = 3
    backoff_base_seconds: float = 2.0
    min_host_interval_seconds: float = Field(3.0, ge=3.0)
    robots_ttl_hours: float = 24.0


class OllamaConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    llm_model: str = "qwen2.5:7b"
    embed_model: str = "nomic-embed-text"
    timeout_seconds: float = 180.0
    num_ctx: int = 4096
    temperature: float = 0.1
    keep_alive: str = "30m"
    embed_batch_size: int = 32


class UiConfig(BaseModel):
    host: str = "127.0.0.1"  # only this computer can open the page
    port: int = 8765
    open_browser: bool = True
    poll_seconds: int = 30  # how often the page asks for new items
    max_items: int = 300  # items listed on the page
    keep_days: int = 30  # older items drop off the page


class PipelineConfig(BaseModel):
    cycle_minutes: int = 15
    semantic_dedupe_threshold: float = 0.92
    dedupe_window_days: int = 7
    prefilter_threshold: float = 0.55
    # used instead when the bag-of-words fallback embedder is active (Ollama down, dry-run only)
    hashing_prefilter_threshold: float = 0.12
    max_candidates_per_cycle: int = 20
    candidate_max_age_hours: int = 48
    embed_text_chars: int = 1200
    judge_text_chars: int = 2000
    initial_items: int = 10
    judge_max_attempts: int = 3
    source_failure_threshold: int = 3
    source_max_backoff_factor: int = 16


class ReaderConfig(BaseModel):
    """The one person ScholarPulse reads for."""

    name: str = "me"
    role: str = "computer science researcher"
    interests: list[str]
    categories: list[Category] = Field(default_factory=lambda: list(CATEGORIES))
    min_score: int = Field(6, ge=1, le=10)  # items scoring lower are not shown
    highlight_score: int = Field(8, ge=1, le=10)  # items at or above get a "top pick" mark
    prefilter_threshold: float | None = None

    @model_validator(mode="after")
    def _checks(self) -> "ReaderConfig":
        if self.min_score > self.highlight_score:
            raise ValueError("min_score must be <= highlight_score")
        self.interests = [i.strip() for i in self.interests if i and i.strip()]
        if not self.interests:
            raise ValueError("add at least one interest")
        return self


class SourceConfig(BaseModel):
    name: str
    type: Literal["rss", "json_api", "yaml_github"]
    url: str
    category: Category
    enabled: bool = True
    interval_minutes: int = 60
    parser: str | None = None  # arxiv, hnrss, hf_daily, hn_firebase
    group: str | None = None  # sources in one group count as one "source" for story boosts
    fallback_for: str | None = None
    options: dict[str, Any] = Field(default_factory=dict)

    @property
    def family(self) -> str:
        return self.group or self.name


class AppConfig(BaseModel):
    contact_email: str = "unset@example.com"
    timezone: str = "Asia/Tehran"
    data_dir: str = "data"
    log_dir: str = "logs"
    log_level: str = "INFO"
    http: HttpConfig = Field(default_factory=HttpConfig)
    ollama: OllamaConfig = Field(default_factory=OllamaConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    reader: ReaderConfig
    sources: list[SourceConfig]
    base_dir: Path = Field(default_factory=Path.cwd, exclude=True)

    @model_validator(mode="after")
    def _checks(self) -> "AppConfig":
        snames = [s.name for s in self.sources]
        dup = {n for n in snames if snames.count(n) > 1}
        if dup:
            raise ValueError(f"duplicate source names: {sorted(dup)}")
        for s in self.sources:
            if s.fallback_for and s.fallback_for not in snames:
                raise ValueError(f"source {s.name}: fallback_for {s.fallback_for!r} not found")
        get_timezone(self.timezone)
        return self

    # -- helpers ---------------------------------------------------------
    @property
    def profiles(self) -> list[ReaderConfig]:
        """The pipeline works per reader; there is exactly one."""
        return [self.reader]

    @property
    def tz(self) -> tzinfo:
        return get_timezone(self.timezone)

    @property
    def data_path(self) -> Path:
        p = Path(self.data_dir)
        return p if p.is_absolute() else self.base_dir / p

    @property
    def log_path(self) -> Path:
        p = Path(self.log_dir)
        return p if p.is_absolute() else self.base_dir / p

    @property
    def db_path(self) -> Path:
        return self.data_path / "scholarpulse.db"

    @property
    def user_agent(self) -> str:
        return f"ScholarPulse/1.0 (student research project; contact: {self.contact_email})"

    @property
    def ui_url(self) -> str:
        host = "localhost" if self.ui.host in ("127.0.0.1", "0.0.0.0", "::1") else self.ui.host
        return f"http://{host}:{self.ui.port}/"

    def profile(self, name: str) -> ReaderConfig:
        if name in (self.reader.name, "", None):
            return self.reader
        raise KeyError(f"unknown reader {name!r}")

    def source(self, name: str) -> SourceConfig:
        for s in self.sources:
            if s.name == name:
                return s
        raise KeyError(f"unknown source {name!r}")

    def prefilter_threshold(self, reader: ReaderConfig) -> float:
        if reader.prefilter_threshold is not None:
            return reader.prefilter_threshold
        return self.pipeline.prefilter_threshold


def expand_sources(raw_sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expand template sources: a URL containing ``{cat}`` plus
    ``options.categories`` becomes one source per category (used for arXiv)."""
    out: list[dict[str, Any]] = []
    for raw in raw_sources:
        opts = raw.get("options") or {}
        cats = opts.get("categories")
        if "{cat}" in str(raw.get("url", "")) and cats:
            for cat in cats:
                item = dict(raw)
                item["name"] = f"{raw['name']}_{cat}"
                item["url"] = raw["url"].replace("{cat}", cat)
                item.setdefault("group", raw["name"])
                item["options"] = {**opts, "arxiv_category": cat}
                item["options"].pop("categories", None)
                out.append(item)
        else:
            out.append(raw)
    return out


def load_config(path: str | Path) -> AppConfig:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(
            f"config file {path} not found - copy config.example.yaml to config.yaml first"
        )
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return config_from_dict(data, base_dir=path.parent.resolve())


def config_from_dict(data: dict[str, Any], base_dir: Path | None = None) -> AppConfig:
    data = dict(data)
    data["sources"] = expand_sources(list(data.get("sources") or []))
    cfg = AppConfig.model_validate(data)
    if base_dir is not None:
        cfg.base_dir = base_dir
    return cfg

