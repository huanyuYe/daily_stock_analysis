"""Collect, preview or deliver subscription bulletins. No portfolio or trading access."""

from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.intelligence import social, sources
from src.intelligence.bulletin import compose, period
from src.intelligence.ledger import Ledger
from src.intelligence.models import BEIJING
from src.intelligence.ranking import Subscriptions, version
from src.scheduled_telegram import ScheduledTelegram


def run(args) -> dict:
    flash = args.edition == "flash"
    budget = 9
    with ExitStack() as stack:
        sender = None if args.preview else ScheduledTelegram()
        ledger = None
        if args.send or args.status:
            args.state.mkdir(mode=0o700, parents=True, exist_ok=True)
            import fcntl

            lock = stack.enter_context((args.state / "delivery.lock").open("a"))
            fcntl.flock(lock, fcntl.LOCK_EX)
            ledger = stack.enter_context(closing(Ledger(args.state / f"{sender.scope}.sqlite3")))
        window, _ = period(datetime.now(BEIJING))
        if ledger:
            status = ledger.status(window)
            if args.status:
                return status
            if not flash and window in status["pending"]:
                raise RuntimeError("Unconfirmed bulletin. Inspect the chat before retrying.")
            if not flash and status["digest"]:
                return {**status, "skipped": "already delivered"}
            budget -= len(status["message_ids"]) + len(status["pending"])
            if flash and not status["digest"]:
                budget -= 1
            if budget <= 0:
                return {**status, "skipped": "window limit"}
        cfg = Subscriptions.load(args.config / "intelligence_subscriptions.json")
        results = social.collect(args.config / "intelligence_social.json", urgent_only=flash)
        if not flash:
            results.extend(sources.collect(args.config / "intelligence_sources.json"))
        editor = None
        if args.analyze and not flash:
            from src.intelligence.analysis import enrich
            editor = enrich
        now = datetime.now(BEIJING)
        if period(now)[0] != window:
            raise RuntimeError("Subscription window changed during fetch")
        report = compose(results, cfg, ledger.history(now) if ledger else [], now,
                         flash=flash, test=args.test, editor=editor, budget=budget)
        if args.send and period(datetime.now(BEIJING))[0] != window:
            raise RuntimeError("Subscription window changed during analysis")
        pages = report.pages
        if args.preview:
            for page in pages:
                print(page.text, end="\n\n")
            ids = []
        elif args.test:
            ids = []
            for page in pages:
                if ids:
                    time.sleep(1.05)
                ids.append(sender.send_html(page.text))
        elif pages:
            key = window if not flash else "alert-" + version(pages[0].stories[0].article)
            ids = ledger.deliver(sender, pages, now, window, key)
        else:
            ids = []
        return {**report.stats, "window": window, "flash": flash, "test": args.test,
                "pages": len(pages), "message_ids": ids}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="render HTML locally without Telegram or ledger writes")
    mode.add_argument("--test", action="store_true", help="send a labelled test outside the regular history")
    mode.add_argument("--send", action="store_true", help="claim this window before posting")
    mode.add_argument("--status", action="store_true", help="show local receipts for this Beijing window")
    parser.add_argument("--edition", choices=("digest", "flash"), default="digest")
    parser.add_argument("--analyze", action="store_true", help="use the configured tool-free Codex CLI editor")
    parser.add_argument("--config", type=Path, default=Path(os.getenv("DSA_INTELLIGENCE_CONFIG_DIR") or ROOT / "config"))
    parser.add_argument("--state", type=Path, default=ROOT / "data/intelligence")
    print(json.dumps(run(parser.parse_args()), ensure_ascii=False))


if __name__ == "__main__":
    main()
