"""Read one citation page in memory using the workstation's private PDF reader."""
import io
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(os.environ["LOCALAPPDATA"]) / "DailyNewsRuntime/report-ideas/pdf-lib"))
from pypdf import PdfReader

data = sys.stdin.buffer.read(32 * 1024 * 1024 + 1)
if len(data) > 32 * 1024 * 1024 or not data.startswith(b"%PDF-"):
    raise ValueError("Unsupported PDF")
reader = PdfReader(io.BytesIO(data))
number = int(sys.argv[1])
if not 1 <= number <= len(reader.pages):
    raise ValueError("Page out of range")
sys.stdout.buffer.write((reader.pages[number-1].extract_text() or "")[:100000].encode("utf-8"))
