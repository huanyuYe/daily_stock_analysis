import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts.sync_stock_research import published_snapshot, sync
from src.services.research_snapshot import as_html
from src.utils.private_files import write_atomic


def test_sync_from_another_directory_requires_only_the_standard_library(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "sync_stock_research.py"
    subprocess.run([sys.executable, "-S", str(script), "--help"], cwd=tmp_path, check=True)


def test_snapshot_roundtrip_escapes_embedded_html_with_the_production_template():
    template = Path(__file__).resolve().parents[1] / "templates" / "research.html"
    payload = {"generated": "2026-12-24", "assets": [{"name": "中文</script>&<b>"}]}
    page = as_html(template.read_text(encoding="utf-8"), payload)
    assert "中文</script>" not in page
    assert published_snapshot(page.encode()) == payload


@pytest.mark.parametrize("data", [b"\x00\x89\xff", "多行\n文本"])
def test_private_atomic_replace_preserves_previous_bytes_on_failure(tmp_path, monkeypatch, data):
    path = tmp_path / "private" / "snapshot"
    write_atomic(path, data)
    original = data if isinstance(data, bytes) else data.encode("utf-8")
    assert path.read_bytes() == original
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0

    def deny_replace(_source, _target):
        raise PermissionError("read-only")

    monkeypatch.setattr(os, "replace", deny_replace)
    with pytest.raises(PermissionError):
        write_atomic(path, "incomplete")
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == original


def test_private_ssh_pull_replaces_only_after_payload_validation(monkeypatch, tmp_path):
    path = tmp_path / "index.html"
    path.write_text("previous")
    result = SimpleNamespace(stdout=b'<!doctype html><html></html>')

    def run(cmd, **options):
        assert "StrictHostKeyChecking=yes" in cmd and "ClearAllForwardings=yes" in cmd
        assert options["check"]
        return result

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValueError):
        sync("example", "/path/to/news.html", path)
    assert path.read_text() == "previous"
    result.stdout = (b'<!doctype html><html><script id="payload" type="application/json">'
                     b'{"generated":"2026-12-24","assets":[{}]}</script></html>')
    sync("user@host", "/path/to/news.html", path)
    assert path.read_bytes() == result.stdout
    assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("host,remote", [
    ("-J", "/valid.html"), ("localhost", "/tmp/test;echo.html"), ("localhost", "/tmp/../file.html"),
])
def test_remote_arguments_must_be_literal(host, remote, tmp_path):
    with pytest.raises(ValueError):
        sync(host, remote, tmp_path / "local.html")
