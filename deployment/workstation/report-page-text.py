"""Read one verified RAG citation in memory. Never log or persist its signed URL."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

PRIVATE = Path(os.environ["LOCALAPPDATA"]) / "DailyNewsRuntime/report-ideas"
sys.path[:0] = [str(PRIVATE / "pdf-lib"), str(PRIVATE / "pdfium-lib")]
MAX_BYTES = 32 * 1024 * 1024
PREFIX = "/prod-tgrag-app-document-bucket/ie-dev/iid-consultant/内装開発技術報告書/"


class StopRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def readable(text):
    # Some PDFs decode as Latin-1/CID bytes interspersed with a legible footer.
    return bool(re.search("[ぁ-んァ-ヶ一-鿿]", text) and
                not re.search(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ufffd]", text))


def extract(raw, page):
    if type(page) is not int or page < 1 or not raw.startswith(b"%PDF-") or len(raw) > MAX_BYTES:
        return "", "invalid-pdf"
    try:
        from pypdf import PdfReader
        text = PdfReader(io.BytesIO(raw)).pages[page-1].extract_text() or ""
        if readable(text):
            return text[:100000], "pypdf"
    except Exception:
        pass
    try:
        import pypdfium2 as pdfium
    except ImportError:
        return "", "pdfium-unavailable"
    with pdfium.PdfDocument(raw) as pdf:
        if page > len(pdf):
            return "", "out-of-range"
        pg = pdf[page-1]
        try:
            layer = pg.get_textpage()
            try:
                text = layer.get_text_bounded()
            finally:
                layer.close()
        finally:
            pg.close()
    return (text[:100000], "pdfium") if readable(text) else ("", "unreadable")


def target_for(link, document, page):
    target = urllib.parse.urlsplit(link)
    path = urllib.parse.unquote(target.path)
    if (target.scheme != "https" or target.netloc != "s3.amazonaws.com"
            or not urllib.parse.parse_qs(target.query).get("X-Amz-Signature")
            or not document.lower().endswith(".pdf") or path.split("/")[-1] != document
            or not path.startswith(PREFIX) or "\\" in path
            or any(part in (".", "..") for part in path.split("/"))
            or type(page) is not int or page < 1):
        raise ValueError("Invalid official source")
    return target._replace(fragment="").geturl()


def read(data):
    link = target_for(data["url"], data["doc"], data["page"])
    registry = urllib.request.getproxies_registry()
    proxies = {k: v for k, v in registry.items() if k in ("http", "https")}
    opener = urllib.request.build_opener(StopRedirect(), urllib.request.ProxyHandler(proxies),
                                         urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(link, timeout=25) as response:
            if int(response.headers.get("Content-Length") or 0) > MAX_BYTES:
                return {"stage": "oversize"}
            raw = response.read(MAX_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"stage": "download", "error": type(exc).__name__}
    text, engine = extract(raw, data["page"])
    return {"stage": "read" if text else engine, "text": text, "engine": engine,
            "sha256": hashlib.sha256(raw).hexdigest()}


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].isdigit():
        # Preserve the original in-memory, stdin PDF interface.
        content, _ = extract(sys.stdin.buffer.read(MAX_BYTES + 1), int(sys.argv[1]))
        sys.stdout.buffer.write(content.encode("utf-8"))
    else:
        try:
            result = read(json.loads(sys.stdin.buffer.read(32768)))
        except Exception as error:
            result = {"stage": "reader", "error": type(error).__name__}
        print(json.dumps(result, ensure_ascii=True))
