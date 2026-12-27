"""Publish a complete private artifact in place on the destination filesystem."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile


def write_atomic(path: Path, text: str | bytes) -> None:
    """Replace a file with private bytes or UTF-8 text, preserving the old file on failure."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(text.encode("utf-8") if isinstance(text, str) else text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
