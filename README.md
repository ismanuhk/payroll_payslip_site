# Payroll Payslip Email Automation

## Windows quick start (SQLite, local test)

1. Unzip into a NEW folder and open it (you must see `manage.py` inside).
2. Double-click **setup_windows.bat**. It creates the environment, installs everything, creates the database and
   asks you to choose an admin username and password (the password is invisible while you type).
3. Double-click **run_tests.bat**. The last lines must say `OK`.
4. Drag your payslip PDF onto **check_pdf.bat** to see the IDs the app finds (nothing is sent).
5. Double-click **run_server.bat**, open http://localhost:8000 and sign in.

The default ID pattern already understands labels such as `Trainee I'D`, `Employee ID`, `Emp Code`, `Staff No`.

---

Django web app that splits one combined payslip PDF into individual payslips, matches each to an employee in an
Excel sheet, and emails each employee only their own payslip through the Gmail API (Google OAuth 2.0).

## Several companies in one app

Only the main administrator (superuser) creates companies and logins, in the admin panel at `/admin/`.

1. Sign in as the superuser and open `/admin/`.
2. **Payroll > Companies > Add**: name, Gmail sender, test addresses, subject, daily limit
   (leave "Id regex" empty unless that company's payslips use a different label).
3. **Authentication and Authorization > Users > Add**: username and password, then on the next page scroll to
   **Membership** and choose the company. Leave *Staff status* and *Superuser status* unticked.
4. Add the company's Gmail sender as a *Test user* in Google Cloud.
5. In the app: **Companies > Open this company > Gmail > Connect Gmail** (sign in as that sender).

A company login sees only its own runs, employees, payslips, Gmail connection and audit log. It cannot open
other companies' pages (they return "not found"), the Companies page, or the admin panel. A login without a
company sees "No access".

## What is implemented

| Area | How |
|---|---|
| Admin login | Django auth; only superusers or the **Payroll Admins** group can use payroll pages; every action goes to the audit log |
| Excel import | Flexible headers, required columns, email validation, duplicate / missing detection, employees absent from the sheet become inactive |
| PDF splitting | PyMuPDF; handles 1, 2 or 3 payslips per page; other slips' content is **redacted out** of each file; uncertain pages are blocked, never guessed |
| Matching | MATCHED / UNMATCHED / DUPLICATE / MISSING EMAIL / INACTIVE / NEEDS REVIEW + explicit admin approval |
| Preview & sending | Preview of ID, recipient and PDF; one email per employee; test email to approved addresses; test-batch gate |
| Batches | Batch size, pause/resume, rolling-24h quota guard, stops on quota/auth errors |
| Duplicate protection | `SENDING` is saved before the Gmail call; uncertain outcomes become `REVIEW` and are never auto-retried |
| Reports | `PENDING`, `SENT`, `FAILED`, `REVIEW`, `FILE NOT FOUND`; Excel export with summary, payslips and email log |

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # edit it (set DJANGO_SECRET_KEY, DB_*, ...)
python manage.py makemigrations payroll
python manage.py migrate
python manage.py createsuperuser
python manage.py test payroll # run this first
python manage.py runserver    # DJANGO_DEBUG=1 for local development
```

Quick local trial without PostgreSQL: set `USE_SQLITE=1` and `DJANGO_DEBUG=1` in `.env`.

Optional: create a group named **Payroll Admins** in `/admin/` and add non-superuser payroll staff to it.

## Free demo hosting on Render

The `render.yaml` Blueprint configures a free web service and PostgreSQL database.
Push this project to a **private** GitHub repository, then create a Blueprint in
Render from that repository. Render supplies the database URL and a generated
Django secret key; the app reads Render's hostname for allowed-host and CSRF
settings.

This is for a demo with synthetic data only. Free Render services sleep when
idle, their local filesystem is temporary (uploaded/generated PDFs and Gmail
token files can disappear), and free PostgreSQL databases expire after 30 days.
Do not upload real employee data or rely on this setup for payroll operations.
The first successful deployment creates the `Manu` superuser; its password
is configured by `DJANGO_SUPERUSER_PASSWORD` in the Render environment.
To connect Gmail, add the OAuth client JSON as a Render secret file named
`client_secret.json`. The Blueprint sets `GOOGLE_CLIENT_SECRETS_FILE` to
`/etc/secrets/client_secret.json`. Set `GOOGLE_REDIRECT_URI` to
`https://<your-service>.onrender.com/gmail/callback/`.
Never commit OAuth credentials; expect to reconnect Gmail if the service restarts.

## Google Cloud / Gmail setup (sender: ismanuhk@gmail.com)

1. Create a project in Google Cloud Console and enable the **Gmail API**.
2. OAuth consent screen: add the sender as a user; add scope `gmail.send`.
   **Publish the app (In production).** While it is in *Testing* status, Google expires refresh tokens after 7 days.
   For your own single account the "unverified app" warning can be accepted.
3. Create an OAuth client of type **Web application** and add the redirect URI from your `.env`
   (`http://localhost:8000/gmail/callback/` locally, an `https://` URL in production).
4. Download the JSON to `secrets/client_secret.json` (or the path in `GOOGLE_CLIENT_SECRETS_FILE`).
5. In the app open **Gmail -> Connect Gmail** and sign in as the sender. Sign-in with any other account is rejected.

Each company's refresh token is stored in its own file in `GOOGLE_TOKEN_DIR` (default `secrets/`) with mode 0600. Keep `secrets/` out of git and out of any web root.

## Tuning the PDF ID extraction (do this before payroll day)

```bash
python manage.py inspect_pdf sample.pdf
```

prints the ID found for every payslip and flags pages that cannot be split. If a page is blocked, run
`python manage.py inspect_pdf sample.pdf --lines 1` to see the text lines the app reads on page 1 (the ID label and
its number must be on the same visual line), then adjust `PAYSLIP_ID_REGEX` (one capture group = the ID, applied
to each line separately). The default already understands Employee ID / Emp Code / Emp No / Trainee ID / Staff ID. Use `PAYSLIP_MARGIN_TOP/BOTTOM` when pages have a header/footer
that is not part of any payslip.

The splitter cuts a page with *N distinct IDs* into *N equal-height bands* and then verifies that every band
contains exactly one ID and that no text was cut. If your layout is different (unequal slips), the page is blocked
and shown in the review list instead of being guessed. Blocked pages can never be sent: fix the PDF and upload it again.

## Daily sending workflow

1. Create the month, upload Excel, upload PDF, review the matching table.
2. Open a few payslips, check the preview, **Send test** to your own address.
3. Send a small real batch (<= `TEST_BATCH_SIZE`), check it, then click **I checked the test results**.
4. Send batches (for example 400 per day). Use **Pause** any time. Run `python manage.py send_batch <run_id> --size 400`
   if you prefer the command line.
5. Resolve every `REVIEW` item by checking the Gmail *Sent* folder (**It was sent** / **Not sent: retry later**).
6. Download the Excel report.

## Production notes

* PostgreSQL, HTTPS only (`DJANGO_DEBUG=0` enables secure cookies, HSTS and SSL redirect).
* Run with: `gunicorn config.wsgi --workers 2 --timeout 600`. PDF splitting runs inside the upload request, so
  keep the timeout high. Batch sending runs in a background thread of the web process and survives page reloads;
  if the server restarts mid-send, items that were in flight become `REVIEW` instead of being re-sent.
* Run `python manage.py collectstatic` once (admin CSS via WhiteNoise).
* Uploaded and generated PDFs live in `PRIVATE_STORAGE_ROOT`, outside any web root, and are only served through
  authenticated views. Encrypt the disk, back it up, and apply your retention policy (delete old runs' files).
* Consider rate-limiting the login page (for example `django-axes`) and putting the app behind a VPN.

## Gmail limits

The website does not raise Gmail's limits. A personal Gmail account is generally limited to around 500 messages
per day (not guaranteed), and anything you send from Gmail yourself counts too. The app counts only what it sent
(rolling 24 hours, `DAILY_SEND_LIMIT`, default 400). Test with real volume before payroll day, or use a Google
Workspace account for higher limits.
