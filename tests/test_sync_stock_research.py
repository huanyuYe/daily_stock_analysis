import subprocess
from types import SimpleNamespace

import pytest

from scripts.sync_stock_research import sync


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
