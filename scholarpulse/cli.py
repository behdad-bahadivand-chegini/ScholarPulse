"""Command line interface: python -m scholarpulse <command>."""
from __future__ import annotations

import argparse
import logging
import shutil
import signal
import sys
import tempfile
import threading
import webbrowser
from pathlib import Path

from scholarpulse import __version__
from scholarpulse.config import AppConfig, load_config
from scholarpulse.db import Database
from scholarpulse.runtime import AlreadyRunning, SingleInstanceLock, force_utf8_console, setup_logging

log = logging.getLogger("scholarpulse")


def _load(args) -> AppConfig:
    try:
        return load_config(args.config)
    except FileNotFoundError as exc:
        print(f"error: {exc}")
        raise SystemExit(2)
    except Exception as exc:  # pydantic / yaml errors
        print(f"error: invalid config {args.config}:\n{exc}")
        raise SystemExit(2)


def _open_db(path) -> Database:
    try:
        return Database(path)
    except RuntimeError as exc:  # old schema
        print(f"error: {exc}")
        raise SystemExit(2)


# -- commands ----------------------------------------------------------------------------

def cmd_run(args) -> int:
    """Background checks + the local web page."""
    cfg = _load(args)
    setup_logging(cfg.log_path, cfg.log_level)
    open_browser = cfg.ui.open_browser and not args.no_browser
    lock = SingleInstanceLock(cfg.data_path / "scholarpulse.lock")
    try:
        lock.acquire()
    except AlreadyRunning:
        # Already running (e.g. started at logon): just show the page.
        print(f"ScholarPulse is already running: {cfg.ui_url}")
        if open_browser:
            webbrowser.open(cfg.ui_url)
        return 0
    try:
        from scholarpulse.app import Worker
        from scholarpulse.health import health_check
        from scholarpulse.pipeline import build_services
        from scholarpulse.web import Api, WebServer

        log.info("ScholarPulse %s starting", __version__)
        health_check(cfg, out=log.info)
        db = _open_db(cfg.db_path)
        svc = build_services(cfg, db)
        worker = Worker(svc)
        try:
            server = WebServer(cfg, Api(db, cfg, worker))
        except OSError as exc:
            log.error("cannot open the page on port %d (%s); change ui.port in config.yaml", cfg.ui.port, exc)
            return 1
        server.start()
        worker.start()
        log.info("page ready at %s - press Ctrl+C to stop", cfg.ui_url)
        if open_browser:
            webbrowser.open(cfg.ui_url)

        stop = threading.Event()

        def _handle(signum, frame):
            stop.set()

        signal.signal(signal.SIGINT, _handle)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle)
        if hasattr(signal, "SIGBREAK"):  # Ctrl+Break on Windows
            signal.signal(signal.SIGBREAK, _handle)
        try:
            while not stop.wait(1.0):  # short waits keep Ctrl+C responsive on Windows
                pass
        except KeyboardInterrupt:
            pass
        log.info("shutting down ...")
        server.stop()
        worker.stop()
        db.close()
        log.info("stopped")
        return 0
    finally:
        lock.release()


def cmd_once(args) -> int:
    """One cycle without the page; prints the items that would appear."""
    cfg = _load(args)
    setup_logging(cfg.log_path, "WARNING" if args.quiet else "INFO")
    from scholarpulse.health import health_check
    from scholarpulse.pipeline import build_services, run_cycle
    from scholarpulse.publish import list_items

    tmpdir = None
    lock = SingleInstanceLock(cfg.data_path / "scholarpulse.lock")
    try:
        lock.acquire()
    except AlreadyRunning as exc:
        if not args.dry_run:
            print(f"error: {exc} (stop it first, or use --dry-run)")
            return 3
        lock = None  # a dry run works on a copy; it may run next to the app
    try:
        if args.dry_run:
            tmpdir = Path(tempfile.mkdtemp(prefix="scholarpulse-dry-"))
            db_file = tmpdir / "dry.db"
            if cfg.db_path.exists():
                _open_db(cfg.db_path).backup_to(db_file)
            db = _open_db(db_file)
            print(f"DRY RUN: working on a copy of the database ({db_file}); your data is not changed.")
        else:
            db = _open_db(cfg.db_path)
        res = health_check(cfg, out=lambda m: print("  " + m))
        degraded = not (res.ollama_ok and res.models_ok)
        if degraded and not args.dry_run:
            print("Ollama is not ready; items are collected now and summarised once it is.")
            degraded = False  # the real pipeline waits for Ollama instead of guessing
        elif degraded:
            print("\n!! Ollama is not available: using the bag-of-words fallback embedder and extractive "
                  "summaries (no LLM). Ranking is much less accurate than with nomic-embed-text + qwen2.5.\n")
        svc = build_services(cfg, db, degraded=degraded)
        rep = run_cycle(svc, force=args.all_sources or args.dry_run,
                        baseline_mode="none" if args.no_baseline else "auto")
        shown = {i["id"]: i for i in list_items(db, cfg)}
        new = [shown[i] for i in rep.new_ids if i in shown]
        if not new:  # first run: the initial picks
            new = [i for i in shown.values() if not i["seen"]][: max(len(rep.new_ids), cfg.pipeline.initial_items)]
        print_items(new)
        _print_report(rep, len(new))
        return 0
    finally:
        if lock is not None:
            lock.release()
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)


