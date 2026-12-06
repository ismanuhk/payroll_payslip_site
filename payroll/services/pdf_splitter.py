"""Split a combined payslip PDF into one PDF per employee.

Safety design
-------------
* A page with D distinct employee IDs is cut into D equal horizontal bands. Every band must
  contain exactly one ID, otherwise the page is NOT split and is flagged (needs_manual_split).
* The other slips' content is REMOVED from each output file with redactions (not merely
  cropped), so an employee's PDF cannot contain another employee's text or images.
* After cutting, the output file's own text is re-read: it must contain exactly one employee ID
  and no words may have been cut at the band edge.
* Completely blank pages are skipped.
"""
import re
from dataclasses import dataclass

try:
    import pymupdf as fitz
except ImportError:  # older PyMuPDF
    import fitz
from django.conf import settings

from . import layout
from .layout import distinct, find_ids, group_words_into_lines  # noqa: F401


@dataclass
class Slice:
    employee_id: str
    page_number: int  # 1-based
    index: int
    pdf_bytes: bytes
    needs_review: bool = False
    needs_manual_split: bool = False
    note: str = ""


def id_pattern(company=None):
    custom = company.id_regex.strip() if company is not None and company.id_regex else ""
    return re.compile(custom or settings.PAYSLIP_ID_REGEX, re.IGNORECASE)


def ids_in_text(text, pattern=None):
    return layout.ids_in_text(text, pattern or id_pattern())


def _page_ids(page, pattern, clip=None):
    return find_ids(page.get_text("words", clip=clip), page.get_text("text", clip=clip), pattern)


def page_lines(page):
    """Debug helper: the visual lines the splitter sees."""
    return group_words_into_lines(page.get_text("words"))


def _whole_page(src, pno):
    out = fitz.open()
    out.insert_pdf(src, from_page=pno, to_page=pno)
    data = out.tobytes(garbage=4, deflate=True)
    out.close()
    return data


def _extract(src, pno, clip, pattern):
    """Return (pdf_bytes, ids_in_output, words_changed, word_count) for one band."""
    full = src[pno].rect
    words_before = len(src[pno].get_text("words", clip=clip))
    out = fitz.open()
    out.insert_pdf(src, from_page=pno, to_page=pno)
    page = out[0]
    cut = False
    for r in (fitz.Rect(full.x0, full.y0, full.x1, clip.y0), fitz.Rect(full.x0, clip.y1, full.x1, full.y1)):
        if r.height > 0.5:
            page.add_redact_annot(r)
            cut = True
    if cut:
        page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)
    words_after = len(page.get_text("words", clip=clip))
    ids = _page_ids(page, pattern)
    if cut:
        page.set_cropbox(clip)
    data = out.tobytes(garbage=4, deflate=True)
    out.close()
    return data, ids, words_before != words_after, words_after


def split_page(src, pno, pattern=None):
    pattern = pattern or id_pattern()
    page = src[pno]
    rect = page.rect
    page_ids = _page_ids(page, pattern)

    if not page_ids:
        if not page.get_text("text").strip() and not page.get_images():
            return []  # completely blank page (for example a trailing empty page): nothing to send
        return [Slice("", pno + 1, 1, _whole_page(src, pno), True, True,
                      "No employee ID found on this page (cover/continuation page?)")]
    if len(page_ids) > settings.PAYSLIPS_PER_PAGE_MAX:
        return [Slice("", pno + 1, 1, _whole_page(src, pno), True, True,
                      f"{len(page_ids)} employee IDs on one page; could not split safely")]

    n = len(page_ids)
    top = rect.y0 + settings.PAYSLIP_MARGIN_TOP
    bottom = rect.y1 - settings.PAYSLIP_MARGIN_BOTTOM
    h = (bottom - top) / n
    bands = [fitz.Rect(rect.x0, top + i * h, rect.x1, top + (i + 1) * h) for i in range(n)]
    if n == 1:
        bands = [fitz.Rect(rect.x0, top, rect.x1, bottom)]

    results = []
    for band in bands:
        data, ids, changed, words = _extract(src, pno, band, pattern)
        if len(ids) != 1 or changed:
            why = "text cut at the band edge" if changed and len(ids) == 1 else f"{len(ids)} IDs in band"
            return [Slice("", pno + 1, 1, _whole_page(src, pno), True, True,
                          f"Page has {n} employee IDs but equal-height split failed ({why})")]
        results.append((ids[0], data, words))

    if len({r[0] for r in results}) != n:
        return [Slice("", pno + 1, 1, _whole_page(src, pno), True, True,
                      "Same employee ID appeared in two bands; could not split safely")]

    slices = []
    for idx, (eid, data, words) in enumerate(results, start=1):
        low = words < settings.PAYSLIP_MIN_WORDS
        slices.append(Slice(eid, pno + 1, idx, data, needs_review=low,
                            note="Very little text in this slice; check the preview" if low else ""))
    return slices


def inspect_pdf(path, max_pages=None, debug=False):
    """Used by `manage.py inspect_pdf`."""
    pattern = id_pattern()
    src = fitz.open(path)
    report, debug_lines = [], []
    for pno in range(min(len(src), max_pages or len(src))):
        if debug and pno == 0:
            debug_lines = page_lines(src[pno])
        slices = split_page(src, pno, pattern)
        report.append((pno + 1, [(s.employee_id, s.needs_manual_split, s.needs_review, s.note) for s in slices]))
    src.close()
    return report, debug_lines
