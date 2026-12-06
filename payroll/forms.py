import calendar
import re

from django import forms
from django.conf import settings

from .models import Company, PayrollRun


class RunForm(forms.ModelForm):
    payroll_month = forms.TypedChoiceField(
        choices=[(i, calendar.month_name[i]) for i in range(1, 13)], coerce=int,
        widget=forms.Select(attrs={"class": "form-select"}))

    class Meta:
        model = PayrollRun
        fields = ["payroll_month", "payroll_year"]
        widgets = {"payroll_year": forms.NumberInput(attrs={"class": "form-control"})}


class ExcelUploadForm(forms.Form):
    file = forms.FileField(widget=forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".xlsx,.xlsm"}))

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith((".xlsx", ".xlsm")):
            raise forms.ValidationError("Upload an .xlsx file.")
        if f.size > 20 * 1024 * 1024:
            raise forms.ValidationError("Excel file is larger than 20 MB.")
        return f


class PdfUploadForm(forms.Form):
    file = forms.FileField(widget=forms.ClearableFileInput(attrs={"class": "form-control", "accept": ".pdf"}))

    def clean_file(self):
        f = self.cleaned_data["file"]
        if not f.name.lower().endswith(".pdf"):
            raise forms.ValidationError("Upload a .pdf file.")
        if f.size > settings.MAX_PDF_UPLOAD_MB * 1024 * 1024:
            raise forms.ValidationError(f"PDF is larger than {settings.MAX_PDF_UPLOAD_MB} MB.")
        head = f.read(5)
        f.seek(0)
        if head != b"%PDF-":
            raise forms.ValidationError("This file is not a valid PDF.")
        return f


class BatchForm(forms.Form):
    size = forms.IntegerField(min_value=1, max_value=1000,
                              widget=forms.NumberInput(attrs={"class": "form-control", "style": "width:110px"}))


class TestSendForm(forms.Form):
    recipient = forms.ChoiceField(widget=forms.Select(attrs={"class": "form-select form-select-sm"}))

    def __init__(self, *args, company=None, **kwargs):
        super().__init__(*args, **kwargs)
        choices = company.test_recipient_list() if company is not None else []
        self.fields["recipient"].choices = [(r, r) for r in choices]


class CompanyForm(forms.ModelForm):
    class Meta:
        model = Company
        fields = ["name", "gmail_sender", "test_recipients", "email_subject_template", "daily_send_limit", "id_regex", "active"]
        widgets = {f: forms.TextInput(attrs={"class": "form-control"}) for f in
                   ["name", "gmail_sender", "test_recipients", "email_subject_template", "id_regex"]}
        widgets["daily_send_limit"] = forms.NumberInput(attrs={"class": "form-control"})

    def clean_email_subject_template(self):
        value = self.cleaned_data["email_subject_template"]
        try:
            value.format(month="January", year=2026, employee_id="1", employee_name="A", company="C")
        except (KeyError, IndexError, ValueError) as exc:
            raise forms.ValidationError(f"Invalid subject template: {exc}. Allowed: {{month}} {{year}} "
                                        "{employee_id} {employee_name} {company}")
        return value

    def clean_id_regex(self):
        value = self.cleaned_data["id_regex"].strip()
        if value:
            try:
                if re.compile(value).groups < 1:
                    raise forms.ValidationError("The pattern needs one capture group ( ) around the employee ID.")
            except re.error as exc:
                raise forms.ValidationError(f"Invalid regex: {exc}")
        return value
