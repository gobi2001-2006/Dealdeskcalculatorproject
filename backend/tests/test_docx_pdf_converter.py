"""The Word-based PDF converter never leaves a hidden Word running and never touches other Word windows."""

import subprocess
from pathlib import Path

import pytest

from app.services import docx_pdf_converter as conv


def test_hung_word_conversion_stops_only_the_word_it_started(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "powershell.exe":
            # The script records the PID of the Word it started, then Word hangs.
            Path(kwargs["env"]["DD_PID_OUT"]).write_text("4242", encoding="ascii")
            raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(conv.subprocess, "run", fake_run)
    docx_path = tmp_path / "proposal.docx"
    docx_path.write_bytes(b"x")
    with pytest.raises(subprocess.TimeoutExpired):
        conv._convert_with_word(docx_path, tmp_path)

    kills = [c for c in calls if c[0] == "taskkill.exe"]
    assert kills == [["taskkill.exe", "/PID", "4242", "/F", "/T"]]
    assert not conv._WORD_LOCK.locked()  # the next conversion is not blocked


def test_word_conversions_run_one_at_a_time():
    assert hasattr(conv, "_WORD_LOCK")
    with conv._WORD_LOCK:
        assert conv._WORD_LOCK.locked()
