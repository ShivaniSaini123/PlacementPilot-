"""Safe PDF/text ingestion and evidence-backed placement notice parser.

All extracted fields preserve original source text, 1-based page number,
paragraph index, confidence score, and verification status without ever
fabricating missing information. Uploaded document text is treated strictly
as untrusted passive data.
"""

import hashlib
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from uuid import uuid4

import fitz  # PyMuPDF

from app.tools.eligibility_engine import BRANCH_ALIASES, normalize_branch_name

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_EXTENSIONS = frozenset({".pdf", ".txt"})
ALLOWED_MIME_TYPES = frozenset(
    {"application/pdf", "text/plain", "application/octet-stream", ""}
)
UPLOADS_DIR = Path(__file__).resolve().parents[2] / "uploads" / "notices"

OCRCallable = Callable[[bytes, int], str]


class NoticeProcessingError(Exception):
    """Sanitized error raised when an uploaded document cannot be safely processed."""

    def __init__(self, code: str, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save_uploaded_bytes(data: bytes, extension: str) -> str:
    """Persist raw upload bytes under isolated uploads/notices/ using a UUID filename."""
    safe_ext = extension.lower() if extension.lower() in ALLOWED_EXTENSIONS else ".bin"
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    storage_key = f"{uuid4().hex}{safe_ext}"
    target = (UPLOADS_DIR / storage_key).resolve()
    if UPLOADS_DIR.resolve() not in target.parents:
        raise NoticeProcessingError("INVALID_STORAGE_PATH", "Invalid upload storage path.", status_code=500)
    target.write_bytes(data)
    return storage_key


_NUMBERED_SECTION_RE = re.compile(r"^\d+[\.\-\)]\s+\S")
_BULLET_LINE_RE = re.compile(r"^(?:[•\*\u2022\u25cf\u25e6\-–])\s+\S")
_KEY_VALUE_LINE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 /\(\)\-]{1,48}[:\-–\ufffd]\s+\S")
_KNOWN_STANDALONE_LABEL_RE = re.compile(
    r"^(?:"
    r"company(?:\s+name)?|name\s+of\s+(?:the\s+)?(?:organization|organisation|company)|organization|organisation|recruiter|hiring\s+company|employer|"
    r"about\s+(?:the\s+)?company|official\s+website|website|"
    r"role|position|job\s+title|opportunity\s+title|designation|profile|opening|"
    r"name\s+of\s+(?:the\s+)?posts?|posts?(?:\s+offered)?|"
    r"job\s+category|employment\s+type|job\s+type|internship\s+duration|duration|"
    r"(?:work|job|posting|joining)\s+locations?|locations?|"
    r"work\s+(?:mode|arrangement)|"
    r"degree(?:\s+requirements?)?|eligible\s+degrees?|eligible\s+branches?|branches?|"
    r"courses?\s+eligible|eligibility\s+criteria|attention|"
    r"(?:min(?:imum)?\s+)?(?:cgpa|cpi|gpa)(?:\s+(?:cutoff|cut-off|criteria|requirement|required))?(?:\s*\([^)\n]{1,35}\))?|"
    r"graduation\s+year|(?:eligible\s+)?batch|passing\s+out(?:\s+year)?|year\s+of\s+passing|"
    r"(?:active\s+|historical\s+)?backlogs?|education(?:al)?\s+gap|experience(?:\s+requirements?)?|"
    r"class\s*10(?:\s*/\s*class\s*12)?(?:\s+(?:cutoff|percentage|marks))?|class\s*12(?:\s+(?:cutoff|percentage|marks))?|"
    r"(?:monthly\s+|internship\s+)?stipend|annual\s+ctc(?:\s*/\s*full[- ]?time(?:\s+conversion)?)?|"
    r"ctc|package|compensation|base\s+salary|other\s+benefits|"
    r"(?:application|registration)\s+deadline|registration\s+link\s+last\s+date|"
    r"last\s+date\s+(?:to\s+(?:apply|register)|for\s+submission(?:\s+of\s+(?:biodata|bio-data|application|resume))?)|"
    r"closing\s+date|deadline|"
    r"registration\s+link|application\s+(?:link|channel|portal)|apply\s+(?:now|link)|"
    r"required\s+documents?|documents?\s+required|"
    r"selection\s+(?:process|rounds?)|interview\s+rounds?|hiring\s+process|interviews?\s+date|"
    r"tentative\s+joining\s+date|gender\s+preference|"
    r"recruitment\s+contact|notice\s+classification|number\s+of\s+openings"
    r")\s*[:\-–\ufffd]?$",
    re.IGNORECASE,
)
_MULTI_LINE_VALUE_LABEL_RE = re.compile(
    r"^(?:name\s+of\s+(?:the\s+)?posts?|posts?(?:\s+offered)?|"
    r"interview\s+rounds?|selection\s+(?:process|rounds?)|hiring\s+process|"
    r"courses?\s+eligible|attention|eligibility\s+criteria|interviews?\s+date)\b",
    re.IGNORECASE,
)


_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_ROUND_STOP_LABEL_RE = re.compile(
    r"^(?:tentative\s+joining\s+date|joining\s+locations?|work\s+location|job\s+location|"
    r"gender\s+preference|official\s+website|company\s+name|registration\s+link|"
    r"note\s*:|cc\s*:|with\s+regards\b|late\s+responses\b)",
    re.IGNORECASE,
)


def _strip_zero_width(text: str) -> str:
    return _ZERO_WIDTH_RE.sub("", text or "")


def _is_standalone_label(line: str) -> bool:
    return bool(_KNOWN_STANDALONE_LABEL_RE.fullmatch(_strip_zero_width(line).strip()))


def _merge_standalone_label_lines(lines: List[str]) -> List[str]:
    """Pair standalone (including multi-line wrapped) table labels with their following value line(s)."""
    merged: List[str] = []
    i = 0
    n = len(lines)
    while i < n:
        cur = _strip_zero_width(lines[i]).strip()
        if not cur:
            i += 1
            continue
        label_end = i
        matched_label: Optional[str] = None
        has_trailing_delim = bool(re.search(r"[:\-–\ufffd]\s*$", cur))
        if (
            not has_trailing_delim
            and not _KEY_VALUE_LINE_RE.match(cur)
            and not _NUMBERED_SECTION_RE.match(cur)
            and not _BULLET_LINE_RE.match(cur)
        ):
            # Prefer longest wrapped multi-line label (e.g. "Company\nName:" before bare "Company")
            for span in (3, 2):
                if i + span <= n:
                    candidate = " ".join(
                        cleaned
                        for ln in lines[i : i + span]
                        if (cleaned := _strip_zero_width(ln).strip())
                    )
                    if _is_standalone_label(candidate):
                        matched_label = candidate
                        label_end = i + span - 1
                        break
        if matched_label is None and _is_standalone_label(cur):
            matched_label = cur

        if matched_label is not None and label_end + 1 == n and label_end > i:
            merged.append(matched_label)
            i = label_end + 1
            continue

        if matched_label is not None and label_end + 1 < n:
            nxt = _strip_zero_width(lines[label_end + 1]).strip()
            allow_multi = bool(_MULTI_LINE_VALUE_LABEL_RE.match(matched_label))
            if (
                nxt
                and not _is_standalone_label(nxt)
                and (allow_multi or not _KEY_VALUE_LINE_RE.match(nxt))
            ):
                label = matched_label.rstrip(":-–\ufffd ").strip()
                val_parts = [nxt]
                j = label_end + 2
                if allow_multi:
                    # Keep bulleted/numbered/continuation lines attached until the next standalone label
                    is_rounds_label = bool(
                        re.search(r"\b(?:interview\s+rounds?|selection\s+(?:process|rounds?)|hiring\s+process)\b", label, re.IGNORECASE)
                    )
                    is_elig_label = bool(re.search(r"\beligibility\s+criteria\b", label, re.IGNORECASE))
                    is_post_label = bool(re.search(r"\b(?:name\s+of\s+(?:the\s+)?posts?|posts?(?:\s+offered)?)\b", label, re.IGNORECASE))
                    while j < n:
                        cont = _strip_zero_width(lines[j]).strip()
                        if not cont or _is_standalone_label(cont):
                            break
                        # Stop before a wrapped 2-line standalone label
                        if (
                            j + 1 < n
                            and not _NUMBERED_SECTION_RE.match(cont)
                            and not _BULLET_LINE_RE.match(cont)
                            and _is_standalone_label(f"{cont} {_strip_zero_width(lines[j + 1]).strip()}")
                        ):
                            break
                        if is_post_label and not _BULLET_LINE_RE.match(cont) and not val_parts[-1].endswith(","):
                            # Stop if we hit a known colon label line (e.g. "CTC: 5 LPA") or long prose;
                            # do NOT stop on hyphenated role names like "Executive - Quality".
                            if (":" in cont and _KEY_VALUE_LINE_RE.match(cont)) or len(cont) > 70:
                                break
                        if is_rounds_label:
                            val_parts.append(cont)
                            j += 1
                            continue
                        if is_elig_label:
                            if _KEY_VALUE_LINE_RE.match(cont):
                                break
                            val_parts.append(cont)
                            j += 1
                            continue
                        if (
                            _BULLET_LINE_RE.match(cont)
                            or _NUMBERED_SECTION_RE.match(cont)
                            or val_parts[-1].endswith(",")
                            or (is_post_label and len(val_parts) < 6 and len(cont) <= 60)
                        ):
                            val_parts.append(cont)
                            j += 1
                            continue
                        break
                    joiner = "\n" if is_rounds_label else (" " if is_elig_label else "\n")
                    merged.append(f"{label}:\n{joiner.join(val_parts)}" if joiner == "\n" else f"{label}: {' '.join(val_parts)}")
                    i = j
                    continue

                while val_parts[-1].endswith(",") and j < n:
                    cont = _strip_zero_width(lines[j]).strip()
                    if (
                        not cont
                        or _is_standalone_label(cont)
                        or _NUMBERED_SECTION_RE.match(cont)
                        or _KEY_VALUE_LINE_RE.match(cont)
                    ):
                        break
                    val_parts.append(cont)
                    j += 1
                merged.append(f"{label}: {' '.join(val_parts)}")
                i = j
                continue
        merged.append(cur)
        i += 1
    return merged


def _split_paragraphs(text: str) -> List[Dict[str, Any]]:
    """Split page text into clean 1-based paragraph entries."""
    cleaned_text = _strip_zero_width(text or "")
    chunks = [c.strip() for c in re.split(r"\n\s*\n+", cleaned_text) if c.strip()]
    if len(chunks) <= 1 and "\n" in cleaned_text:
        # Preserve line-delimited email/WhatsApp bullet lines and pair standalone table labels
        lines = [ln.strip() for ln in cleaned_text.splitlines() if ln.strip()]
        if lines:
            chunks = _merge_standalone_label_lines(lines)
    return [{"index": idx, "text": chunk} for idx, chunk in enumerate(chunks, start=1)]


def _extract_pdf_page_paragraphs(page: Any, raw_page_text: str) -> List[Dict[str, Any]]:
    """Reconstruct two-column/table label-value pairs using PyMuPDF text block coordinates."""
    try:
        raw_blocks = page.get_text("blocks") or []
    except Exception:
        return _split_paragraphs(raw_page_text)

    text_blocks = [
        (float(b[0]), float(b[1]), float(b[2]), float(b[3]), _strip_zero_width(str(b[4] or "")).strip())
        for b in raw_blocks
        if len(b) >= 7 and b[6] == 0 and _strip_zero_width(str(b[4] or "")).strip()
    ]
    if not text_blocks:
        return _split_paragraphs(raw_page_text)

    # Visual reading order (top-to-bottom bands, then left-to-right)
    text_blocks.sort(key=lambda b: (round(b[1] / 4.0), b[0]))

    # Group horizontally adjacent same-row cells (including multi-line cells whose vertical spans overlap)
    rows: List[List[Tuple[float, float, float, float, str]]] = []
    for blk in text_blocks:
        if rows:
            prev = rows[-1][-1]
            same_top = abs(blk[1] - prev[1]) <= 6.0
            vert_overlap = blk[1] < prev[3] - 1.0 and prev[1] < blk[3] - 1.0
            if (same_top or vert_overlap) and blk[0] > prev[2] - 4.0:
                rows[-1].append(blk)
                continue
        rows.append([blk])

    para_texts: List[str] = []
    for row in rows:
        if len(row) >= 2:
            left_text = " ".join(ln.strip() for ln in _strip_zero_width(row[0][4]).splitlines() if ln.strip())
            right_raw_lines = [
                ln.strip()
                for cell in row[1:]
                for ln in _strip_zero_width(cell[4]).splitlines()
                if ln.strip()
            ]
            right_text = " ".join(right_raw_lines).strip()
            if _is_standalone_label(left_text) and right_raw_lines:
                clean_label = left_text.rstrip(":-–\ufffd ").strip()
                if _MULTI_LINE_VALUE_LABEL_RE.match(clean_label) and len(right_raw_lines) >= 2:
                    para_texts.append(f"{clean_label}:\n" + "\n".join(right_raw_lines))
                else:
                    para_texts.append(f"{clean_label}: {right_text}")
                continue
            row_joined = " ".join(
                " ".join(ln.strip() for ln in _strip_zero_width(cell[4]).splitlines() if ln.strip())
                for cell in row
            ).strip()
            if row_joined:
                para_texts.append(row_joined)
            continue

        block_text = _strip_zero_width(row[0][4])
        block_lines = [ln.strip() for ln in block_text.splitlines() if ln.strip()]
        if (
            len(block_lines) >= 2
            and _is_standalone_label(block_lines[0])
            and not any(
                _is_standalone_label(ln) or _NUMBERED_SECTION_RE.match(ln)
                for ln in block_lines[1:]
            )
        ):
            label = block_lines[0].rstrip(":-–\ufffd ").strip()
            if _MULTI_LINE_VALUE_LABEL_RE.match(label) and len(block_lines) >= 3:
                para_texts.append(f"{label}:\n" + "\n".join(block_lines[1:]))
            else:
                para_texts.append(f"{label}: {' '.join(block_lines[1:])}")
        else:
            for item in _split_paragraphs(block_text):
                if item["text"]:
                    para_texts.append(item["text"])

    if not para_texts:
        return _split_paragraphs(raw_page_text)
    return [{"index": idx, "text": txt} for idx, txt in enumerate(para_texts, start=1)]


