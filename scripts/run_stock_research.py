"""Publish a private self-contained report without running a listener or a notifier."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main():
    if os.name == "posix":
        os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="reuse cached bars, membership and portfolio symbols")
    parser.add_argument("--cache", type=Path, default=ROOT / "data" / "research")
    parser.add_argument("--output", type=Path, default=ROOT / "data" / "research" / "index.html")
    parser.add_argument("--reports", type=Path, default=ROOT / "reports")
    parser.add_argument("--database", type=Path)
    parser.add_argument("--catalog", type=Path, default=ROOT / "config" / "research_assets.csv")
    parser.add_argument("--cost-bps", type=float, default=10)
    parser.add_argument("--sample", type=int, default=64)
    args = parser.parse_args()
    from src.config import get_config
    from src.services.research_dashboard import build_research, publish_research

    if args.output.suffix.lower() != ".html":
        parser.error("Output must be an HTML file")
    config = get_config()
    args.cache.mkdir(exist_ok=True, parents=True, mode=0o700)
    with (args.cache / "refresh.lock").open("a") as lock:
        if os.name == "posix":
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = {}
        result = build_research(
            now=datetime.now(ZoneInfo("Asia/Shanghai")), reports=args.reports,
            database=args.database or Path(config.database_path), catalog=args.catalog,
            watchlist=config.stock_list, cache=args.cache, cost_bps=args.cost_bps,
            sample=args.sample, offline=args.offline, pending=pending,
            clock=lambda: datetime.now(ZoneInfo("Asia/Shanghai")),
        )
        template = (ROOT / "templates" / "research.html").read_text(encoding="utf-8")
        publish_research(args.output, template, result, pending)
        print(json.dumps({"generated": result["generated"], "cutoffs": result["dates"],
                          "picks": len(result["picks"]), "signals": len(result["actions"]),
                          "watch": sum(x["scope"] == "watch" for x in result["assets"]),
                          "source_health": result["discovery"], "portfolio": result["portfolio"]}))


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s %(message)s")
    main()
