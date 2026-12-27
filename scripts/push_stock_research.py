"""Preview or deliver a published research snapshot without invoking analysis."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.qqbot_active_report import send_telegram_photo, telegram_delivery_scope
from scripts.sync_stock_research import published_snapshot
from src.core.trading_calendar import get_effective_trading_date
from src.services.research_market import write_atomic
from src.services.research_telegram import MARKETS, render_research_photo


def deliver(payload, photo, caption, directory, *, test=False, now=None):
    """Only explicit formal delivery claims a date key. Never retry an ambiguous POST."""
    now = now or datetime.now(timezone.utc)
    expected = {m: get_effective_trading_date(m, now).isoformat() for m in MARKETS}
    if payload["dates"] != expected or datetime.fromisoformat(payload["generated"]) > now:
        raise ValueError("Snapshot does not match the latest closed sessions. Refresh the dashboard first.")
    if test:
        if not caption.startswith("【测试】"):
            raise ValueError("Missing test label")
        return send_telegram_photo(photo, caption)

    scope = telegram_delivery_scope()
    key = "_".join(expected[m] for m in MARKETS)
    path = directory / scope / (key + ".json")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    record = {"generated": payload["generated"], "dates": expected, "status": "sending"}
    try:
        with path.open("x", encoding="utf-8") as claim:
            json.dump(record, claim)
    except FileExistsError:
        prior = json.loads(path.read_text(encoding="utf-8"))
        if prior.get("status") == "delivered":
            return {"status": "already_delivered", "message_ids": prior["message_ids"]}
        raise RuntimeError("Check Telegram and the pending research receipt before retrying") from None
    result = send_telegram_photo(photo, caption)
    write_atomic(path, json.dumps({**record, **result, "status": "delivered"}))
    return result


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, default=ROOT / "data/research/index.html")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path, metavar="PNG", help="write a local image and print its caption")
    mode.add_argument("--test", action="store_true", help="send one labelled test without formal receipts")
    mode.add_argument("--send", action="store_true", help="send once per private destination and session set")
    args = parser.parse_args()
    payload = published_snapshot(args.snapshot.read_bytes())
    photo, caption = render_research_photo(payload, test=not args.send)
    if args.preview:
        if args.preview.suffix.lower() != ".png" or args.preview.resolve() == args.snapshot.resolve():
            parser.error("Choose a separate PNG preview path")
        args.preview.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(dir=args.preview.parent, delete=False) as file:
            file.write(photo)
        try:
            os.replace(file.name, args.preview)
        finally:
            Path(file.name).unlink(missing_ok=True)
        print(caption)
        return
    result = deliver(payload, photo, caption, args.snapshot.parent / "telegram", test=args.test)
    print(json.dumps({"test": args.test, "generated": payload["generated"],
                      "image_sha256": hashlib.sha256(photo).hexdigest(), **result}))


if __name__ == "__main__":
    main()