def _try_pymupdf_ocr(page: Any) -> str:
    """Attempt PyMuPDF built-in Tesseract OCR if installed on host; fail gracefully otherwise."""
    try:
        tp = page.get_textpage_ocr(flags=0, full=True)
        return (page.get_text("text", textpage=tp) or "").strip()
    except Exception:
        return ""


def extract_pdf_document(
    file_bytes: bytes,
    *,
    filename: Optional[str] = None,
    mime_type: Optional[str] = None,
    ocr_fn: Optional[OCRCallable] = None,
) -> Dict[str, Any]:
    """Validate and safely parse a multi-page PDF with scanned-page OCR fallback."""
    if not file_bytes:
        raise NoticeProcessingError("EMPTY_FILE", "Uploaded PDF file is empty.")
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise NoticeProcessingError(
            "FILE_TOO_LARGE",
            f"Uploaded file exceeds the maximum allowed size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
            status_code=413,
        )

    ext = Path(filename or "notice.pdf").suffix.lower()
    if ext and ext not in ALLOWED_EXTENSIONS:
        raise NoticeProcessingError(
            "UNSUPPORTED_FILE_TYPE",
            "Only PDF (.pdf) and plain text (.txt) files are supported.",
            status_code=415,
        )
    cleaned_mime = (mime_type or "").split(";")[0].strip().lower()
    if cleaned_mime and cleaned_mime not in ALLOWED_MIME_TYPES:
        raise NoticeProcessingError(
            "UNSUPPORTED_MIME_TYPE",
            "Unsupported file MIME type. Upload a valid PDF or plain text notice.",
            status_code=415,
        )

    if ext == ".txt" or cleaned_mime == "text/plain":
        try:
            decoded = file_bytes.decode("utf-8")
        except UnicodeDecodeError:
            decoded = file_bytes.decode("latin-1", errors="replace")
        return extract_text_document(decoded, filename=filename)

    if not file_bytes.lstrip().startswith(b"%PDF-"):
        raise NoticeProcessingError(
            "CORRUPTED_PDF",
            "The uploaded file does not appear to be a valid PDF document.",
        )

    try:
        doc = fitz.open(stream=file_bytes, filetype="pdf")
    except Exception:
        raise NoticeProcessingError(
            "CORRUPTED_PDF",
            "Could not parse the uploaded PDF. The file may be corrupted.",
        ) from None

    try:
        if doc.is_encrypted:
            raise NoticeProcessingError(
                "ENCRYPTED_PDF",
                "The uploaded PDF is password-protected or encrypted. Please upload an unlocked copy or paste the notice text.",
            )
        page_count = doc.page_count
        if page_count == 0:
            raise NoticeProcessingError(
                "EMPTY_PDF",
                "The uploaded PDF contains zero pages.",
            )

        pages: List[Dict[str, Any]] = []
        is_scanned = False
        ocr_used = False
        warnings: List[str] = []

        for idx in range(page_count):
            page = doc.load_page(idx)
            page_num = idx + 1
            raw_page_text = (page.get_text("text") or "").strip()

            used_page_ocr = False
            # Detect scanned page: little/no embedded text but embedded images exist
            has_images = bool(page.get_images(full=False))
            if len(raw_page_text) < 25 and has_images:
                is_scanned = True
                ocr_text = ""
                if ocr_fn is not None:
                    try:
                        pix = page.get_pixmap(dpi=150)
                        ocr_text = (ocr_fn(pix.tobytes("png"), page_num) or "").strip()
                    except Exception:
                        ocr_text = ""
                else:
                    ocr_text = _try_pymupdf_ocr(page)

                if ocr_text:
                    raw_page_text = ocr_text
                    ocr_used = True
                    used_page_ocr = True
                else:
                    warnings.append(
                        f"Page {page_num} appears to be a scanned image-only PDF without selectable text. "
                        "OCR is unavailable on this server; please paste the extracted notice text or upload a text-readable PDF."
                    )

            page_paragraphs = (
                _split_paragraphs(raw_page_text)
                if used_page_ocr
                else _extract_pdf_page_paragraphs(page, raw_page_text)
            )
            pages.append(
                {
                    "page": page_num,
                    "text": raw_page_text,
                    "paragraphs": page_paragraphs,
                }
            )

        combined_text = "\n\n".join(p["text"] for p in pages if p["text"]).strip()
        if not combined_text and not is_scanned:
            raise NoticeProcessingError(
                "EMPTY_PDF",
                "No readable text was found in the uploaded PDF.",
            )

        return {
            "source_type": "pdf",
            "page_count": page_count,
            "is_scanned": is_scanned,
            "ocr_used": ocr_used,
            "pages": pages,
            "raw_text": combined_text,
            "warnings": warnings,
            "sha256_hash": compute_sha256(file_bytes),
            "file_size_bytes": len(file_bytes),
        }
    finally:
        doc.close()


def extract_text_document(
    text: str,
    *,
    source_type: str = "pasted_text",
    filename: Optional[str] = None,
) -> Dict[str, Any]:
    """Normalize pasted text, email, WhatsApp announcement, or JD into page/paragraph structure."""
    cleaned = (text or "").strip()
    if len(cleaned) < 10:
        raise NoticeProcessingError(
            "EMPTY_TEXT",
            "Notice text must contain at least 10 characters.",
        )
    raw_bytes = cleaned.encode("utf-8")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise NoticeProcessingError(
            "TEXT_TOO_LARGE",
            "Pasted notice text exceeds maximum allowed size.",
            status_code=413,
        )

    # Support explicit page breaks (\f) if pasted from multi-page sources
    raw_pages = [p.strip() for p in cleaned.split("\f") if p.strip()] or [cleaned]
    pages = [
        {
            "page": idx,
            "text": page_text,
            "paragraphs": _split_paragraphs(page_text),
        }
        for idx, page_text in enumerate(raw_pages, start=1)
    ]
    return {
        "source_type": source_type,
        "page_count": len(pages),
        "is_scanned": False,
        "ocr_used": False,
        "pages": pages,
        "raw_text": cleaned,
        "warnings": [],
        "sha256_hash": compute_sha256(raw_bytes),
        "file_size_bytes": len(raw_bytes),
    }


# ---------------------------------------------------------------------------
# Evidence-backed structured notice field extractor
# ---------------------------------------------------------------------------


def _field(
    value: Any,
    *,
    source_text: Optional[str] = None,
    page: Optional[int] = None,
    paragraph: Optional[int] = None,
    confidence: float = 0.0,
    status: str = "Missing",
) -> Dict[str, Any]:
    return {
        "value": value,
        "source_text": (source_text[:260] if source_text else None),
        "page": page,
        "paragraph": paragraph,
        "confidence": round(max(0.0, min(1.0, float(confidence))), 2),
        "status": status,
    }


def _missing_field() -> Dict[str, Any]:
    return _field(None, confidence=0.0, status="Missing")


def _iter_paragraphs(pages: Sequence[Dict[str, Any]]) -> List[Tuple[int, int, str]]:
    out: List[Tuple[int, int, str]] = []
    for p in pages:
        page_num = int(p.get("page") or 1)
        paras = p.get("paragraphs") or []
        if paras:
            for item in paras:
                txt = str(item.get("text") or "").strip()
                if txt:
                    out.append((page_num, int(item.get("index") or 1), txt))
        else:
            txt = str(p.get("text") or "").strip()
            if txt:
                out.append((page_num, 1, txt))
    return out


_COMPANY_LINE_RE = re.compile(
    r"(?:^|\b)(?:company(?:\s+name)?|name\s+of\s+(?:the\s+)?(?:organization|organisation|company)|organization|organisation|recruiter|hiring\s+company|employer)\s*[:\-–]\s*([^\n,;]{2,100})",
    re.IGNORECASE,
)
_COMPANY_DRIVE_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&\.\-\s]{1,45}?)\s+(?:campus\s+(?:placement|recruitment|hiring|drive)|placement\s+drive|hiring\s+drive|recruitment\s+notice)\b"
)
_WEBSITE_RE = re.compile(r"\b(https?://(?:www\.)?[a-zA-Z0-9\-\.]+\.[a-zA-Z]{2,}(?:/[^\s\)\],]*)?)\b", re.IGNORECASE)
_SHORTENER_HOST_RE = re.compile(
    r"^https?://(?:www\.)?(?:tinyurl\.com|bit\.ly|rb\.gy|shorturl\.at|t\.ly|cutt\.ly|forms\.gle)/",
    re.IGNORECASE,
)
_ROLE_LINE_RE = re.compile(
    r"(?:^|\b)(?:role|position|job\s+title|opportunity\s+title|designation|profile|opening|name\s+of\s+(?:the\s+)?posts?|posts?(?:\s+offered)?)\s*[:\-–]\s*(.+)",
    re.IGNORECASE,
)
_LOCATION_LINE_RE = re.compile(
    r"(?:^|\b)(?:(?:work|job|posting|joining)\s+locations?|locations?)\s*[:\-–]\s*([^\n]{2,100})",
    re.IGNORECASE,
)
_CGPA_PATTERNS = (
    re.compile(
        r"(?:min(?:imum)?\s+)?(?:cgpa|cpi|gpa)"
        r"(?:\s*(?:cutoff|cut-off|criteria|criterion|requirement|required|threshold|score|eligibility))*"
        r"(?:\s*\([^)\n]{1,35}\))?"
        r"(?:\s*(?:is|of|should\s+be|must\s+be|at\s+least|minimum|min\.?|>=|>|≥|:|-|–))*"
        r"\s*(\d{1,2}(?:\.\d{1,2})?)(?![\d%]|(?:st|nd|rd|th)\b)"
        r"(?:\s*(?:/\s*(?:10(?:\.0)?|4(?:\.0)?)|out\s+of\s+(?:10(?:\.0)?|4(?:\.0)?)))?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?<!\d)(\d{1,2}(?:\.\d{1,2})?)(?!%)\s*(?:\+|and\s+above|or\s+above|or\s+higher)?\s*(?:cgpa|cpi|gpa)\b",
        re.IGNORECASE,
    ),
)
_GRAD_YEAR_LINE_RE = re.compile(
    r"(?:batch|graduation\s+year|passing\s+out|graduating|class\s+of|eligible\s+batch|year\s+of\s+passing)\s*[:\-–]?\s*([^\n]{0,60})",
    re.IGNORECASE,
)
_YEAR_TOKEN_RE = re.compile(r"\b(202[5-9]|203[0-2])\b")
_BACKLOG_ZERO_RE = re.compile(
    r"\b(?:no\s+(?:active|standing|current|live)?\s*backlogs?|zero\s+(?:active\s+)?backlogs?|0\s+(?:active\s+)?backlogs?|no\s+arrears|(?:active\s+)?backlogs?\s*[:\-–]\s*(?:not\s+allowed|none|nil))\b",
    re.IGNORECASE,
)
_BACKLOG_MAX_RE = re.compile(
    r"\b(?:max(?:imum)?|up\s*to|at\s+most|<=)\s*(\d+)\s*(?:active\s+)?(?:backlogs?|arrears?)\b|\b(?:active\s+)?backlogs?\s*[:\-–]\s*(\d+)\b",
    re.IGNORECASE,
)
_HIST_BACKLOG_ZERO_RE = re.compile(
    r"\b(no\s+(?:historical|history\s+of|dead|past)\s+(?:backlogs?|arrears?)|0\s+(?:historical|dead)\s+(?:backlogs?|arrears?)|zero\s+(?:historical|dead)\s+(?:backlogs?|arrears?))\b",
    re.IGNORECASE,
)
_HIST_BACKLOG_MAX_RE = re.compile(
    r"\b(?:max(?:imum)?|up\s*to|at\s+most|<=)\s*(\d+)\s*(?:historical|dead|past)\s+(?:backlogs?|arrears?)\b|\b(?:historical|dead)\s+(?:backlogs?|arrears?)\s*[:\-–]\s*(\d+)\b",
    re.IGNORECASE,
)
_CLASS_10_12_BOTH_RE = re.compile(
    r"(?:min(?:imum)?\s+)?(\d{2}(?:\.\d{1,2})?)\s*%"
    r"(?:\s*(?:(?:or|and|&)\s+(?:above|more|higher)|aggregate|marks|or\s+equivalent\s+cgpa))*"
    r"(?:\s*(?:in|across|for|of))?\s+"
    r"(?:(?:class\s*)?(?:10(?:th)?|x(?:th)?)\s*(?:and|&|/|,)\s*(?:class\s*)?(?:12(?:th)?|xii(?:th)?)|throughout)\b",
    re.IGNORECASE,
)
_CLASS_10_12_LABEL_FIRST_RE = re.compile(
    r"(?:class\s*)?(?:10(?:th)?|x(?:th)?)\s*(?:and|&|/|,)\s*(?:class\s*)?(?:12(?:th)?|xii(?:th)?)"
    r"((?:\s*(?:,|&|/|and)\s*(?:diploma(?:\s*\([^)\n]{1,25}\))?|engineering|graduation|b\.?\s*tech|b\.?\s*e\.?|m\.?\s*tech|degree|ug|undergraduate))*)"
    r"\s*(?:percentage|marks|aggregate|score|cutoff)?\s*"
    r"(?:[:\-–]|>=|>|≥|\bof\b|\bmin(?:imum)?\.?\b)\s*(?:min(?:imum)?\.?\s*|>=|>|≥|at\s+least\s+)?(\d{2}(?:\.\d{1,2})?)\s*%",
    re.IGNORECASE,
)
_CLASS_10_RE = re.compile(
    r"(?:(?:class\s*)?(?:10(?:th)?|x(?:th)?)|ssc|matric(?:ulation)?)\s*(?:percentage|marks|aggregate|score|cutoff)?(?:\s*(?:[:\-–=]|>=|>|≥|\bof\b|\bmin(?:imum)?\.?\b))*\s*(\d{2}(?:\.\d{1,2})?)\s*%|"
    r"(\d{2}(?:\.\d{1,2})?)\s*%(?:\s*(?:(?:or|and|&)\s+(?:above|more|higher)|aggregate|marks))*\s+(?:in|for)\s+(?:class\s*)?(?:10(?:th)?|x(?:th)?)\b",
    re.IGNORECASE,
)
_CLASS_12_RE = re.compile(
    r"(?:(?:class\s*)?(?:12(?:th)?|xii(?:th)?)|hsc|intermediate)\s*(?:percentage|marks|aggregate|score|cutoff)?(?:\s*(?:[:\-–=]|>=|>|≥|\bof\b|\bmin(?:imum)?\.?\b))*\s*(\d{2}(?:\.\d{1,2})?)\s*%|"
    r"(\d{2}(?:\.\d{1,2})?)\s*%(?:\s*(?:(?:or|and|&)\s+(?:above|more|higher)|aggregate|marks))*\s+(?:in|for)\s+(?:class\s*)?(?:12(?:th)?|xii(?:th)?)\b",
    re.IGNORECASE,
)
_GAP_ZERO_RE = re.compile(
    r"\b(no\s+(?:education(?:al)?|academic|study)\s+(?:gap|break)|"
    r"no\s+gap\s+(?:allowed|in\s+(?:education|academics?|studies))|"
    r"no\s+(?:year\s+drop|drop\s+year|academic\s+break)|"
    r"zero\s+(?:education(?:al)?|academic|study)?\s*gap|"
    r"0\s+(?:years?\s+)?(?:education(?:al)?|academic|study)?\s*gap)\b",
    re.IGNORECASE,
)
_GAP_MAX_RE = re.compile(
    r"\b(?:max(?:imum)?\.?|up\s*to|at\s+most|<=|not\s+(?:have\s+)?(?:a\s+total\s+of\s+)?more\s+than|no\s+more\s+than)\s*(\d+)\s*years?\s*(?:of\s+)?(?:education(?:al)?|academic|study)?\s*gap\b|"
    r"\b(?:(?:education(?:al)?|academic|study)\s+)?gap\s+of\s+(?:(?:max(?:imum)?\.?|up\s*to|at\s+most|<=|not\s+more\s+than|no\s+more\s+than)\s*)?(\d+)\s*years?\b|"
    r"\b(\d+)\s*years?\s*(?:of\s+)?(?:education(?:al)?|academic|study)?\s*gap\s+(?:allowed|permitted|acceptable|max(?:imum)?\.?)\b|"
    r"\b(?:education(?:al)?|academic|study)\s+(?:gap|break(?:\s+in\s+(?:studies|education))?)(?:\s+allowed)?\s*[:\-–]\s*(?:(?:max(?:imum)?\.?|up\s*to|at\s+most|<=)\s*)?(\d+)(?:\s*years?)?\b|"
    r"\b(?:max(?:imum)?\.?|up\s*to|at\s+most|<=)\s*(?:education(?:al)?|academic|study)?\s*gap\s*(?:of|:)?\s*(\d+)\s*years?\b|"
    r"\byear\s+drop\s*[:\-–]?\s*(?:(?:max(?:imum)?\.?|up\s*to|at\s+most|<=)\s*)?(\d+)\s*years?\b",
    re.IGNORECASE,
)
_DEGREE_PCT_RE = re.compile(
    r"(?:min(?:imum)?\.?\s+)?(\d{2}(?:\.\d{1,2})?)\s*%"
    r"(?:\s*(?:(?:or|and|&)\s+(?:above|more|higher)|aggregate|marks))*"
    r"(?:\s+(?:in|across|for))?\s+"
    r"(?:aggregate\s+in\s+)?(?:graduation|b\.?\s*tech|b\.?\s*e\.?|m\.?\s*tech|degree|engineering|undergraduate|\bug\b)|"
    r"(?:graduation|degree|b\.?\s*tech|b\.?\s*e\.?|engineering|undergraduate|\bug\b)\s*"
    r"(?:(?:percentage|aggregate|marks|score|cutoff)\s*(?:[:\-–]|>=|>|≥|\bof\b|\bmin(?:imum)?\.?\b)*|"
    r"(?:[:\-–]|>=|>|≥|\bmin(?:imum)?\.?\b)\s*(?:min(?:imum)?\.?\s*|>=|>|≥|at\s+least\s+)?)"
    r"\s*(\d{2}(?:\.\d{1,2})?)\s*%",
    re.IGNORECASE,
)
_ACROSS_DEGREE_CUE_RE = re.compile(
    r"(?:\band\s+(?:in\s+)?|[,/&]\s*(?:and\s+)?(?:in\s+)?|\b(?:in|across)\s+)(?:engineering|graduation|b\.?\s*tech|b\.?\s*e\.?|degree|undergraduate|\bug\b)\b",
    re.IGNORECASE,
)
_DEGREE_TOKEN_IN_LABEL_RE = re.compile(
    r"\b(?:engineering|graduation|b\.?\s*tech|b\.?\s*e\.?|m\.?\s*tech|degree|undergraduate|ug)\b",
    re.IGNORECASE,
)

