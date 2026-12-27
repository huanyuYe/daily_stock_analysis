"""Pull a private report over an existing verified SSH connection."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import webbrowser


def published_snapshot(data: bytes) -> dict:
    """Read the embedded data without executing the dashboard's JavaScript."""
    if not data.startswith(b"<!doctype html>") or not data.rstrip().endswith(b"</html>"):
        raise ValueError("Incomplete or unexpected remote report")
    body, close, _ = data.partition(b'<script id="payload" type="application/json">')[2].partition(b"</script>")
    if not close:
        raise ValueError("Missing dashboard payload")
    payload = json.loads(body)
    if not isinstance(payload, dict) or not payload.get("generated") or not payload.get("assets"):
        raise ValueError("Missing dashboard payload")
    return payload


def sync(host: str, remote_file: str, output: Path) -> None:
    if not re.fullmatch(r"[\w.]+(?:[\w.@-]*[\w])?", host, re.ASCII):
        raise ValueError("Expected an SSH alias or user@host")
    if (not re.fullmatch(r"/[A-Za-z0-9_./-]+\.html", remote_file)
            or ".." in Path(remote_file).parts or output.suffix.lower() != ".html"):
        raise ValueError("Expected an absolute remote HTML path and local HTML destination")
    data = subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
         "-o", "ClearAllForwardings=yes", host,
         f"if test -r {remote_file}; then cat -- {remote_file}; else sudo -n cat -- {remote_file}; fi"],
        capture_output=True, check=True, timeout=90,
    ).stdout
    payload = published_snapshot(data)
    output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=output.parent, prefix=".research-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, output)
    finally:
        Path(name).unlink(missing_ok=True)
    print(payload["generated"], output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--remote-file", required=True)
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "reports/research/index.html")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    sync(args.host, args.remote_file, args.output)
    if args.open:
        webbrowser.open(args.output.resolve().as_uri())
