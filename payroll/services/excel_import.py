import re
from collections import Counter
from dataclasses import dataclass, field

import pandas as pd
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction

from payroll.models import Employee

from .ids import normalize_employee_id


class ExcelImportError(Exception):
    pass


ALIASES = {
    "employee_id": ["employee id", "emp id", "empid", "employee code", "emp code", "employee no",
                    "employee number", "emp no", "id"],
    "employee_name": ["employee name", "emp name", "name", "full name"],
    "email": ["email", "email id", "email address", "e mail", "mail id", "official email", "work email"],
}


def _norm_header(h):
    return re.sub(r"[^a-z0-9]+", " ", str(h).lower()).strip()


def map_columns(columns):
    lookup = {_norm_header(c): c for c in columns}
    mapping = {}
    for key, names in ALIASES.items():
        for n in names:
            if n in lookup:
                mapping[key] = lookup[n]
                break
    missing = [k for k in ALIASES if k not in mapping]
    return mapping, missing


@dataclass
class ImportResult:
    total_rows: int = 0
    created: int = 0
    updated: int = 0
    deactivated: int = 0
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def as_dict(self):
        return {
            "total_rows": self.total_rows, "created": self.created, "updated": self.updated,
            "deactivated": self.deactivated, "errors": self.errors[:300], "warnings": self.warnings[:300],
            "error_count": len(self.errors), "warning_count": len(self.warnings),
        }


def import_employees(file, company):
    """Validate the sheet and upsert employees.

    Policy (deliberately conservative, because a wrong email leaks salary data):
      * rows with duplicate IDs are excluded entirely (both copies) and reported;
      * rows with an invalid email are imported WITHOUT an email, so they can never be sent;
      * employees that are not in this sheet are marked inactive.
    """
    try:
        file.seek(0)
        df = pd.read_excel(file, dtype=str, engine="openpyxl")
        file.seek(0)
    except Exception as exc:  # noqa: BLE001
        raise ExcelImportError(f"Could not read the Excel file: {exc}") from exc

    df = df.fillna("")
    mapping, missing = map_columns(df.columns)
    if missing:
        raise ExcelImportError(
            "Missing required column(s): " + ", ".join(missing) + ". Columns found: "
            + ", ".join(str(c) for c in df.columns)
        )

    res = ImportResult()
    first_seen, dup_ids, parsed = {}, set(), []
    for i, (_, row) in enumerate(df.iterrows(), start=2):
        eid = normalize_employee_id(row[mapping["employee_id"]])
        name = str(row[mapping["employee_name"]]).strip()
        email = str(row[mapping["email"]]).strip().lower()
        if not (eid or name or email):
            continue
        res.total_rows += 1
        if not eid:
            res.errors.append(f"Row {i}: missing employee ID")
            continue
        if eid in first_seen:
            dup_ids.add(eid)
            res.errors.append(f"Row {i}: duplicate employee ID {eid} (first on row {first_seen[eid]}); excluded")
            continue
        first_seen[eid] = i
        if not name:
            res.warnings.append(f"Row {i}: {eid} has no name")
        if not email:
            res.warnings.append(f"Row {i}: {eid} has no email address")
        else:
            try:
                validate_email(email)
            except ValidationError:
                res.errors.append(f"Row {i}: invalid email '{email}' for {eid}; imported without email")
                email = ""
        parsed.append((eid, name, email))

    parsed = [p for p in parsed if p[0] not in dup_ids]
    email_counts = Counter(p[2] for p in parsed if p[2])
    for em, n in email_counts.items():
        if n > 1:
            res.warnings.append(f"Email {em} is used by {n} employees")

    with transaction.atomic():
        for eid, name, email in parsed:
            _, created = Employee.objects.update_or_create(
                company=company, employee_id=eid, defaults={"employee_name": name, "email": email, "active": True}
            )
            if created:
                res.created += 1
            else:
                res.updated += 1
        keep = {p[0] for p in parsed}
        stale = [e for e in Employee.objects.filter(company=company, active=True).values_list("employee_id", flat=True)
                 if e not in keep]
        for k in range(0, len(stale), 500):
            res.deactivated += Employee.objects.filter(
                company=company, employee_id__in=stale[k:k + 500]).update(active=False)
    return res
