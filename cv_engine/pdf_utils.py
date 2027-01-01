"""Document discovery and text extraction (PDF / DOCX / TXT)."""
import unicodedata
from pathlib import Path


def is_junk(name: str) -> bool:
    """True for macOS AppleDouble (._*), .DS_Store and Office lock files."""
    return name.startswith("._") or name == ".DS_Store" or name.startswith("~$")


def iter_documents(folder):
    """Yield every supported document under `folder`, skipping junk files."""
    folder = Path(folder)
    for p in sorted(folder.rglob("*")):
        if not p.is_file():
            continue
        if is_junk(p.name):
            continue
        if p.suffix.lower() in (".pdf", ".docx", ".doc", ".txt"):
            yield p


def extract_text(path):
    """Return (text, ok, error). ok=False means the text could not be read."""
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        return _extract_pdf(path)
    if suffix == ".docx":
        return _extract_docx(path)
    if suffix == ".doc":
        return ("", False, "Unsupported: legacy .doc binary format - save as .docx or PDF")
    if suffix == ".txt":
        try:
            return (Path(path).read_text(encoding="utf-8", errors="replace"), True, None)
        except Exception as e:  # pragma: no cover
            return ("", False, str(e))
    return ("", False, f"Unsupported format {suffix}")


def _extract_pdf(path):
    from pypdf import PdfReader
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                pass
        parts = []
        for page in reader.pages:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                parts.append("")
        text = "\n".join(parts).replace("\x00", "")
        return (text, True, None)
    except Exception as e:
        return ("", False, str(e))


def _extract_docx(path):
    from docx import Document
    try:
        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        return ("\n".join(parts), True, None)
    except Exception as e:
        return ("", False, str(e))


# ---- Normalization & similarity helpers (used by dedup) ----

def normalize_text(text, max_tokens=4000):
    """Lowercase, strip accents and punctuation, collapse whitespace -> tokens."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = "".join(ch.lower() if ch.isalnum() else " " for ch in text)
    return text.split()[:max_tokens]


def shingles(tokens, k=4):
    """Token 4-grams as a frozenset, for Jaccard similarity."""
    if len(tokens) < k:
        return frozenset(tokens) if tokens else frozenset()
    return frozenset(tuple(tokens[i:i + k]) for i in range(len(tokens) - k + 1))


def jaccard(a, b):
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)
