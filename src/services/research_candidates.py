"""Candidate identifiers and deterministic sampling shared by discovery and reporting."""

import hashlib
import re


BUCKETS = ("同业对照", "低相关", "基金观察", "跨行业探索")


def stable_key(seed: str, code: str) -> float:
    # Independent of Python hash randomization, input ordering and worker count.
    raw = hashlib.sha256(f"{seed}|{code}".encode()).digest()
    return (int.from_bytes(raw[:6], "big") + 1) / (2**48 + 1)


def valid_code(code: str, market: str) -> bool:
    patterns = {"cn": r"[0-9]{6}", "hk": r"HK[0-9]{5}", "us": r"[A-Z][A-Z0-9.-]{0,10}"}
    return market in patterns and bool(re.fullmatch(patterns[market], code))
