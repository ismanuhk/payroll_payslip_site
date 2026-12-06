import re


def normalize_employee_id(value):
    """Canonical form used for BOTH the Excel IDs and the IDs extracted from the PDF."""
    if value is None:
        return ""
    s = str(value).strip()
    if re.fullmatch(r"\d+\.0+", s):  # Excel numeric artefact: 1234.0
        s = s.split(".")[0]
    return re.sub(r"\s+", "", s).upper()