# Evidence-based opportunity source classification patterns (never assume ON_CAMPUS blindly)
_POOL_CAMPUS_RE = re.compile(
    r"\b(pool(?:ed)?\s+(?:campus|placement|recruitment|hiring)?\s*drive|pool(?:ed)?\s+campus|joint\s+campus\s+drive|inter[- ]college\s+(?:campus\s+)?(?:placement|recruitment|drive)|multi[- ]college\s+(?:placement\s+)?drive)\b",
    re.IGNORECASE,
)
_OFF_CAMPUS_RE = re.compile(
    r"\b(off[- ]?campus(?:\s+(?:placement|recruitment|hiring|drive|opportunity))?|open\s+(?:recruitment|hiring)\s+drive|open\s+to\s+all\s+colleges|national\s+(?:hiring|qualifier|recruitment)\s+(?:drive|test|challenge))\b",
    re.IGNORECASE,
)
_ON_CAMPUS_RE = re.compile(
    r"(?:\bon[- ]?campus(?:\s+(?:placement|recruitment|hiring|drive|opportunity))?\b|"
    r"(?<!off[- ])(?<!off\s)(?<!pool[- ])(?<!pool\s)(?<!pooled\s)\bcampus\s+(?:placement|recruitment|hiring)\s+drive\b|"
    r"\bvisiting\s+(?:our\s+)?campus\b|"
    r"\bcollege[- ]specific\s+campus\s+drive\b|"
    r"\btraining\s*(?:and|&)\s*placement(?:\s+(?:cell|office|department))?\b|"
    r"\bdirectorate\s+of\s+placement(?:\s+(?:and|&)\s+counselling)?\b|"
    r"\b(?:campus\s+)?placement\s+notice\b)",
    re.IGNORECASE,
)
_OPPORTUNITY_TYPE_UNCERTAINTY_RE = re.compile(
    r"\b(?:does\s+not\s+establish|not\s+stated|whether\s+this\s+is|reviewer\s+must\s+determine)\b",
    re.IGNORECASE,
)
VALID_OPPORTUNITY_TYPES = frozenset({"ON_CAMPUS", "POOL_CAMPUS", "OFF_CAMPUS", "UNKNOWN"})
_DEGREE_TOKENS = (
    ("B.Tech", re.compile(r"\bb\.?\s*tech\b", re.IGNORECASE)),
    ("B.E.", re.compile(r"(?:(?i:\bb\.\s*e\.?(?=\s|,|&|/|$|\)))|(?-i:\bBE\b))")),
    ("M.Tech", re.compile(r"\bm\.?\s*tech\b", re.IGNORECASE)),
    ("M.E.", re.compile(r"(?i:\bm\.\s*e\.?(?=\s|,|&|/|$|\)))")),
    ("MCA", re.compile(r"\bmca\b", re.IGNORECASE)),
    ("BCA", re.compile(r"\bbca\b", re.IGNORECASE)),
    ("B.Sc", re.compile(r"\bb\.?\s*sc\b", re.IGNORECASE)),
    ("M.Sc", re.compile(r"\bm\.?\s*sc\b", re.IGNORECASE)),
    ("MBA", re.compile(r"\bmba\b", re.IGNORECASE)),
    ("Dual Degree", re.compile(r"\bdual\s+degree\b", re.IGNORECASE)),
)
_BRANCH_CONTEXT_RE = re.compile(
    r"\b(?:branch(?:es)?|courses?\s+eligible|eligible|b\.?\s*tech|b\.?\s*e\.|hiring|disciplines?|streams?|speciali[sz]ations?)\b",
    re.IGNORECASE,
)
_BRANCH_TOKENS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("Computer Science", re.compile(r"\b(?:cse|cs&e|computer\s+science(?:\s+and\s+engineering)?|computer\s+engineering)\b", re.IGNORECASE)),
    ("Information Technology", re.compile(r"\b(?:information\s+technology|information\s+science|ise)\b", re.IGNORECASE)),
    ("Information Technology", re.compile(r"\bIT\b(?!\s+(?:IS|WAS|WILL|HAS|HAD|SHOULD|MUST|CAN|COULD|MAY|MIGHT|WOULD|ARE|WERE|BE|SEEMS|APPEARS|CONTAINS|INCLUDES|REQUIRES|DOES|DO)\b)")),
    ("Electronics and Communication", re.compile(r"\b(?:ece|electronics\s*(?:and|&)\s*communication(?:\s+engineering)?)\b", re.IGNORECASE)),
    ("Electrical and Electronics Engineering", re.compile(r"\b(?:eee|electrical\s*(?:and|&)\s*electronics(?:\s+engineering)?)\b", re.IGNORECASE)),
    ("Electrical Engineering", re.compile(r"\b(?:electrical\s+engineering|electrical(?=\s*(?:,|&|/|\band\b|engineering|\d{4}|\bstudents?\b|\bbranch|\bbatch|$))|\bee\b)(?!\s*(?:and|&)\s*electronics)", re.IGNORECASE)),
    ("Electronics and Instrumentation", re.compile(r"\b(?:eie|electronics\s*(?:and|&)\s*instrumentation)\b", re.IGNORECASE)),
    ("Mechanical Engineering", re.compile(r"\b(?:mechanical\s+engineering|mechanical|\bmech\b)\b", re.IGNORECASE)),
    ("Civil Engineering", re.compile(r"\b(?:civil\s+engineering|civil)\b", re.IGNORECASE)),
    ("Chemical Engineering", re.compile(r"\b(?:chemical\s+engineering)\b", re.IGNORECASE)),
    ("Mathematics and Computing", re.compile(r"\b(?:mathematics\s*(?:and|&)\s*computing|\bmnc\b)\b", re.IGNORECASE)),
    ("Artificial Intelligence and Data Science", re.compile(r"\b(?:ai\s*/\s*ml|aiml|artificial\s+intelligence|data\s+science)\b", re.IGNORECASE)),
    ("Metallurgical Engineering", re.compile(r"\b(?:metallurg(?:y|ical)\s*(?:engineering)?|\bmme\b)\b", re.IGNORECASE)),
    ("Aerospace Engineering", re.compile(r"\b(?:aerospace\s+engineering|aeronautical\s+engineering)\b", re.IGNORECASE)),
    ("Biotechnology", re.compile(r"\b(?:biotech(?:nology)?)\b", re.IGNORECASE)),
    ("Industrial Engineering", re.compile(r"\b(?:industrial\s+engineering)\b", re.IGNORECASE)),
)
_BRANCH_SHORT_ME_RE = re.compile(r"\bME\b")
_EXCLUDED_BRANCH_LINE_RE = re.compile(
    r"\b(?:except|excluding|not\s+eligible|ineligible|other\s+than)\b([^\n\.]{1,120})",
    re.IGNORECASE,
)
_ALL_ENG_RE = re.compile(
    r"\b(all\s+(?:b\.?\s*tech\s+)?(?:engineering\s+)?(?:branches|disciplines)|open\s+to\s+all\s+(?:branches|disciplines)|any\s+engineering\s+(?:branch|discipline)|b\.?\s*tech\s*\(\s*all\s+(?:branches|disciplines)\s*\))",
    re.IGNORECASE,
)
_CIRCUITAL_RE = re.compile(r"\b(circuital\s+branches?|circuit\s+branches?|circuital\s+only)\b", re.IGNORECASE)