def print_items(items: list[dict]) -> None:
    icons = {"paper": "📄", "news": "📰", "research_blog": "🔬", "deadline": "⏰"}
    for it in items:
        tags = []
        if it["score"]:
            tags.append(f"{it['score']}/10")
        if it["top"]:
            tags.append("top pick")
        if it["urgent"]:
            tags.append("URGENT")
        print("\n" + "─" * 78)
        print(f"{icons.get(it['category'], '•')} {it['title']}")
        print(f"   [{', '.join(tags)}] {' · '.join(l['label'] for l in it['links'])}")
        if it["summary"]:
            print(f"   {it['summary']}")
        if it["reason"]:
            print(f"   Why: {it['reason']}")
        print(f"   {it['url']}")
        for link in it["links"]:
            if link["url"]:
                print(f"   {link['label']}: {link['url']}")


def _print_report(rep, n_shown: int) -> None:
    c = rep.collect
    print("\n=== cycle summary ===")
    print(f"sources ok: {len(c.get('fetched', {}))}, failed: {len(c.get('failed', {}))}")
    for name, err in c.get("failed", {}).items():
        print(f"  FAIL {name}: {err[:120]}")
    print(f"new items: {c.get('new_items', 0)}, new stories: {c.get('new_stories', 0)}, "
          f"merged by key: {c.get('merged', 0)}, merged semantically: {rep.embed.get('merged', 0)}")
    print("stages: " + "; ".join(f"{k}={v}" for k, v in rep.stages.items()))
    print(f"items for the page: {n_shown}")
    for e in rep.errors:
        print(f"  problem: {e}")


def cmd_check(args) -> int:
    cfg = _load(args)
    setup_logging(cfg.log_path, "WARNING")
    from scholarpulse.health import check_sources, format_source_table, health_check

    if args.sources:
        db = _open_db(cfg.db_path)
        print(f"Fetching every enabled source once (>= {cfg.http.min_host_interval_seconds:.0f}s between "
              "requests to the same host) ...")
        rows = check_sources(cfg, db, include_disabled=args.all, progress=lambda m: print("  " + m, flush=True))
        print()
        print(format_source_table(rows))
        return 0 if all(r.ok for r in rows) else 1
    return 0 if health_check(cfg).ok else 1


def cmd_export(args) -> int:
    cfg = _load(args)
    from scholarpulse.evaluation import export_csv

    out = Path(args.out) if args.out else cfg.data_path / f"export_{args.days}d.csv"
    n = export_csv(_open_db(cfg.db_path), cfg, args.days, out)
    print(f"wrote {n} rows to {out}\nFill the 'relevant' column with 1 or 0, then run: "
          f"python -m scholarpulse eval --labels {out}")
    return 0


def cmd_eval(args) -> int:
    cfg = _load(args)
    setup_logging(cfg.log_path, "WARNING")
    from scholarpulse.evaluation import run_eval
    from scholarpulse.pipeline import build_services

    db = _open_db(cfg.db_path)
    svc = build_services(cfg, db, degraded=args.no_ollama)
    out_dir = Path(args.out) if args.out else cfg.data_path / "eval"
    results = run_eval(db, cfg, Path(args.labels), out_dir, svc.embedder, svc.judge,
                       use_cache=args.use_cache, keyword_threshold=args.keyword_threshold)
    print(f"\n{'method':<16}{'precision':>10}{'recall':>9}{'F1':>8}{'latency':>12}")
    for m in results:
        print(f"{m.name:<16}{m.precision:>10.3f}{m.recall:>9.3f}{m.f1:>8.3f}{m.avg_latency_ms:>9.0f} ms")
    print(f"\nresults: {out_dir / 'eval_results.csv'}\nchart:   {out_dir / 'eval_chart.png'}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m scholarpulse", description="ScholarPulse research reader")
    ap.add_argument("--config", default="config.yaml", help="path to config.yaml (default: ./config.yaml)")
    ap.add_argument("--version", action="version", version=f"ScholarPulse {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("run", help="start background checks and open the page in your browser")
    p.add_argument("--no-browser", action="store_true", help="do not open the browser")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("once", help="run one cycle and print the new items (no page)")
    p.add_argument("--dry-run", action="store_true", help="work on a temporary copy of the database")
    p.add_argument("--all-sources", action="store_true", help="fetch every source even if not due yet")
    p.add_argument("--no-baseline", action="store_true",
                   help="treat items from first-time sources as new (demo/testing)")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_once)

    p = sub.add_parser("check", help="health check (Ollama and models)")
    p.add_argument("--sources", action="store_true", help="fetch every source once and print a table")
    p.add_argument("--all", action="store_true", help="with --sources: include disabled sources")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("export", help="export recent items as CSV for labelling")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--out")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("eval", help="evaluate keyword vs embeddings vs embeddings+LLM on labelled CSV")
    p.add_argument("--labels", required=True, help="CSV with columns id, relevant")
    p.add_argument("--out", help="output directory (default data/eval)")
    p.add_argument("--use-cache", action="store_true", help="reuse stored LLM judgements when available")
    p.add_argument("--keyword-threshold", type=float, default=0.5)
    p.add_argument("--no-ollama", action="store_true", help="use the fallback embedder, no LLM (testing)")
    p.set_defaults(func=cmd_eval)
    return ap


def main(argv: list[str] | None = None) -> int:
    force_utf8_console()
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())
