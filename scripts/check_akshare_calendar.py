"""Check that the bundle contains the calendar used by this exact AkShare wheel."""

from importlib.metadata import distribution
from pathlib import Path
import sys


def verify_calendar(root: Path, package) -> Path:
    matches = [f for f in package.files or () if f.parts[0] == "akshare" and f.name == "calendar.json"]
    if len(matches) != 1:
        raise ValueError("Expected one calendar.json in the installed AkShare distribution")
    path = matches[0]
    data = Path(package.locate_file(path)).read_bytes()
    for directory in (root / "_internal", root):
        artifact = directory / path
        if artifact.is_file():
            if not data or artifact.read_bytes() != data:
                raise ValueError(f"Packaged AkShare calendar differs from the installed wheel at {artifact}")
            return artifact
    raise FileNotFoundError(f"Packaged AkShare calendar {path} not found under {root}")


if __name__ == "__main__":
    print("Verified", verify_calendar(Path(sys.argv[1]), distribution("akshare")))
