"""Source plugins. ``build_source`` maps a config entry to a plugin instance."""
from __future__ import annotations

from scholarpulse.config import SourceConfig
from scholarpulse.sources.base import FetchOutcome, ParseError, RawItem, Source
from scholarpulse.sources.json_api import HackerNewsApiSource, HfDailyPapersSource
from scholarpulse.sources.rss import RssSource
from scholarpulse.sources.yaml_github import ConferenceDeadlinesSource

JSON_PARSERS = {
    "hf_daily": HfDailyPapersSource,
    "hn_firebase": HackerNewsApiSource,
}


def build_source(cfg: SourceConfig) -> Source:
    if cfg.type == "rss":
        return RssSource(cfg)
    if cfg.type == "json_api":
        parser = cfg.parser
        if parser is None:
            if "huggingface.co" in cfg.url:
                parser = "hf_daily"
            elif "hacker-news.firebaseio.com" in cfg.url:
                parser = "hn_firebase"
        if parser not in JSON_PARSERS:
            raise ValueError(f"source {cfg.name}: unknown json_api parser {parser!r}")
        return JSON_PARSERS[parser](cfg)
    if cfg.type == "yaml_github":
        return ConferenceDeadlinesSource(cfg)
    raise ValueError(f"unknown source type {cfg.type}")


__all__ = ["build_source", "Source", "RawItem", "FetchOutcome", "ParseError"]
