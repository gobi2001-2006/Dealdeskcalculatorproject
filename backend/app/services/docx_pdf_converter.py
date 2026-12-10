"""Convert the generated proposal DOCX into a PDF of the SAME document.

The PDF export must be the full proposal (Executive Summary through Annexure 3), identical to the
Word export. Rendering Word layout is done by an office engine, tried in this order:

1. LibreOffice (headless `soffice`): the server-side choice, also on Linux. Found via the
   DEALDESK_SOFFICE_PATH setting, the PATH, or the standard Windows install folders.
2. Microsoft Word (Windows only), driven through PowerShell COM automation, so no extra Python
   package is needed.

If neither is available, `convert_docx_to_pdf` raises PdfConverterUnavailable and the caller decides
what to do (the export route then falls back to the commercial-summary PDF and says so).
"""

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = int(os.getenv("DEALDESK_PDF_TIMEOUT_SECONDS", "180"))

_WINDOWS_SOFFICE = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
)

# Word COM: open read-only with every prompt switched off, export as PDF (17 = wdFormatPDF), always
# quit Word. The PID of the Word process this script started is written to DD_PID_OUT first, so a
# conversion that hangs can be stopped without touching any other Word window.
_WORD_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$before = @(Get-Process WINWORD -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$word = New-Object -ComObject Word.Application
$mine = @(Get-Process WINWORD -ErrorAction SilentlyContinue | Where-Object { $before -notcontains $_.Id } | ForEach-Object { $_.Id })
Set-Content -Path $env:DD_PID_OUT -Value ($mine -join ',') -Encoding ascii
$word.Visible = $false
$word.DisplayAlerts = 0
$word.Options.SaveNormalPrompt = $false
try {
    # FileName, ConfirmConversions, ReadOnly, AddToRecentFiles, Password, PasswordTemplate, Revert,
    # WritePassword, WritePasswordTemplate, Format, Encoding, Visible, OpenAndRepair, ..., NoEncodingDialog
    $doc = $word.Documents.Open($env:DD_DOCX_IN, $false, $true, $false, '', '', $true, '', '', 0, [Type]::Missing, $false, $false, [Type]::Missing, $true)
    try { $doc.SaveAs([ref]$env:DD_PDF_OUT, [ref]17) } finally { $doc.Close([ref]0) }
} finally {
    $word.NormalTemplate.Saved = $true
    $word.Quit([ref]0)
    [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($word)
}
"""

# Word instances started side by side compete for Word's shared Normal template and can wait on an
# invisible prompt forever, so Word conversions run one at a time.
_WORD_LOCK = threading.Lock()


class PdfConverterUnavailable(RuntimeError):
    """No office engine could convert the DOCX on this server."""


def _soffice_path() -> Optional[str]:
    configured = os.getenv("DEALDESK_SOFFICE_PATH")
    if configured and Path(configured).exists():
        return configured
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform.startswith("win"):
        for candidate in _WINDOWS_SOFFICE:
            if Path(candidate).exists():
                return candidate
    return None


def _convert_with_libreoffice(soffice: str, docx_path: Path, out_dir: Path) -> Path:
    # A private profile directory lets several conversions run side by side.
    profile = out_dir / "lo-profile"
    subprocess.run(
        [soffice, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--norestore",
         "--convert-to", "pdf", "--outdir", str(out_dir), str(docx_path)],
        check=True, capture_output=True, timeout=TIMEOUT_SECONDS,
    )
    pdf = out_dir / (docx_path.stem + ".pdf")
    if not pdf.exists():
        raise RuntimeError("LibreOffice did not produce a PDF.")
    return pdf


def _stop_started_word(pid_file: Path) -> None:
    """Stop only the Word process(es) this conversion started (their PIDs were recorded at start)."""
    try:
        pids = [p for p in pid_file.read_text(encoding="ascii").strip().split(",") if p.strip().isdigit()]
    except OSError:
        return
    for pid in pids:
        subprocess.run(["taskkill.exe", "/PID", pid, "/F", "/T"], capture_output=True, timeout=30)
        logger.warning("Stopped Microsoft Word process %s left by a PDF conversion that did not finish.", pid)


def _convert_with_word(docx_path: Path, out_dir: Path) -> Path:
    pdf = out_dir / (docx_path.stem + ".pdf")
    pid_file = out_dir / "word.pid"
    env = {**os.environ, "DD_DOCX_IN": str(docx_path), "DD_PDF_OUT": str(pdf), "DD_PID_OUT": str(pid_file)}
    with _WORD_LOCK:
        try:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", _WORD_SCRIPT],
                check=True, capture_output=True, timeout=TIMEOUT_SECONDS, env=env,
            )
        except Exception:
            _stop_started_word(pid_file)  # never leave a hidden Word running after a failure
            raise
    if not pdf.exists():
        raise RuntimeError("Microsoft Word did not produce a PDF.")
    return pdf


def convert_docx_to_pdf(docx_bytes: bytes) -> bytes:
    """Return the PDF bytes of the given DOCX, or raise PdfConverterUnavailable."""
    errors = []
    with tempfile.TemporaryDirectory(prefix="dealdesk-pdf-") as tmp:
        out_dir = Path(tmp)
        docx_path = out_dir / "proposal.docx"
        docx_path.write_bytes(docx_bytes)

        soffice = _soffice_path()
        if soffice:
            try:
                return _convert_with_libreoffice(soffice, docx_path, out_dir).read_bytes()
            except Exception as exc:  # try the next engine
                errors.append(f"LibreOffice: {exc}")
                logger.warning("LibreOffice PDF conversion failed: %s", exc)

        if sys.platform.startswith("win") and os.getenv("DEALDESK_PDF_ALLOW_WORD", "true").lower() != "false":
            try:
                return _convert_with_word(docx_path, out_dir).read_bytes()
            except Exception as exc:
                errors.append(f"Microsoft Word: {exc}")
                logger.warning("Microsoft Word PDF conversion failed: %s", exc)

    raise PdfConverterUnavailable(
        "No PDF converter is available on this server (install LibreOffice or set DEALDESK_SOFFICE_PATH)."
        + (f" Details: {'; '.join(errors)}" if errors else "")
    )
