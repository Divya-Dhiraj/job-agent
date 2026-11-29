"""Your additional application documents (certificates, reference letters, transcripts…).

Stored in profile/documents/ (private, gitignored) with an index. Form pre-fill attaches them in the right
upload fields; a field that takes only one file gets one combined PDF.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from . import config

DOC_DIR = config.PROFILE_DIR / "documents"
INDEX = DOC_DIR / "index.yaml"
TYPES = {"certificate": "🎓 Certificate / degree", "reference": "📝 Reference letter", "transcript": "📄 Transcript",
         "other": "📎 Other"}
ORDER = ["certificate", "transcript", "reference", "other"]   # order inside a combined "attachments" PDF


@dataclass
class Document:
    id: str
    type: str
    label: str
    file: str            # file name inside DOC_DIR

    @property
    def path(self) -> Path:
        return DOC_DIR / self.file


def _load() -> list[Document]:
    if not INDEX.exists():
        return []
    return [Document(**d) for d in yaml.safe_load(INDEX.read_text(encoding="utf-8")) or []]


def _save(docs: list[Document]) -> None:
    DOC_DIR.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(yaml.safe_dump([asdict(d) for d in docs], allow_unicode=True, sort_keys=False), encoding="utf-8")


def guess_type(name: str) -> str:
    n = name.lower()
    if re.search(r"zeugnis|reference|referenz|empfehlung|recommend|arbeitszeugnis", n):
        return "reference"
    if re.search(r"transcript|notenspiegel|leistungs|grades", n):
        return "transcript"
    if re.search(r"certificate|zertifikat|bescheinigung|degree|diploma|urkunde|provisional|abschluss|bachelor|master", n):
        return "certificate"
    return "other"


def _to_pdf(src: Path) -> Path:
    if src.suffix.lower() == ".pdf":
        return src
    if src.suffix.lower() in (".jpg", ".jpeg", ".png", ".heic", ".tif", ".tiff"):
        out = src.with_suffix(".pdf")
        subprocess.run(["sips", "-s", "format", "pdf", str(src), "--out", str(out)], capture_output=True, check=True)
        return out
    raise ValueError("Please send a PDF or a photo (JPG/PNG) of the document.")


def add(src: str | Path, doc_type: str, label: str | None = None) -> Document:
    src = _to_pdf(Path(src))
    if doc_type not in TYPES:
        doc_type = guess_type(src.name)
    label = (label or re.sub(r"[_-]+", " ", src.stem)).strip()[:80]
    safe = re.sub(r"[^\w.-]+", "_", label)[:60] or "document"
    DOC_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{safe}.pdf"
    i = 2
    while (DOC_DIR / name).exists():
        name = f"{safe}_{i}.pdf"; i += 1
    shutil.copy(src, DOC_DIR / name)
    doc = Document(id=uuid.uuid4().hex[:8], type=doc_type, label=label, file=name)
    docs = _load() + [doc]
    _save(docs)
    return doc


def all_docs() -> list[Document]:
    """Indexed documents; PDFs dropped into the folder by hand are picked up automatically."""
    docs = [d for d in _load() if d.path.exists()]
    known = {d.file for d in docs}
    added = False
    for f in sorted(DOC_DIR.glob("*.pdf")) if DOC_DIR.exists() else []:
        if f.name not in known:
            docs.append(Document(id=uuid.uuid4().hex[:8], type=guess_type(f.name), label=f.stem.replace("_", " "), file=f.name))
            added = True
    if added or len(docs) != len(_load()):
        _save(docs)
    return sorted(docs, key=lambda d: (ORDER.index(d.type) if d.type in ORDER else 9, d.label.lower()))


def get(doc_id: str) -> Document | None:
    return next((d for d in all_docs() if d.id == doc_id), None)


def remove(doc_id: str) -> bool:
    docs = all_docs()
    doc = next((d for d in docs if d.id == doc_id), None)
    if not doc:
        return False
    doc.path.unlink(missing_ok=True)
    _save([d for d in docs if d.id != doc_id])
    return True


def relabel(doc_id: str, label: str = None, doc_type: str = None) -> Document | None:
    docs = all_docs()
    for d in docs:
        if d.id == doc_id:
            d.label = (label or d.label)[:80]
            d.type = doc_type if doc_type in TYPES else d.type
    _save(docs)
    return get(doc_id)


def combine(paths: list[str | Path], out: Path) -> Path:
    """Merge several PDFs into one (for upload fields that accept a single file)."""
    from pypdf import PdfWriter
    w = PdfWriter()
    for p in paths:
        w.append(str(p))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("wb") as fh:
        w.write(fh)
    return out


# ---------------------------------------------------------------- 📸 application photo (Bewerbungsfoto)
# Kept apart from the PDF documents: it is never merged into a combined PDF and only goes into upload fields
# that ask for a photo. The original stays as it is; the copy that gets uploaded is web-sized (≤ 800 px, small
# file), because many forms reject photos over 1–2 MB.

PHOTO_DIR = DOC_DIR / "photo"
PHOTO_ORIGINAL = PHOTO_DIR / "original.jpg"
PHOTO_MAX_PX = 800


def _photo_name() -> str:
    try:
        from .apply.dispatch import _person
        p = _person()
        stem = f"{p['first_name']}_{p['last_name']}".replace(" ", "_").strip("_")
    except Exception:
        stem = ""
    return f"{stem or 'Application'}_Photo.jpg"


def photo() -> Path | None:
    """The web-sized photo to upload, or None if you haven't added one."""
    if not PHOTO_DIR.exists():
        return None
    return next(iter(sorted(p for p in PHOTO_DIR.glob("*_Photo.jpg"))), None)


def save_photo(src: str | Path) -> Path:
    """Store your photo: the original + a web-sized JPEG used for uploads. Replaces an earlier photo."""
    src = Path(src)
    if src.suffix.lower() not in (".jpg", ".jpeg", ".png", ".heic", ".webp"):
        raise ValueError("Please use a JPG, PNG or HEIC photo.")
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    for old in PHOTO_DIR.glob("*.jpg"):
        old.unlink()
    if src.suffix.lower() in (".jpg", ".jpeg"):
        shutil.copy(src, PHOTO_ORIGINAL)            # the original, byte for byte
    else:
        subprocess.run(["sips", "-s", "format", "jpeg", str(src), "--out", str(PHOTO_ORIGINAL)], capture_output=True, check=True)
    out = PHOTO_DIR / _photo_name()
    subprocess.run(["sips", "-s", "format", "jpeg", "-s", "formatOptions", "85", "-Z", str(PHOTO_MAX_PX),
                    str(PHOTO_ORIGINAL), "--out", str(out)], capture_output=True, check=True)
    return out


def remove_photo() -> bool:
    if not PHOTO_DIR.exists():
        return False
    gone = False
    for p in PHOTO_DIR.glob("*.jpg"):
        p.unlink(); gone = True
    return gone
