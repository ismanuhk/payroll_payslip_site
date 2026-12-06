"""Layout-aware ID detection (pure Python, no PyMuPDF/Django needed so it is easy to test).

PDFs made from Excel often store the cells of one printed row in a different order than they appear.
So instead of trusting the raw text order, words are grouped into visual lines by their vertical
position and the ID pattern is applied to each visual line ("Trainee I'D   10005055   Paid Days  24").
"""
from .ids import normalize_employee_id


def group_words_into_lines(words, tolerance=3.0):
    """words: tuples (x0, y0, x1, y1, text, ...). Returns [(y_top, 'joined text'), ...] top to bottom."""
    items = sorted(words, key=lambda w: ((w[1] + w[3]) / 2.0, w[0]))
    lines, cur, cur_y = [], [], None
    for w in items:
        y = (w[1] + w[3]) / 2.0
        if cur and abs(y - cur_y) <= tolerance:
            cur.append(w)
        else:
            if cur:
                lines.append(cur)
            cur, cur_y = [w], y
    if cur:
        lines.append(cur)
    out = []
    for ln in lines:
        ln.sort(key=lambda w: w[0])
        out.append((min(w[1] for w in ln), " ".join(str(w[4]) for w in ln)))
    return out


def distinct(seq):
    return list(dict.fromkeys(i for i in seq if i))


def ids_in_text(text, pattern):
    return [normalize_employee_id(m.group(1)) for m in pattern.finditer(text)]


def ids_from_words(words, pattern):
    found = []
    for y, text in group_words_into_lines(words):
        for m in pattern.finditer(text):
            found.append((y, normalize_employee_id(m.group(1))))
    return found


def find_ids(words, text, pattern):
    """Visual-line matching first; plain text order only as a fallback when nothing was found."""
    ids = distinct(i for _, i in ids_from_words(words, pattern))
    return ids or distinct(ids_in_text(text, pattern))