# Compensation regexes (strictly separating stipend vs CTC vs base vs bonus)
_STIPEND_CONTEXT_RE = re.compile(
    r"\b(?:stipend|allowance|monthly|per\s+month|/\s*mo(?:nth)?|p\.?m\.?|intern)\b",
    re.IGNORECASE,
)
_STIPEND_STRONG_CUE_RE = re.compile(
    r"\b(?:stipend|allowance|per\s+month|/\s*mo(?:nth)?|p\.?m\.?|monthly)\b",
    re.IGNORECASE,
)
_STIPEND_CURRENCY_RE = re.compile(
    r"(?:₹|rs\.?\s*|inr\s*)(\d[\d,]*(?:\.\d+)?)\s*(k)?(?:\s*(?:/\s*mo(?:nth)?|per\s+month|p\.?m\.?))?",
    re.IGNORECASE,
)
_STIPEND_LABELED_RE = re.compile(
    r"\b(?:monthly\s+|internship\s+)?(?:stipend|allowance)(?:\s*\([^)\n]{0,30}\))?\s*[:\-–]\s*(\d[\d,]*(?:\.\d+)?)\s*(k)?(\s*(?:/\s*mo(?:nth)?|per\s+month|p\.?m\.?))?",
    re.IGNORECASE,
)
_ANNUAL_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:lpa|lakhs?|p\.?a\.?|per\s+annum|ctc|base)\b",
    re.IGNORECASE,
)
_NON_STIPEND_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:months?|weeks?|days?|years?|yrs?|batch|graduat|lpa|lakhs?)\b",
    re.IGNORECASE,
)
_BONUS_PREFIX_RE = re.compile(
    r"\b(?:bonus|esops?|variable|relocation|signing|joining)\b",
    re.IGNORECASE,
)
_CTC_RANGE_RE = re.compile(
    r"(?:(?:annual\s+|total\s+)?(?:ctc|package|compensation)[^\n\d₹]{0,25})?"
    r"(?:₹|rs\.?\s*|inr\s*)?(\d+(?:\.\d+)?)\s*(lpa|lakhs?(?:\s*per\s+annum|\s*p\.?a\.?)?)?"
    r"\s*(?:to|[-–—])\s*"
    r"(?:₹|rs\.?\s*|inr\s*)?(\d+(?:\.\d+)?)\s*(lpa|lakhs?(?:\s*per\s+annum|\s*p\.?a\.?)?)",
    re.IGNORECASE,
)
_CTC_LPA_RE = re.compile(
    r"(?:ctc|package|compensation|annual\s+ctc|total\s+ctc)[^\n\d₹]{0,25}(?:₹|rs\.?\s*|inr\s*)?(\d+(?:\.\d+)?)\s*(?:lpa|lakhs?(?:\s*per\s+annum|\s*p\.?a\.?)?)",
    re.IGNORECASE,
)
_ANY_LPA_RE = re.compile(
    r"(?:₹|rs\.?\s*|inr\s*)?(\d+(?:\.\d+)?)\s*(?:lpa|lakhs?\s*(?:per\s+annum|p\.?a\.?))",
    re.IGNORECASE,
)
_BASE_SALARY_RE = re.compile(
    r"(?:base(?:\s+salary)?|fixed(?:\s+pay|\s+ctc)?)[^\n\d₹]{0,25}(?:₹|rs\.?\s*|inr\s*)?(\d+(?:\.\d+)?)\s*(?:lpa|lakhs?)",
    re.IGNORECASE,
)
_BONUS_RE = re.compile(
    r"((?:joining|signing|relocation|performance)\s+bonus[^\n\.]{0,80}|esops?[^\n\.]{0,60})",
    re.IGNORECASE,
)
_DURATION_RE = re.compile(
    r"\b((?:\d+\s*[-–to]+\s*)?\d+\s*(?:months?|weeks?)\s*(?:internship|duration)?|duration\s*[:\-–]\s*[^\n,;]{2,40})\b",
    re.IGNORECASE,
)

# Recruitment & Deadlines
_DEADLINE_LINE_RE = re.compile(
    r"\b(?:last\s+date\s+for\s+submission(?:\s+of\s+(?:biodata|bio-data|application|resume))?|registration\s+link\s+last\s+date|last\s+date(?:\s+to\s+(?:apply|register))?|application\s+deadline|registration\s+deadline|closing\s+date(?:\s+i\.?e\.?)?|deadline|apply\s+by|register\s+by|closes?\s+on)\s*[:\-–]?\s*([^\n]{3,90})",
    re.IGNORECASE,
)
_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%d-%m-%y",
    "%d/%m/%y",
    "%d.%m.%y",
    "%d %B %Y",
    "%d %b %Y",
    "%d %B %y",
    "%d %b %y",
    "%d-%B-%Y",
    "%d-%b-%Y",
    "%d-%B-%y",
    "%d-%b-%y",
    "%d/%B/%Y",
    "%d/%b/%Y",
    "%d/%B/%y",
    "%d/%b/%y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%B %d %Y",
    "%b %d %Y",
    "%B %d, %y",
    "%b %d, %y",
    "%B %d %y",
    "%b %d %y",
)
_MONTH_NAMES_RE_STR = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|"
    r"Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
)
_DATE_CANDIDATE_RE = re.compile(
    rf"\b(\d{{4}}[-/\.]\d{{1,2}}[-/\.]\d{{1,2}}|"
    rf"\d{{1,2}}[-/\.]\d{{1,2}}[-/\.]\d{{2,4}}|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:of\s+)?{_MONTH_NAMES_RE_STR},?\s+\d{{2,4}}|"
    rf"\d{{1,2}}(?:st|nd|rd|th)?[-/]{_MONTH_NAMES_RE_STR}[-/]\d{{2,4}}|"
    rf"{_MONTH_NAMES_RE_STR}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{2,4}})\b",
    re.IGNORECASE,
)
_MONTH_DAY_RE = re.compile(
    rf"\b(\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:of\s+)?{_MONTH_NAMES_RE_STR}|"
    rf"{_MONTH_NAMES_RE_STR}\s+\d{{1,2}}(?:st|nd|rd|th)?)\b",
    re.IGNORECASE,
)
_DEADLINE_DISCLAIMER_PREFIX_RE = re.compile(
    r"\b(?:after\s+(?:the\s+)?|beyond\s+(?:the\s+)?|past\s+(?:the\s+)?|miss\s+(?:the\s+)?|"
    r"extension\s+of\s+(?:the\s+)?|adherence\s+to\s+(?:the\s+)?|post\s+)$",
    re.IGNORECASE,
)
_DEADLINE_DISCLAIMER_VALUE_RE = re.compile(
    r"^(?:will\s+not|shall\s+not|cannot|can\s+not|won't|are\s+not|is\s+not|"
    r"is\s+mandatory|is\s+strict|no\s+extension|no\s+late|will\s+be\s+rejected|"
    r"will\s+be\s+entertained|visiting|themselves|following|as\s+late|reaching)\b",
    re.IGNORECASE,
)
_DEADLINE_TEMPORAL_CUE_RE = re.compile(
    rf"(?:\d|{_MONTH_NAMES_RE_STR}|\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|"
    r"mon|tue|wed|thu|fri|sat|sun|today|tomorrow|tonight|eod|asap|midnight|noon|"
    r"tbd|tbc|to\s+be\s+(?:confirmed|announced|decided|notified|updated)|"
    r"will\s+be\s+(?:announced|notified|updated))\b)",
    re.IGNORECASE,
)
_REG_LINK_LINE_RE = re.compile(
    r"(?:registration\s+link|register\s+link|registration|register|apply\s+now|apply\s+link|apply|application\s+(?:link|form|portal)|form\s+link)\s*[:\-–\ufffd]?\s*(https?://[^\s\)\],]+)",
    re.IGNORECASE,
)
_ROUNDS_HEADING_RE = re.compile(
    r"\b(?:interview\s+rounds?|selection\s+rounds?|selection\s+process|hiring\s+process|recruitment\s+process)\s*[:\-–]?",
    re.IGNORECASE,
)
_NUMBERED_STAGE_LINE_RE = re.compile(r"^\s*\d{1,2}\s*[-–.)]\s*(.+)$")
_INLINE_STAGE_SPLIT_RE = re.compile(r"(?:^|\s)\d{1,2}\s*[-–.)]\s+")
_UNIVERSITY_HOST_RE = re.compile(r"\.ac\.in\b|\.edu(?:\.in)?\b", re.IGNORECASE)
_ROUND_PATTERNS = (
    ("Resume Shortlisting", re.compile(r"\bresume\s+shortlist(?:ing)?\b", re.IGNORECASE)),
    ("Online Assessment / Coding Test", re.compile(r"\b(online\s+(?:assessment|test|coding\s+test|coding\s+assessment)|coding\s+(?:round|test|assessment)|\boa\b|aptitude\s+test|hackerrank|codility)\b", re.IGNORECASE)),
    ("Group Discussion", re.compile(r"\b(group\s+discussion|\bgd\b)\b", re.IGNORECASE)),
    ("Technical Interview 1", re.compile(r"\b(technical\s+interview\s*(?:1|i|round\s*1)|tech\s+round\s*1)\b", re.IGNORECASE)),
    ("Technical Interview 2", re.compile(r"\b(technical\s+interview\s*(?:2|ii|round\s*2)|tech\s+round\s*2)\b", re.IGNORECASE)),
    ("Technical Interview", re.compile(r"\b(technical\s+(?:interview|round)s?)\b", re.IGNORECASE)),
    ("System Design / Managerial Round", re.compile(r"\b(system\s+design|hiring\s+manager|managerial\s+round)\b", re.IGNORECASE)),
    ("HR Interview", re.compile(r"\b((?:hr|human\s+resources?)\s+(?:interview|round|discussion))\b", re.IGNORECASE)),
)
_DOC_PATTERNS = (
    ("Updated Resume / CV", re.compile(r"\b(resume|cv)\b", re.IGNORECASE)),
    ("Academic Transcripts / Grade Cards", re.compile(r"\b(transcripts?|mark\s*sheets?|grade\s*cards?)\b", re.IGNORECASE)),
    ("College ID Card", re.compile(r"\b(college\s+id|student\s+id|id\s+card)\b", re.IGNORECASE)),
    ("Government Photo ID", re.compile(r"\b(aadhaar|aadhar|pan\s+card|passport|govt\.?\s+id|government\s+id)\b", re.IGNORECASE)),
    ("Passport-size Photograph", re.compile(r"\b(photograph|passport\s*size\s*photo)\b", re.IGNORECASE)),
    ("10th & 12th Certificates", re.compile(r"\b(10th|12th|class\s*x|class\s*xii)\b", re.IGNORECASE)),
    ("NOC / Bonafide Certificate", re.compile(r"\b(noc|bonafide)\b", re.IGNORECASE)),
)


