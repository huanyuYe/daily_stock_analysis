"""Read-only daily candles for installations already signed in to Longbridge CLI."""

from __future__ import annotations

from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess

import pandas as pd

from src.core.trading_calendar import MARKET_TIMEZONE
from .base import normalize_stock_code


class LongbridgeDailyCLI:
    name = "LongbridgeCLI"

    @staticmethod
    def configured() -> bool:
        return bool(os.getenv("DSA_LONGBRIDGE_CLI", "").strip())

    @staticmethod
    def symbol(code):
        code = normalize_stock_code(code).upper()
        if re.fullmatch(r"HK[0-9]{5}|[0-9]{4,5}", code):
            return str(int(code.removeprefix("HK"))) + ".HK", "hk"
        ticker = code.removesuffix(".US")
        if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,10}", ticker) and not re.fullmatch(r"HK[0-9]+", ticker):
            return ticker + ".US", "us"
        if re.fullmatch(r"[0-9]{6}", code):
            if code[0] in "569" and not code.startswith("92"):
                return code + ".SH", "cn"
            if code[0] in "013":
                return code + ".SZ", "cn"
        raise ValueError("Unsupported Longbridge instrument")

    def _read(self, args):
        binary = Path(os.environ["DSA_LONGBRIDGE_CLI"].strip())
        if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError("Longbridge requires an absolute executable path")
        user = os.getenv("DSA_LONGBRIDGE_CLI_USER", "").strip()
        opts = {}
        home = str(Path.home())
        uid = os.geteuid() if hasattr(os, "geteuid") else None
        if user:
            import pwd

            login = pwd.getpwnam(user)
            if login.pw_uid != uid:
                opts.update(user=login.pw_uid, group=login.pw_gid, extra_groups=[])
            home = login.pw_dir
        # Keep application credentials out of the child. No shell or general CLI passthrough.
        if opts.get("user", uid) == 0:
            raise PermissionError("Configure a non-root account for the Longbridge CLI")
        result = subprocess.run(
            [str(binary), *args, "--format", "json"], timeout=20,
            env={"HOME": home, "PATH": os.defpath, "LANG": "zh_CN.UTF-8"}, cwd=home,
            stdin=subprocess.DEVNULL, capture_output=True, check=True, **opts,
        )
        data = json.loads(result.stdout)
        if not isinstance(data, list):
            raise ValueError("Invalid Longbridge response")
        return data

    def names(self, codes):
        lookup = {self.symbol(code)[0]: code for code in codes}
        return {lookup[row["symbol"]]: row["name"] for row in self._read(["static", *lookup])
                if row.get("symbol") in lookup and isinstance(row.get("name"), str)}

    def research_bars(self, code, start, end, *, adjusted):
        symbol, market = self.symbol(code)
        if any(date.fromisoformat(day).isoformat() != day for day in (start, end)) or start > end:
            raise ValueError("Expected an ordered YYYY-MM-DD date range")
        options = ["--adjust", "forward" if adjusted else "none", "--session", "intraday"]
        recent = False
        try:
            rows = self._read(["kline", "history", symbol, "--period", "day", "--start", start,
                               "--end", end, *options])
        except subprocess.CalledProcessError as exc:
            # Longbridge separately offers a bounded recent series. Only use it on
            # the documented history-symbol quota response, never on auth errors.
            try:
                error = json.loads(exc.stderr or b"{}")["error"]["code"]
            except (ValueError, KeyError, TypeError):
                error = None
            if error != 301607:
                raise
            recent = True
            rows = self._read(["kline", symbol, "--period", "day", "--count", "500", *options])
        df = pd.DataFrame(rows)
        if df.empty:
            raise ValueError("No Longbridge candles")
        stamps = pd.to_datetime(df["time"], utc=True)
        df["date"] = stamps.dt.tz_convert(MARKET_TIMEZONE[market]).dt.strftime("%Y-%m-%d")
        if recent and len(df) >= 500 and df.date.min() > start:
            raise ValueError("Recent Longbridge window does not cover requested history")
        df = df.loc[df.date.between(start, end)].sort_values("date").reset_index(drop=True)
        if df.empty or df.date.duplicated().any():
            raise ValueError("No unique candles inside the requested window")
        for key in ("open", "high", "low", "close", "volume", "turnover"):
            df[key] = pd.to_numeric(df[key], errors="coerce")
        df.attrs["price_basis"] = "qfq" if adjusted else "day"
        return df
