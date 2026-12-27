"""Pull a private report over an existing verified SSH connection."""

import argparse
from pathlib import Path
import re
import subprocess
import sys
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.services.research_snapshot import published_snapshot
from src.utils.private_files import write_atomic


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
    write_atomic(output, data)
    print(payload["generated"], output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True)
    parser.add_argument("--remote-file", required=True)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/research/index.html")
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    sync(args.host, args.remote_file, args.output)
    if args.open:
        webbrowser.open(args.output.resolve().as_uri())