def _normalize_date_token(token: str) -> str:
    raw = re.sub(r"(\d+)(?:st|nd|rd|th)\b", r"\1", (token or "").strip(), flags=re.IGNORECASE)
    raw = re.sub(r"\bof\s+", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\b([A-Za-z]{3,9})\.", r"\1", raw)
    raw = re.sub(r"\bSept\b", "Sep", raw, flags=re.IGNORECASE)
    raw = re.sub(r"(\d+),\s+(?=[A-Za-z])", r"\1 ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw


def _try_parse_date_iso(text: str) -> Optional[str]:
    match = _DATE_CANDIDATE_RE.search(text or "")
    if not match:
        return None
    raw = _normalize_date_token(match.group(1))
    candidates = [raw]
    raw_no_comma = raw.replace(",", "")
    if raw_no_comma != raw:
        candidates.append(raw_no_comma)
    for cand in candidates:
        for fmt in _DATE_FORMATS:
            try:
                dt = datetime.strptime(cand, fmt)
                return dt.strftime("%Y-%m-%d")
            except ValueError:
                continue
    return None


def _try_parse_month_day(text: str) -> Optional[Tuple[int, int]]:
    match = _MONTH_DAY_RE.search(text or "")
    if not match:
        return None
    raw = _normalize_date_token(match.group(1)).replace(",", "")
    for fmt in ("%d %B", "%d %b", "%B %d", "%b %d"):
        try:
            dt = datetime.strptime(raw, fmt)
            return (dt.month, dt.day)
        except ValueError:
            continue
    return None


def _is_plausible_deadline_value(
    raw_dl: str,
    iso_dl: Optional[str],
    prefix_context: str,
) -> bool:
    """Reject prose disclaimers that mention 'deadline'/'closing date' without an actual date/time."""
    if iso_dl is not None:
        return True
    cleaned = (raw_dl or "").strip()
    if not cleaned:
        return False
    if _DEADLINE_DISCLAIMER_PREFIX_RE.search(prefix_context or ""):
        return False
    if _DEADLINE_DISCLAIMER_VALUE_RE.match(cleaned):
        return False
    return bool(_DEADLINE_TEMPORAL_CUE_RE.search(cleaned))


def _parse_stipend_inr(num_str: str, k_flag: Optional[str]) -> Optional[int]:
    try:
        val = float(num_str.replace(",", ""))
    except ValueError:
        return None
    if k_flag:
        val *= 1000.0
    if 1_000 <= val <= 500_000:
        return int(round(val))
    return None


def _extract_stipend_candidates(text: str) -> List[int]:
    """Extract monthly stipend amounts without capturing durations or graduation years."""
    if not _STIPEND_CONTEXT_RE.search(text):
        return []
    if not _STIPEND_STRONG_CUE_RE.search(text):
        return []

    found: List[int] = []
    # Pass 1: currency-anchored values (preferred — immune to '(6 months)' and '2027 batch')
    for m in _STIPEND_CURRENCY_RE.finditer(text):
        if _ANNUAL_UNIT_AFTER_RE.match(text[m.end() : m.end() + 25]):
            continue
        parsed_val = _parse_stipend_inr(m.group(1), m.group(2))
        if parsed_val is not None:
            found.append(parsed_val)
    if found:
        return found

    # Pass 2: bare labeled stipend/allowance fallback
    for m in _STIPEND_LABELED_RE.finditer(text):
        after = text[m.end() : m.end() + 25]
        if _NON_STIPEND_UNIT_AFTER_RE.match(after):
            continue
        parsed_val = _parse_stipend_inr(m.group(1), m.group(2))
        if parsed_val is None:
            continue
        has_monthly_unit = bool(m.group(3))
        if not m.group(2) and not has_monthly_unit and 2020 <= parsed_val <= 2035:
            continue
        found.append(parsed_val)
    return found


def _clean_role_item(raw: str) -> str:
    cleaned = re.sub(r"^[•\*\u2022\u25cf\u25e6\-–\s]+", "", (raw or "").strip())
    cleaned = cleaned.strip(" .;,")
    cleaned = re.sub(r"\s*[–—]\s*", " - ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:120]


def _parse_role_titles_list(raw_text: str) -> List[str]:
    """Extract one or more distinct job role titles from single-line or bulleted notice values."""
    text = (raw_text or "").strip()
    if not text:
        return []
    # Split on explicit bullet characters or newlines first
    if "\n" in text or re.search(r"[•\u2022\u25cf\u25e6]", text):
        parts = re.split(r"[\n•\u2022\u25cf\u25e6;]+", text)
    elif ";" in text:
        parts = text.split(";")
    else:
        parts = [text]

    roles: List[str] = []
    seen = set()
    for part in parts:
        item = _clean_role_item(part)
        if not item:
            continue
        key = item.lower()
        if key not in seen:
            roles.append(item)
            seen.add(key)
    return roles


def _clean_stage_title(raw_line: str) -> str:
    """Extract a clean selection-round title while stripping trailing prose descriptions."""
    stage = _strip_zero_width(raw_line or "").strip()
    stage = re.sub(r"^\d{1,2}\s*[-–.)]\s*", "", stage)
    # Strip trailing parenthetical prose like "( All candidates will go through... )"
    stage = re.sub(r"\s*[-–:]?\s*\(.*$", "", stage).strip()
    # Strip trailing colon explanation like "Additional Details Submission: The shortlisted..."
    if ":" in stage:
        head, tail = stage.split(":", 1)
        if head.strip() and len(tail.strip()) > 0:
            stage = head.strip()
    stage = stage.strip(" .:-–,")
    stage = re.sub(r"\s+", " ", stage)
    return stage[:100]


def _extract_page_numbered_stages(
    page_paragraphs: Sequence[Tuple[int, int, str]],
) -> Tuple[List[str], Optional[Tuple[int, int, str]]]:
    """Fallback: extract sequential 1, 2, 3... stages on a page that has a rounds heading anywhere on it."""
    if not page_paragraphs:
        return [], None
    joined_page = re.sub(
        r"\s+",
        " ",
        " ".join(_strip_zero_width(text) for _, _, text in page_paragraphs),
    )
    if not _ROUNDS_HEADING_RE.search(joined_page):
        return [], None

    best_stages: List[str] = []
    best_src: Optional[Tuple[int, int, str]] = None
    cur_stages: List[str] = []
    cur_seen: set = set()
    cur_src: Optional[Tuple[int, int, str]] = None
    last_num = 0

    def _commit_run() -> None:
        nonlocal best_stages, best_src, cur_stages, cur_seen, cur_src, last_num
        if len(cur_stages) >= 2 and len(cur_stages) > len(best_stages):
            best_stages = list(cur_stages)
            best_src = cur_src
        cur_stages = []
        cur_seen = set()
        cur_src = None
        last_num = 0

    for page_num, para_idx, text in page_paragraphs:
        for raw_ln in _strip_zero_width(text).splitlines():
            ln = raw_ln.strip()
            if not ln:
                continue
            if cur_stages and _ROUND_STOP_LABEL_RE.match(ln):
                _commit_run()
                continue
            m = re.match(r"^(\d{1,2})\s*[-–.)]\s*(.+)$", ln)
            if m:
                num = int(m.group(1))
                title = _clean_stage_title(m.group(2))
                if not title or len(title) < 2:
                    continue
                if num == 1 and not cur_stages:
                    cur_stages = [title]
                    cur_seen = {title.lower()}
                    cur_src = (page_num, para_idx, text)
                    last_num = 1
                elif cur_stages and num == last_num + 1:
                    key = title.lower()
                    if key not in cur_seen:
                        cur_stages.append(title)
                        cur_seen.add(key)
                    last_num = num
                elif num == 1 and cur_stages:
                    _commit_run()
                    cur_stages = [title]
                    cur_seen = {title.lower()}
                    cur_src = (page_num, para_idx, text)
                    last_num = 1
    _commit_run()
    return best_stages, best_src


def _extract_numbered_stages(text: str) -> List[str]:
    """Extract ordered numbered stages from a selection/interview rounds section."""
    if not text:
        return []
    # Remove heading prefix if present on the same paragraph
    body = _ROUNDS_HEADING_RE.sub("", text, count=1).strip()
    if not body:
        return []
    stages: List[str] = []
    for ln in body.splitlines():
        m = _NUMBERED_STAGE_LINE_RE.match(ln.strip())
        if m:
            title = _clean_stage_title(m.group(1))
            if title and len(title) >= 2:
                stages.append(title)
    if len(stages) >= 2:
        return stages
    # Fallback for inline single-line sequences: "1- Registration 2- Screening ..."
    if len(re.findall(r"(?:^|\s)\d{1,2}\s*[-–.)]\s+[A-Za-z]", body)) >= 2:
        parts = _INLINE_STAGE_SPLIT_RE.split(body)
        inline_stages: List[str] = []
        for p in parts:
            t = _clean_stage_title(p)
            if t and len(t) >= 2:
                inline_stages.append(t)
        if len(inline_stages) >= 2:
            return inline_stages
    return stages


def parse_notice_pages(
    pages: Sequence[Dict[str, Any]],
    *,
    filename: Optional[str] = None,
) -> Dict[str, Any]:
    """Deterministically parse multi-page notice text into evidence-backed fields and conflicts."""
    paragraphs = _iter_paragraphs(pages)
    conflicts: List[Dict[str, Any]] = []

    # Track multiple distinct observations for conflict-sensitive fields
    cgpa_hits: List[Tuple[float, int, int, str]] = []
    deadline_hits: List[Tuple[str, Optional[str], int, int, str]] = []
    ctc_obs_hits: List[Tuple[Tuple[float, float], int, int, str]] = []
    stipend_hits: List[Tuple[int, int, int, str]] = []
    base_hits: List[Tuple[float, int, int, str]] = []

    company_name = _missing_field()
    company_website = _missing_field()
    company_description = _missing_field()

    role_title = _missing_field()
    role_titles_list: List[str] = []
    job_category = _missing_field()
    job_description = _missing_field()
    employment_type = _missing_field()
    work_location = _missing_field()
    work_mode = _missing_field()

    found_degrees: Dict[str, Tuple[int, int, str]] = {}
    found_branches: Dict[str, Tuple[int, int, str]] = {}
    excluded_branches: Dict[str, Tuple[int, int, str]] = {}
    all_eng_hit: Optional[Tuple[int, int, str]] = None
    circuital_hit: Optional[Tuple[int, int, str]] = None
    grad_years_found: Dict[int, Tuple[int, int, str]] = {}
    backlog_hits: List[Tuple[int, int, int, str]] = []
    hist_backlog_hits: List[Tuple[int, int, int, str]] = []
    class_10_hits: List[Tuple[float, int, int, str]] = []
    class_12_hits: List[Tuple[float, int, int, str]] = []
    edu_gap_hits: List[Tuple[int, int, int, str]] = []
    degree_pct_hits: List[Tuple[float, int, int, str]] = []
    cgpa_scale_val: Optional[str] = None
    opportunity_type_hits: Dict[str, Tuple[int, int, str]] = {}
    experience_field = _missing_field()
    other_conditions: List[str] = []

    bonus_field = _missing_field()
    duration_field = _missing_field()
    reg_link = _missing_field()
    found_rounds: Dict[str, Tuple[int, int, str]] = {}
    numbered_stages_ordered: List[str] = []
    numbered_stages_src: Optional[Tuple[int, int, str]] = None
    in_rounds_section = False
    found_docs: Dict[str, Tuple[int, int, str]] = {}
    assessment_field = _missing_field()
    interview_field = _missing_field()

    for p_idx, (page_num, para_idx, text) in enumerate(paragraphs):
        lower = text.lower()

        # Track whether we are inside a multi-paragraph numbered Interview/Selection Rounds section
        if _ROUNDS_HEADING_RE.search(text):
            in_rounds_section = True
            extracted_stages = _extract_numbered_stages(text)
            if extracted_stages and not numbered_stages_ordered:
                numbered_stages_ordered = extracted_stages
                numbered_stages_src = (page_num, para_idx, text)
        elif in_rounds_section:
            if _is_standalone_label(text.splitlines()[0].strip()) or (
                _KEY_VALUE_LINE_RE.match(text)
                and not _NUMBERED_STAGE_LINE_RE.match(text.strip())
                and not re.match(r"^(?:assessment|interview|registration|additional|offer|screening)\b", lower)
            ):
                in_rounds_section = False
            else:
                first_ln = text.strip().splitlines()[0] if text.strip() else ""
                m_stage = _NUMBERED_STAGE_LINE_RE.match(first_ln)
                if m_stage:
                    st_title = _clean_stage_title(m_stage.group(1))
                    if st_title and st_title.lower() not in {s.lower() for s in numbered_stages_ordered}:
                        numbered_stages_ordered.append(st_title)
                        if numbered_stages_src is None:
                            numbered_stages_src = (page_num, para_idx, text)
                    for extra_ln in text.strip().splitlines()[1:]:
                        m_ex = _NUMBERED_STAGE_LINE_RE.match(extra_ln.strip())
                        if m_ex:
                            ex_title = _clean_stage_title(m_ex.group(1))
                            if ex_title and ex_title.lower() not in {s.lower() for s in numbered_stages_ordered}:
                                numbered_stages_ordered.append(ex_title)

        # Company name
        if company_name["status"] == "Missing":
            m = _COMPANY_LINE_RE.search(text)
            if m:
                company_name = _field(
                    m.group(1).strip(" .:-"),
                    source_text=text,
                    page=page_num,
                    paragraph=para_idx,
                    confidence=0.92,
                    status="Unverified",
                )
            else:
                m2 = _COMPANY_DRIVE_RE.search(text)
                if m2:
                    company_name = _field(
                        m2.group(1).strip(" .:-"),
                        source_text=text,
                        page=page_num,
                        paragraph=para_idx,
                        confidence=0.82,
                        status="Unverified",
                    )

        # Website vs registration link
        reg_match = _REG_LINK_LINE_RE.search(text)
        if reg_match and reg_link["status"] == "Missing":
            reg_url = reg_match.group(1).rstrip(".,;)")
            if not _UNIVERSITY_HOST_RE.search(reg_url):
                reg_link = _field(reg_url, source_text=text, page=page_num, paragraph=para_idx, confidence=0.92, status="Unverified")

        for wm in _WEBSITE_RE.finditer(text):
            url = wm.group(1).rstrip(".,;)")
            if reg_link["status"] != "Missing" and url == reg_link["value"]:
                continue
            is_university = bool(_UNIVERSITY_HOST_RE.search(url))
            is_shortener = bool(_SHORTENER_HOST_RE.search(url))
            has_reg_context = bool(
                re.search(r"\b(?:register|registration|apply\s+now|apply\s+link|application\s+(?:link|form|portal)|form\s+link)\b", lower)
            )
            is_reg = (not is_university) and bool(
                re.search(r"(forms\.gle|docs\.google\.com/forms|register|apply|careers|job|portal|superset|unstop)", url, re.IGNORECASE)
                or (is_shortener and has_reg_context)
                or (is_shortener and not re.search(r"\bofficial\s+website\b", lower))
            )
            if is_reg and reg_link["status"] == "Missing":
                reg_link = _field(url, source_text=text, page=page_num, paragraph=para_idx, confidence=0.9, status="Unverified")
            elif not is_reg and not is_shortener and not is_university and company_website["status"] == "Missing":
                company_website = _field(url, source_text=text, page=page_num, paragraph=para_idx, confidence=0.82, status="Unverified")

        if company_description["status"] == "Missing" and re.search(r"\b(about\s+(?:the\s+)?company|company\s+overview|is\s+a\s+leading)\b", text, re.IGNORECASE):
            company_description = _field(text[:260], source_text=text, page=page_num, paragraph=para_idx, confidence=0.72, status="Unverified")

        # Role / Employment type / Location / Work mode
        if role_title["status"] == "Missing":
            rm = _ROLE_LINE_RE.search(text)
            if rm:
                parsed_roles = _parse_role_titles_list(text[rm.start(1) :])
                if parsed_roles:
                    role_titles_list = parsed_roles
                    joined_roles = ", ".join(parsed_roles)[:255]
                    role_title = _field(joined_roles, source_text=text, page=page_num, paragraph=para_idx, confidence=0.9, status="Unverified")

        if employment_type["status"] == "Missing":
            if re.search(r"\b(6[- ]month\s+intern|summer\s+intern|internship\s*\+\s*ppo|intern\s*\+\s*fte|internship)\b", text, re.IGNORECASE):
                emp_val = "Internship + PPO" if re.search(r"\b(ppo|fte|full[- ]time\s+conversion)\b", text, re.IGNORECASE) else "Internship"
                employment_type = _field(emp_val, source_text=text, page=page_num, paragraph=para_idx, confidence=0.86, status="Unverified")
            elif re.search(r"\b(full[- ]?time|fte|permanent)\b", text, re.IGNORECASE):
                employment_type = _field("Full-Time", source_text=text, page=page_num, paragraph=para_idx, confidence=0.86, status="Unverified")

        if work_location["status"] == "Missing":
            lm = _LOCATION_LINE_RE.search(text)
            if lm:
                work_location = _field(lm.group(1).strip(" .:-"), source_text=text, page=page_num, paragraph=para_idx, confidence=0.88, status="Unverified")

        if work_mode["status"] == "Missing":
            if re.search(r"\bhybrid\b", text, re.IGNORECASE):
                work_mode = _field("Hybrid", source_text=text, page=page_num, paragraph=para_idx, confidence=0.85, status="Unverified")
            elif re.search(r"\b(remote|work\s+from\s+home|wfh)\b", text, re.IGNORECASE):
                work_mode = _field("Remote", source_text=text, page=page_num, paragraph=para_idx, confidence=0.85, status="Unverified")
            elif re.search(r"\b(on[- ]?site|in[- ]?office|work\s+from\s+office)\b", text, re.IGNORECASE):
                work_mode = _field("Onsite", source_text=text, page=page_num, paragraph=para_idx, confidence=0.85, status="Unverified")

        if job_description["status"] == "Missing" and re.search(r"\b(job\s+description|responsibilities|what\s+you(?:'ll|\s+will)\s+do)\b", text, re.IGNORECASE):
            job_description = _field(text[:260], source_text=text, page=page_num, paragraph=para_idx, confidence=0.75, status="Unverified")

        # Degrees
        for deg_label, deg_pat in _DEGREE_TOKENS:
            if deg_pat.search(text) and deg_label not in found_degrees:
                found_degrees[deg_label] = (page_num, para_idx, text)

        # Excluded branches first
        excl_m = _EXCLUDED_BRANCH_LINE_RE.search(text)
        excluded_span = excl_m.group(1) if excl_m else ""
        if excluded_span:
            for b_label, b_pat in _BRANCH_TOKENS:
                if b_pat.search(excluded_span):
                    excluded_branches[b_label] = (page_num, para_idx, text)

        # All-engineering & circuital rules
        if _ALL_ENG_RE.search(text) and all_eng_hit is None:
            all_eng_hit = (page_num, para_idx, text)
        if _CIRCUITAL_RE.search(text) and circuital_hit is None:
            circuital_hit = (page_num, para_idx, text)

        # Eligible branches (skip any branch matched inside exclusion clause on the same line)
        positive_text = text.replace(excluded_span, "") if excluded_span else text
        for b_label, b_pat in _BRANCH_TOKENS:
            if b_pat.search(positive_text) and b_label not in found_branches:
                found_branches[b_label] = (page_num, para_idx, text)
        if (
            _BRANCH_SHORT_ME_RE.search(positive_text)
            and _BRANCH_CONTEXT_RE.search(positive_text)
            and "Mechanical Engineering" not in found_branches
        ):
            found_branches["Mechanical Engineering"] = (page_num, para_idx, text)

        # Opportunity source classification (strictly evidence-based; never default to ON_CAMPUS)
        if not _OPPORTUNITY_TYPE_UNCERTAINTY_RE.search(text):
            if _POOL_CAMPUS_RE.search(text):
                opportunity_type_hits.setdefault("POOL_CAMPUS", (page_num, para_idx, text))
            if _OFF_CAMPUS_RE.search(text):
                opportunity_type_hits.setdefault("OFF_CAMPUS", (page_num, para_idx, text))
            if _ON_CAMPUS_RE.search(text):
                opportunity_type_hits.setdefault("ON_CAMPUS", (page_num, para_idx, text))

        # CGPA (with scale detection; never convert CGPA to percentage)
        for cpat in _CGPA_PATTERNS:
            for cm in cpat.finditer(text):
                try:
                    val = float(cm.group(1))
                except ValueError:
                    continue
                if re.search(r"(?:/|out\s+of)\s*4(?:\.0)?\b|4[- ]point\s+scale", text, re.IGNORECASE):
                    if 1.0 <= val <= 4.0:
                        cgpa_hits.append((val, page_num, para_idx, text))
                        cgpa_scale_val = "4.0"
                elif 4.0 <= val <= 10.0:
                    cgpa_hits.append((val, page_num, para_idx, text))
                    if cgpa_scale_val is None:
                        cgpa_scale_val = "10.0"

        # Degree percentage cutoff (kept separate from CGPA)
        dp_m = _DEGREE_PCT_RE.search(text)
        if dp_m:
            raw_dp = dp_m.group(1) or dp_m.group(2)
            if raw_dp:
                try:
                    dp_val = float(raw_dp)
                    if 35.0 <= dp_val <= 100.0:
                        degree_pct_hits.append((dp_val, page_num, para_idx, text))
                except ValueError:
                    pass

        # Graduation year
        gm = _GRAD_YEAR_LINE_RE.search(text)
        if gm:
            for ym in _YEAR_TOKEN_RE.findall(gm.group(0)):
                yr = int(ym)
                if yr not in grad_years_found:
                    grad_years_found[yr] = (page_num, para_idx, text)
        elif re.search(r"\b(batch|graduat\w*|class\s+of)\b", lower):
            for ym in _YEAR_TOKEN_RE.findall(text):
                yr = int(ym)
                if yr not in grad_years_found:
                    grad_years_found[yr] = (page_num, para_idx, text)

        # Historical backlogs (check before active backlogs so "no historical backlogs" is captured distinctly)
        if _HIST_BACKLOG_ZERO_RE.search(text):
            hist_backlog_hits.append((0, page_num, para_idx, text))
        else:
            hbm = _HIST_BACKLOG_MAX_RE.search(text)
            if hbm:
                raw_hb = hbm.group(1) or hbm.group(2)
                if raw_hb is not None:
                    hist_backlog_hits.append((int(raw_hb), page_num, para_idx, text))

        # Active backlogs
        if (
            _BACKLOG_ZERO_RE.search(text)
            and "historical" not in lower
            and "dead" not in lower
            and not (
                _HIST_BACKLOG_ZERO_RE.search(text)
                and "active" not in lower
                and "standing" not in lower
                and "current" not in lower
            )
        ):
            backlog_hits.append((0, page_num, para_idx, text))
        elif _BACKLOG_ZERO_RE.search(text) and ("active" in lower or "standing" in lower or "current" in lower):
            backlog_hits.append((0, page_num, para_idx, text))
        else:
            bm = _BACKLOG_MAX_RE.search(text)
            if bm and "historical" not in lower and "dead" not in lower:
                raw_b = bm.group(1) or bm.group(2)
                if raw_b is not None:
                    backlog_hits.append((int(raw_b), page_num, para_idx, text))

        # Class 10 & Class 12 percentage cutoffs (+ across ... engineering aggregate)
        both_m = _CLASS_10_12_BOTH_RE.search(text)
        lf_m = _CLASS_10_12_LABEL_FIRST_RE.search(text) if not both_m else None
        if both_m:
            try:
                pct_val = float(both_m.group(1))
                if 35.0 <= pct_val <= 100.0:
                    class_10_hits.append((pct_val, page_num, para_idx, text))
                    class_12_hits.append((pct_val, page_num, para_idx, text))
                    if re.search(r"\bthroughout\b", both_m.group(0), re.IGNORECASE):
                        other_cutoff_in_para = bool(
                            re.search(
                                r"\b(?:cgpa|cpi|gpa)\b",
                                text,
                                re.IGNORECASE,
                            )
                            or any(
                                abs(float(m_p.group(1)) - pct_val) > 1e-6
                                for m_p in re.finditer(r"(\d{2}(?:\.\d{1,2})?)\s*%", text)
                            )
                        )
                        if not other_cutoff_in_para:
                            degree_pct_hits.append((pct_val, page_num, para_idx, text))
                    elif _ACROSS_DEGREE_CUE_RE.search(text[both_m.end() :]):
                        degree_pct_hits.append((pct_val, page_num, para_idx, text))
                    elif not re.search(r"[.!?]\s*$", text.strip()):
                        cont_parts: List[str] = []
                        for nxt_page, _, nxt_text in paragraphs[p_idx + 1 : p_idx + 5]:
                            if nxt_page != page_num:
                                break
                            nt = _strip_zero_width(nxt_text).strip()
                            if not nt or _is_standalone_label(nt) or _KEY_VALUE_LINE_RE.match(nt):
                                break
                            cont_parts.append(nt)
                            if re.search(r"[.!?]\s*$", nt):
                                break
                        if cont_parts:
                            continuation = f"{text[both_m.end() :]} " + " ".join(cont_parts)
                            m_cue = _ACROSS_DEGREE_CUE_RE.search(continuation)
                            if m_cue:
                                before_cue = continuation[: m_cue.start()]
                                has_other_cutoff = bool(
                                    re.search(r"\b\d{2,3}(?:\.\d+)?\s*%|\bcgpa\b", before_cue, re.IGNORECASE)
                                )
                                crosses_sentence = bool(
                                    re.search(r"(?<!\bB)(?<!\bM)\.\s+[A-Z]", before_cue)
                                )
                                if not has_other_cutoff and not crosses_sentence:
                                    evidence_snippet = f"{text} {' '.join(cont_parts)}"[:240]
                                    degree_pct_hits.append((pct_val, page_num, para_idx, evidence_snippet))
            except ValueError:
                pass
        elif lf_m:
            try:
                pct_val = float(lf_m.group(2))
                if 35.0 <= pct_val <= 100.0:
                    class_10_hits.append((pct_val, page_num, para_idx, text))
                    class_12_hits.append((pct_val, page_num, para_idx, text))
                    if _DEGREE_TOKEN_IN_LABEL_RE.search(lf_m.group(1) or ""):
                        degree_pct_hits.append((pct_val, page_num, para_idx, text))
            except ValueError:
                pass
        else:
            c10_m = _CLASS_10_RE.search(text)
            if c10_m:
                raw_10 = c10_m.group(1) or c10_m.group(2)
                if raw_10:
                    try:
                        v10 = float(raw_10)
                        if 35.0 <= v10 <= 100.0:
                            class_10_hits.append((v10, page_num, para_idx, text))
                    except ValueError:
                        pass
            c12_m = _CLASS_12_RE.search(text)
            if c12_m:
                raw_12 = c12_m.group(1) or c12_m.group(2)
                if raw_12:
                    try:
                        v12 = float(raw_12)
                        if 35.0 <= v12 <= 100.0:
                            class_12_hits.append((v12, page_num, para_idx, text))
                    except ValueError:
                        pass

        # Education gap years (including split consecutive paragraphs on the same page)
        def _extract_gap_from_text(candidate_text: str) -> Tuple[Optional[int], bool]:
            if _GAP_ZERO_RE.search(candidate_text):
                return 0, True
            gap_m_inner = _GAP_MAX_RE.search(candidate_text)
            if gap_m_inner:
                raw_g_inner = next((g for g in gap_m_inner.groups() if g is not None), None)
                if raw_g_inner is not None:
                    return int(raw_g_inner), False
            return None, False

        gap_val, _ = _extract_gap_from_text(text)
        if gap_val is not None:
            edu_gap_hits.append((gap_val, page_num, para_idx, text))
        elif not re.search(r"[.!?]\s*$", text.strip()) and re.search(
            r"\b(?:gap|more\s+than|max(?:imum)?|year\s+drop|break)\b",
            lower,
        ):
            gap_cont_parts: List[str] = []
            for nxt_page, _, nxt_text in paragraphs[p_idx + 1 : p_idx + 3]:
                if nxt_page != page_num:
                    break
                nt = _strip_zero_width(nxt_text).strip()
                if not nt or _is_standalone_label(nt) or _KEY_VALUE_LINE_RE.match(nt):
                    break
                gap_cont_parts.append(nt)
                combined_gap = f"{text} {' '.join(gap_cont_parts)}"
                g_val_cont, _ = _extract_gap_from_text(combined_gap)
                if g_val_cont is not None:
                    edu_gap_hits.append((g_val_cont, page_num, para_idx, combined_gap[:240]))
                    break
                if re.search(r"[.!?]\s*$", nt):
                    break

        # Experience requirement
        if experience_field["status"] == "Missing":
            em = re.search(r"\b(\d+\+?\s*(?:years?|yrs?)\s+(?:of\s+)?experience|freshers?\s+(?:only|eligible|welcome)|0\s*[-–]\s*\d\s*(?:years?|yrs?))\b", text, re.IGNORECASE)
            if em:
                experience_field = _field(em.group(1), source_text=text, page=page_num, paragraph=para_idx, confidence=0.8, status="Unverified")

        # Other explicit eligibility conditions (e.g., 10th/12th percentage, bond/service agreement)
        if re.search(r"\b(10th|12th|service\s+agreement|bond|gap\s+year)\b", lower) and len(other_conditions) < 5:
            other_conditions.append(text[:180])

        # Compensation: Stipend vs Base vs CTC vs Bonus vs Duration
        for st_val in _extract_stipend_candidates(text):
            stipend_hits.append((st_val, page_num, para_idx, text))

        base_spans: List[Tuple[int, int]] = []
        for base_m in _BASE_SALARY_RE.finditer(text):
            base_spans.append((base_m.start(), base_m.end()))
            try:
                base_hits.append((float(base_m.group(1)), page_num, para_idx, text))
            except ValueError:
                pass

        seen_ctc_spans: List[Tuple[int, int]] = []
        # First detect explicit CTC/package ranges (e.g. "5 LPA to 8 LPA", "5–8 LPA")
        for rng_m in _CTC_RANGE_RE.finditer(text):
            span = (rng_m.start(), rng_m.end())
            if any(not (span[1] <= bs[0] or span[0] >= bs[1]) for bs in base_spans):
                continue
            prefix_window = text[max(0, rng_m.start() - 25) : rng_m.start()]
            if _BONUS_PREFIX_RE.search(prefix_window):
                continue
            try:
                lo_val = float(rng_m.group(1))
                hi_val = float(rng_m.group(3))
                if 1.0 <= lo_val <= 200.0 and 1.0 <= hi_val <= 200.0 and lo_val < hi_val:
                    ctc_obs_hits.append(((lo_val, hi_val), page_num, para_idx, text))
                    seen_ctc_spans.append(span)
            except ValueError:
                pass

        for ctc_m in _CTC_LPA_RE.finditer(text):
            span = (ctc_m.start(), ctc_m.end())
            if any(not (span[1] <= bs[0] or span[0] >= bs[1]) for bs in base_spans):
                continue
            if any(not (span[1] <= cs[0] or span[0] >= cs[1]) for cs in seen_ctc_spans):
                continue
            try:
                ctc_val = float(ctc_m.group(1))
                if 1.0 <= ctc_val <= 200.0:
                    ctc_obs_hits.append(((ctc_val, ctc_val), page_num, para_idx, text))
                    seen_ctc_spans.append(span)
            except ValueError:
                pass

        for any_m in _ANY_LPA_RE.finditer(text):
            span = (any_m.start(), any_m.end())
            if any(not (span[1] <= bs[0] or span[0] >= bs[1]) for bs in base_spans):
                continue
            if any(not (span[1] <= cs[0] or span[0] >= cs[1]) for cs in seen_ctc_spans):
                continue
            prefix_window = text[max(0, any_m.start() - 25) : any_m.start()]
            if _BONUS_PREFIX_RE.search(prefix_window):
                continue
            try:
                ctc_val = float(any_m.group(1))
                if 1.0 <= ctc_val <= 200.0:
                    ctc_obs_hits.append(((ctc_val, ctc_val), page_num, para_idx, text))
                    seen_ctc_spans.append(span)
            except ValueError:
                pass

        if bonus_field["status"] == "Missing":
            bon_m = _BONUS_RE.search(text)
            if bon_m:
                bonus_field = _field(bon_m.group(1).strip(), source_text=text, page=page_num, paragraph=para_idx, confidence=0.78, status="Unverified")

        if duration_field["status"] == "Missing" and ("intern" in lower or "duration" in lower):
            dur_m = _DURATION_RE.search(text)
            if dur_m:
                duration_field = _field(dur_m.group(1).strip(), source_text=text, page=page_num, paragraph=para_idx, confidence=0.82, status="Unverified")

        # Deadlines (reject disclaimer prose without actual date/time cues)
        dl_m = _DEADLINE_LINE_RE.search(text)
        if dl_m:
            dl_raw = dl_m.group(1).strip(" .;-")
            dl_iso = _try_parse_date_iso(dl_raw)
            prefix_ctx = text[max(0, dl_m.start() - 35) : dl_m.start()]
            if _is_plausible_deadline_value(dl_raw, dl_iso, prefix_ctx):
                deadline_hits.append((dl_raw, dl_iso, page_num, para_idx, text))

        # Selection rounds & assessment / interview details
        for r_label, r_pat in _ROUND_PATTERNS:
            if r_pat.search(text) and r_label not in found_rounds:
                found_rounds[r_label] = (page_num, para_idx, text)
        if assessment_field["status"] == "Missing" and re.search(r"\b(online\s+(?:assessment|test)|coding\s+test|dsa|aptitude|duration\s*:\s*\d+\s*min)\b", lower):
            assessment_field = _field(text[:220], source_text=text, page=page_num, paragraph=para_idx, confidence=0.76, status="Unverified")
        if interview_field["status"] == "Missing" and re.search(r"\b(interview\s+(?:mode|process|details|schedule)|virtual\s+interview|on[- ]campus\s+interview)\b", lower):
            interview_field = _field(text[:220], source_text=text, page=page_num, paragraph=para_idx, confidence=0.76, status="Unverified")

        # Required documents
        if re.search(r"\b(documents?\s+required|required\s+documents?|bring|attach|upload|carry|submit)\b", lower):
            for d_label, d_pat in _DOC_PATTERNS:
                if d_pat.search(text) and d_label not in found_docs:
                    found_docs[d_label] = (page_num, para_idx, text)

    # Fallback when PDF block ordering places "Interview Rounds:" after the numbered stages
    if len(numbered_stages_ordered) < 2:
        by_page: Dict[int, List[Tuple[int, int, str]]] = {}
        for item in paragraphs:
            by_page.setdefault(item[0], []).append(item)
        for pg_num in sorted(by_page.keys()):
            fallback_stages, fallback_src = _extract_page_numbered_stages(by_page[pg_num])
            if len(fallback_stages) >= 2 and fallback_src is not None:
                numbered_stages_ordered = fallback_stages
                numbered_stages_src = fallback_src
                break

    # Deduplicate generic "Technical Interview" if numbered Tech 1/2 exist
    if "Technical Interview 1" in found_rounds and "Technical Interview" in found_rounds:
        found_rounds.pop("Technical Interview", None)

    # Resolve conflict-sensitive fields safely (preserving BOTH sources on conflict!)
    def _resolve_numeric_field(
        hits: List[Tuple[Any, int, int, str]],
        field_key: str,
        label: str,
        confidence: float = 0.88,
    ) -> Dict[str, Any]:
        if not hits:
            return _missing_field()
        distinct: Dict[Any, Tuple[int, int, str]] = {}
        for val, pg, pr, txt in hits:
            if val not in distinct:
                distinct[val] = (pg, pr, txt)
        if len(distinct) == 1:
            val, (pg, pr, txt) = next(iter(distinct.items()))
            return _field(val, source_text=txt, page=pg, paragraph=pr, confidence=confidence, status="Unverified")
        sources = [
            {"value": val, "page": pg, "paragraph": pr, "source_text": txt[:200]}
            for val, (pg, pr, txt) in distinct.items()
        ]
        conflicts.append(
            {
                "field": field_key,
                "label": label,
                "reason": f"Multiple conflicting {label} values found in the notice.",
                "sources": sources,
            }
        )
        first_val, (pg, pr, txt) = next(iter(distinct.items()))
        return _field(first_val, source_text=txt, page=pg, paragraph=pr, confidence=0.45, status="Conflicting")

    cgpa_field = _resolve_numeric_field(cgpa_hits, "eligibility.cgpa_cutoff", "CGPA cutoff")
    backlog_field = _resolve_numeric_field(backlog_hits, "eligibility.max_active_backlogs", "max active backlogs")
    hist_backlog_field = _resolve_numeric_field(
        hist_backlog_hits, "eligibility.max_historical_backlogs", "max historical backlogs"
    )
    class_10_field = _resolve_numeric_field(
        class_10_hits, "eligibility.min_class_10_percentage", "minimum Class 10 percentage"
    )
    class_12_field = _resolve_numeric_field(
        class_12_hits, "eligibility.min_class_12_percentage", "minimum Class 12 percentage"
    )
    edu_gap_field = _resolve_numeric_field(
        edu_gap_hits, "eligibility.max_education_gap_years", "maximum education gap (years)"
    )
    degree_pct_field = _resolve_numeric_field(
        degree_pct_hits, "eligibility.min_percentage_cutoff", "minimum degree percentage"
    )

    # Resolve annual CTC safely (salary ranges like 5–8 LPA are ONE observation, never a conflict!)
    ctc_min_field = _missing_field()
    ctc_max_field = _missing_field()
    if not ctc_obs_hits:
        ctc_field = _missing_field()
    else:
        distinct_ctc: Dict[Tuple[float, float], Tuple[int, int, str]] = {}
        for pair, pg, pr, txt in ctc_obs_hits:
            if pair not in distinct_ctc:
                distinct_ctc[pair] = (pg, pr, txt)
        if len(distinct_ctc) == 1:
            (lo, hi), (pg, pr, txt) = next(iter(distinct_ctc.items()))
            ctc_field = _field(lo, source_text=txt, page=pg, paragraph=pr, confidence=0.88, status="Unverified")
            if lo < hi:
                ctc_min_field = _field(lo, source_text=txt, page=pg, paragraph=pr, confidence=0.88, status="Unverified")
                ctc_max_field = _field(hi, source_text=txt, page=pg, paragraph=pr, confidence=0.88, status="Unverified")
        else:
            sources = [
                {
                    "value": (lo if lo == hi else f"{lo:g}-{hi:g}"),
                    "page": pg,
                    "paragraph": pr,
                    "source_text": txt[:200],
                }
                for (lo, hi), (pg, pr, txt) in distinct_ctc.items()
            ]
            conflicts.append(
                {
                    "field": "compensation.annual_ctc_lpa",
                    "label": "annual CTC (LPA)",
                    "reason": "Multiple conflicting annual CTC (LPA) values found in the notice.",
                    "sources": sources,
                }
            )
            (first_lo, first_hi), (pg, pr, txt) = next(iter(distinct_ctc.items()))
            ctc_field = _field(first_lo, source_text=txt, page=pg, paragraph=pr, confidence=0.45, status="Conflicting")
            if first_lo < first_hi:
                ctc_min_field = _field(first_lo, source_text=txt, page=pg, paragraph=pr, confidence=0.45, status="Conflicting")
                ctc_max_field = _field(first_hi, source_text=txt, page=pg, paragraph=pr, confidence=0.45, status="Conflicting")

    base_field = _resolve_numeric_field(base_hits, "compensation.base_salary_lpa", "base salary (LPA)")
    stipend_field = _resolve_numeric_field(stipend_hits, "compensation.monthly_stipend_inr", "monthly stipend (INR)")

    # Resolve opportunity_type strictly from evidence (UNKNOWN if missing or conflicting)
    if len(opportunity_type_hits) == 1:
        resolved_opp_type, (ot_pg, ot_pr, ot_txt) = next(iter(opportunity_type_hits.items()))
        opportunity_type_field = _field(
            resolved_opp_type,
            source_text=ot_txt,
            page=ot_pg,
            paragraph=ot_pr,
            confidence=0.9,
            status="Unverified",
        )
    elif len(opportunity_type_hits) > 1:
        resolved_opp_type = "UNKNOWN"
        first_src = next(iter(opportunity_type_hits.values()))
        opportunity_type_field = _field(
            "UNKNOWN",
            source_text=first_src[2],
            page=first_src[0],
            paragraph=first_src[1],
            confidence=0.4,
            status="Ambiguous",
        )
        conflicts.append(
            {
                "field": "opportunity.opportunity_type",
                "label": "Opportunity source classification",
                "reason": (
                    "Conflicting drive-type signals found ("
                    + ", ".join(sorted(opportunity_type_hits.keys()))
                    + "); officer review required."
                ),
                "sources": [
                    {"value": k, "page": pg, "paragraph": pr, "source_text": txt[:200]}
                    for k, (pg, pr, txt) in opportunity_type_hits.items()
                ],
            }
        )
    else:
        resolved_opp_type = "UNKNOWN"
        opportunity_type_field = _field(
            "UNKNOWN",
            source_text=None,
            page=None,
            paragraph=None,
            confidence=0.0,
            status="Missing",
        )

    # Deadlines conflict check (normalize equivalent date formats & fold year-omitted repeats)
    deadline_field = _missing_field()
    deadline_iso: Optional[str] = None
    if deadline_hits:
        distinct_dl: Dict[str, Tuple[str, int, int, str]] = {}
        iso_month_days: Dict[Tuple[int, int], str] = {}
        for raw_dl, iso_dl, pg, pr, txt in deadline_hits:
            if iso_dl is not None:
                if iso_dl not in distinct_dl:
                    distinct_dl[iso_dl] = (raw_dl, pg, pr, txt)
                try:
                    dt_iso = datetime.strptime(iso_dl, "%Y-%m-%d")
                    iso_month_days.setdefault((dt_iso.month, dt_iso.day), iso_dl)
                except ValueError:
                    pass
        if distinct_dl:
            for raw_dl, iso_dl, pg, pr, txt in deadline_hits:
                if iso_dl is not None:
                    continue
                md = _try_parse_month_day(raw_dl)
                if md is not None and md in iso_month_days:
                    continue
                # Keep only non-ISO hits that contain a distinct date/month token
                if md is not None:
                    key = raw_dl.lower()
                    if key not in distinct_dl:
                        distinct_dl[key] = (raw_dl, pg, pr, txt)
        else:
            for raw_dl, iso_dl, pg, pr, txt in deadline_hits:
                key = raw_dl.lower()
                if key not in distinct_dl:
                    distinct_dl[key] = (raw_dl, pg, pr, txt)
        if len(distinct_dl) == 1:
            key, (raw_dl, pg, pr, txt) = next(iter(distinct_dl.items()))
            deadline_iso = key if re.match(r"^\d{4}-\d{2}-\d{2}$", key) else None
            deadline_field = _field(
                raw_dl,
                source_text=txt,
                page=pg,
                paragraph=pr,
                confidence=0.9 if deadline_iso else 0.72,
                status="Unverified" if deadline_iso else "Ambiguous",
            )
        else:
            sources = [
                {"value": raw_dl, "iso": (k if re.match(r"^\d{4}-\d{2}-\d{2}$", k) else None), "page": pg, "paragraph": pr, "source_text": txt[:200]}
                for k, (raw_dl, pg, pr, txt) in distinct_dl.items()
            ]
            conflicts.append(
                {
                    "field": "recruitment.application_deadline",
                    "label": "Application deadline",
                    "reason": "Multiple conflicting application deadlines found in the notice.",
                    "sources": sources,
                }
            )
            first_key, (raw_dl, pg, pr, txt) = next(iter(distinct_dl.items()))
            deadline_iso = first_key if re.match(r"^\d{4}-\d{2}-\d{2}$", first_key) else None
            deadline_field = _field(raw_dl, source_text=txt, page=pg, paragraph=pr, confidence=0.4, status="Conflicting")

    # Assemble branches & degrees fields
    if found_branches:
        first_src = next(iter(found_branches.values()))
        eligible_branches_field = _field(
            list(found_branches.keys()),
            source_text=first_src[2],
            page=first_src[0],
            paragraph=first_src[1],
            confidence=0.88,
            status="Unverified",
        )
    elif all_eng_hit:
        eligible_branches_field = _field(
            ["All Engineering Branches"],
            source_text=all_eng_hit[2],
            page=all_eng_hit[0],
            paragraph=all_eng_hit[1],
            confidence=0.85,
            status="Unverified",
        )
    elif circuital_hit:
        eligible_branches_field = _field(
            ["Circuital Branches"],
            source_text=circuital_hit[2],
            page=circuital_hit[0],
            paragraph=circuital_hit[1],
            confidence=0.84,
            status="Unverified",
        )
    else:
        eligible_branches_field = _missing_field()

    excluded_branches_field = (
        _field(
            list(excluded_branches.keys()),
            source_text=next(iter(excluded_branches.values()))[2],
            page=next(iter(excluded_branches.values()))[0],
            paragraph=next(iter(excluded_branches.values()))[1],
            confidence=0.86,
            status="Unverified",
        )
        if excluded_branches
        else _missing_field()
    )

    degree_field = (
        _field(
            list(found_degrees.keys()),
            source_text=next(iter(found_degrees.values()))[2],
            page=next(iter(found_degrees.values()))[0],
            paragraph=next(iter(found_degrees.values()))[1],
            confidence=0.88,
            status="Unverified",
        )
        if found_degrees
        else _missing_field()
    )

    grad_year_field = (
        _field(
            sorted(grad_years_found.keys()),
            source_text=next(iter(grad_years_found.values()))[2],
            page=next(iter(grad_years_found.values()))[0],
            paragraph=next(iter(grad_years_found.values()))[1],
            confidence=0.88,
            status="Unverified",
        )
        if grad_years_found
        else _missing_field()
    )

    # Role category inference (lightweight, clearly marked Unverified)
    role_str = str(role_title.get("value") or "").lower()
    if any(k in role_str for k in ("sde", "software", "backend", "frontend", "full", "developer", "engineer")):
        job_category = _field("Software Engineering", source_text=role_title.get("source_text"), page=role_title.get("page"), paragraph=role_title.get("paragraph"), confidence=0.82, status="Unverified")
    elif any(k in role_str for k in ("data", "ml", "ai", "analyst")):
        job_category = _field("Data / AI Engineering", source_text=role_title.get("source_text"), page=role_title.get("page"), paragraph=role_title.get("paragraph"), confidence=0.8, status="Unverified")

    # Package summary (strictly distinguishes monthly stipend vs annual CTC / CTC range)
    pkg_parts: List[str] = []
    if stipend_field["value"] is not None:
        pkg_parts.append(f"₹{int(stipend_field['value']):,}/month (Internship Stipend)")
    if ctc_min_field["value"] is not None and ctc_max_field["value"] is not None:
        pkg_parts.append(f"₹{ctc_min_field['value']:g}–{ctc_max_field['value']:g} LPA (Annual CTC)")
    elif ctc_field["value"] is not None:
        pkg_parts.append(f"₹{ctc_field['value']:g} LPA (Annual CTC)")
    if base_field["value"] is not None:
        pkg_parts.append(f"₹{base_field['value']:g} LPA (Annual Base)")
    package_summary = (
        _field(
            " | ".join(pkg_parts),
            source_text=stipend_field.get("source_text") or ctc_field.get("source_text") or base_field.get("source_text"),
            page=stipend_field.get("page") or ctc_field.get("page") or base_field.get("page"),
            paragraph=stipend_field.get("paragraph") or ctc_field.get("paragraph") or base_field.get("paragraph"),
            confidence=0.86,
            status="Conflicting" if (ctc_field["status"] == "Conflicting" or stipend_field["status"] == "Conflicting") else "Unverified",
        )
        if pkg_parts
        else _missing_field()
    )

    if numbered_stages_ordered and numbered_stages_src is not None:
        rounds_field = _field(
            numbered_stages_ordered,
            source_text=numbered_stages_src[2],
            page=numbered_stages_src[0],
            paragraph=numbered_stages_src[1],
            confidence=0.9,
            status="Unverified",
        )
        round_count_val = len(numbered_stages_ordered)
    elif found_rounds:
        rounds_field = _field(
            list(found_rounds.keys()),
            source_text=next(iter(found_rounds.values()))[2],
            page=next(iter(found_rounds.values()))[0],
            paragraph=next(iter(found_rounds.values()))[1],
            confidence=0.85,
            status="Unverified",
        )
        round_count_val = len(found_rounds)
    else:
        rounds_field = _missing_field()
        round_count_val = 0

    docs_field = (
        _field(
            list(found_docs.keys()),
            source_text=next(iter(found_docs.values()))[2],
            page=next(iter(found_docs.values()))[0],
            paragraph=next(iter(found_docs.values()))[1],
            confidence=0.82,
            status="Unverified",
        )
        if found_docs
        else _missing_field()
    )

    role_titles_field = (
        _field(
            role_titles_list,
            source_text=role_title.get("source_text"),
            page=role_title.get("page"),
            paragraph=role_title.get("paragraph"),
            confidence=role_title.get("confidence", 0.9),
            status=role_title.get("status", "Unverified"),
        )
        if role_titles_list
        else _missing_field()
    )

    structured_data: Dict[str, Any] = {
        "company": {
            "company_name": company_name,
            "company_website": company_website,
            "company_description": company_description,
        },
        "opportunity": {
            "role_title": role_title,
            "role_titles": role_titles_field,
            "opportunity_type": opportunity_type_field,
            "job_category": job_category,
            "job_description": job_description,
            "employment_type": employment_type,
            "work_location": work_location,
            "work_mode": work_mode,
        },
        "eligibility": {
            "degree_requirements": degree_field,
            "eligible_branches": eligible_branches_field,
            "excluded_branches": excluded_branches_field,
            "all_engineering_branches": _field(
                bool(all_eng_hit),
                source_text=all_eng_hit[2] if all_eng_hit else None,
                page=all_eng_hit[0] if all_eng_hit else None,
                paragraph=all_eng_hit[1] if all_eng_hit else None,
                confidence=0.85 if all_eng_hit else 0.0,
                status="Unverified" if all_eng_hit else "Missing",
            ),
            "circuital_only": _field(
                bool(circuital_hit and not found_branches),
                source_text=circuital_hit[2] if circuital_hit else None,
                page=circuital_hit[0] if circuital_hit else None,
                paragraph=circuital_hit[1] if circuital_hit else None,
                confidence=0.84 if circuital_hit else 0.0,
                status="Unverified" if circuital_hit else "Missing",
            ),
            "cgpa_cutoff": cgpa_field,
            "cgpa_scale": (
                _field(cgpa_scale_val, source_text=cgpa_field.get("source_text"), page=cgpa_field.get("page"), paragraph=cgpa_field.get("paragraph"), confidence=0.85, status="Unverified")
                if cgpa_scale_val
                else _missing_field()
            ),
            "min_percentage_cutoff": degree_pct_field,
            "graduation_year": grad_year_field,
            "max_active_backlogs": backlog_field,
            "max_historical_backlogs": hist_backlog_field,
            "min_class_10_percentage": class_10_field,
            "min_class_12_percentage": class_12_field,
            "max_education_gap_years": edu_gap_field,
            "experience_requirements": experience_field,
            "other_conditions": (
                _field(other_conditions, source_text=other_conditions[0], page=1, paragraph=1, confidence=0.72, status="Unverified")
                if other_conditions
                else _missing_field()
            ),
        },
        "compensation": {
            "package_summary": package_summary,
            "annual_ctc_lpa": ctc_field,
            "annual_ctc_min_lpa": ctc_min_field,
            "annual_ctc_max_lpa": ctc_max_field,
            "base_salary_lpa": base_field,
            "monthly_stipend_inr": stipend_field,
            "internship_duration": duration_field,
            "bonus_or_additional": bonus_field,
        },
        "recruitment": {
            "application_deadline": deadline_field,
            "deadline_iso": deadline_iso,
            "registration_link": reg_link,
            "selection_rounds": rounds_field,
            "round_count": _field(round_count_val, confidence=0.88, status="Unverified") if round_count_val else _missing_field(),
            "assessment_details": assessment_field,
            "interview_info": interview_field,
            "required_documents": docs_field,
        },
    }

    missing_fields, ambiguous_fields = summarize_field_gaps(structured_data)
    extraction_status = "conflict_detected" if conflicts else "needs_review"

    default_title = (
        f"{company_name['value']} — {role_title['value']}"
        if company_name["value"] and role_title["value"]
        else company_name["value"]
        or role_title["value"]
        or (Path(filename).stem if filename else "Uploaded Placement Notice")
    )

    return {
        "title": str(default_title)[:255],
        "company_name": company_name["value"],
        "role_title": role_title["value"],
        "opportunity_type": resolved_opp_type,
        "deadline_iso": deadline_iso,
        "structured_data": structured_data,
        "conflicts": conflicts,
        "missing_fields": missing_fields,
        "ambiguous_fields": ambiguous_fields,
        "extraction_status": extraction_status,
    }


def summarize_field_gaps(structured_data: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """Collect missing and ambiguous/low-confidence field paths for review highlighting."""
    important_paths = (
        ("company", "company_name"),
        ("opportunity", "role_title"),
        ("opportunity", "employment_type"),
        ("opportunity", "work_location"),
        ("eligibility", "degree_requirements"),
        ("eligibility", "eligible_branches"),
        ("eligibility", "cgpa_cutoff"),
        ("eligibility", "graduation_year"),
        ("eligibility", "max_active_backlogs"),
        ("compensation", "package_summary"),
        ("recruitment", "application_deadline"),
        ("recruitment", "registration_link"),
        ("recruitment", "selection_rounds"),
        ("recruitment", "required_documents"),
    )
    missing: List[str] = []
    ambiguous: List[str] = []
    for section, key in important_paths:
        item = (structured_data.get(section) or {}).get(key)
        if not isinstance(item, dict):
            missing.append(f"{section}.{key}")
            continue
        st = item.get("status", "Missing")
        if st == "Missing" or item.get("value") is None:
            missing.append(f"{section}.{key}")
        elif st in ("Ambiguous", "Conflicting") or float(item.get("confidence") or 0.0) < 0.65:
            ambiguous.append(f"{section}.{key}")
    return missing, ambiguous


def _extract_normalized_roles(structured: Dict[str, Any], fallback_role: Optional[str] = None) -> set:
    opp = (structured or {}).get("opportunity") or {}
    roles: set = set()
    rt_meta = opp.get("role_titles")
    rt_val = rt_meta.get("value") if isinstance(rt_meta, dict) else rt_meta
    if isinstance(rt_val, list):
        for r in rt_val:
            txt = re.sub(r"\s+", " ", str(r or "").strip().lower())
            if txt:
                roles.add(txt)
    if not roles:
        r_meta = opp.get("role_title")
        r_val = r_meta.get("value") if isinstance(r_meta, dict) else r_meta
        raw_role = str(r_val or fallback_role or "").strip()
        if raw_role:
            for part in re.split(r"[,;\n•]+", raw_role):
                txt = re.sub(r"\s+", " ", part.strip().lower())
                if txt:
                    roles.add(txt)
    return roles


def _extract_grad_years(structured: Dict[str, Any]) -> set:
    elig = (structured or {}).get("eligibility") or {}
    gy_meta = elig.get("graduation_year")
    gy_val = gy_meta.get("value") if isinstance(gy_meta, dict) else gy_meta
    years: set = set()
    if isinstance(gy_val, list):
        for y in gy_val:
            try:
                years.add(int(y))
            except (TypeError, ValueError):
                continue
    elif gy_val is not None:
        try:
            years.add(int(gy_val))
        except (TypeError, ValueError):
            pass
    return years


def detect_cross_notice_conflicts(
    *,
    new_company: Optional[str],
    new_structured: Dict[str, Any],
    existing_notices: Sequence[Any],
) -> List[Dict[str, Any]]:
    """Compare a newly uploaded notice against earlier active notices for the same company, role, and batch."""
    if not new_company or not new_company.strip():
        return []
    norm_company = new_company.strip().lower()
    new_roles = _extract_normalized_roles(new_structured)
    new_years = _extract_grad_years(new_structured)
    cross_conflicts: List[Dict[str, Any]] = []

    compare_specs = (
        ("eligibility", "cgpa_cutoff", "CGPA cutoff", "numeric"),
        ("eligibility", "max_active_backlogs", "Max active backlogs", "numeric"),
        ("compensation", "annual_ctc_lpa", "Annual CTC (LPA)", "numeric"),
        ("compensation", "monthly_stipend_inr", "Monthly stipend (INR)", "numeric"),
        ("recruitment", "application_deadline", "Application deadline", "date"),
    )

    for existing in existing_notices:
        if getattr(existing, "status", None) == "archived":
            continue
        ex_company = (getattr(existing, "company_name", None) or "").strip().lower()
        if ex_company != norm_company:
            continue
        ex_data = getattr(existing, "structured_data", None) or {}
        old_roles = _extract_normalized_roles(ex_data, getattr(existing, "role_title", None))
        if new_roles and old_roles and new_roles.isdisjoint(old_roles):
            continue
        old_years = _extract_grad_years(ex_data)
        if new_years and old_years and new_years.isdisjoint(old_years):
            continue
        for section, key, label, kind in compare_specs:
            new_f = (new_structured.get(section) or {}).get(key)
            old_f = (ex_data.get(section) or {}).get(key)
            if not isinstance(new_f, dict) or not isinstance(old_f, dict):
                continue
            new_val = new_f.get("value")
            old_val = old_f.get("value")
            if new_val is None or old_val is None:
                continue
            if kind == "numeric":
                try:
                    if abs(float(new_val) - float(old_val)) <= 1e-6:
                        continue
                except (TypeError, ValueError):
                    if str(new_val).strip().lower() == str(old_val).strip().lower():
                        continue
            elif kind == "date":
                new_iso = (
                    (new_structured.get("recruitment") or {}).get("deadline_iso")
                    or _try_parse_date_iso(str(new_val))
                )
                old_iso = (
                    (ex_data.get("recruitment") or {}).get("deadline_iso")
                    or getattr(existing, "deadline_iso", None)
                    or _try_parse_date_iso(str(old_val))
                )
                if new_iso and old_iso:
                    if str(new_iso).strip() == str(old_iso).strip():
                        continue
                elif str(new_val).strip().lower() == str(old_val).strip().lower():
                    continue
            elif str(new_val).strip().lower() == str(old_val).strip().lower():
                continue
            new_f["status"] = "Conflicting"
            cross_conflicts.append(
                {
                    "field": f"{section}.{key}",
                    "label": label,
                    "reason": (
                        f"Conflicting {label} across two notices for {new_company}: "
                        f"'{old_val}' vs '{new_val}'."
                    ),
                    "sources": [
                        {
                            "notice_id": getattr(existing, "notice_id", None),
                            "notice_title": getattr(existing, "title", None),
                            "value": old_val,
                            "page": old_f.get("page"),
                            "source_text": old_f.get("source_text"),
                        },
                        {
                            "notice_id": "current_upload",
                            "notice_title": "Current uploaded notice",
                            "value": new_val,
                            "page": new_f.get("page"),
                            "source_text": new_f.get("source_text"),
                        },
                    ],
                }
            )
    return cross_conflicts
