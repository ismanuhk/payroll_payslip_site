"""Gmail API + Google OAuth 2.0 (web flow), one connection per company.
Tokens are kept in 0600 files outside the web root, one file per company."""
import json
import os

from django.conf import settings

SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]


class GmailNotConnected(Exception):
    pass


class WrongAccount(Exception):
    pass


def token_path(company):
    return os.path.join(settings.GOOGLE_TOKEN_DIR, f"gmail_token_{company.pk}.json")


def is_connected(company):
    try:
        with open(token_path(company)) as fh:
            return bool(json.load(fh).get("refresh_token"))
    except (OSError, ValueError):
        return False


def connected_email(company):
    try:
        with open(token_path(company)) as fh:
            return json.load(fh).get("account_email", "")
    except (OSError, ValueError):
        return ""


def _save_token(company, creds_json, account_email=None):
    path = token_path(company)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = json.loads(creds_json)
    data["account_email"] = account_email or connected_email(company)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.chmod(path, 0o600)


def get_service(company):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    if not is_connected(company):
        raise GmailNotConnected(f"Gmail is not connected for {company.name}. Connect the sender account first.")
    creds = Credentials.from_authorized_user_file(token_path(company), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except Exception as exc:  # noqa: BLE001
            raise GmailNotConnected(f"Gmail authorisation expired or was revoked ({exc}). Reconnect Gmail.") from exc
        _save_token(company, creds.to_json())
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _flow(state=None):
    from google_auth_oauthlib.flow import Flow

    if not os.path.exists(settings.GOOGLE_CLIENT_SECRETS_FILE):
        raise GmailNotConnected(f"OAuth client file not found: {settings.GOOGLE_CLIENT_SECRETS_FILE}")
    return Flow.from_client_secrets_file(
        settings.GOOGLE_CLIENT_SECRETS_FILE, scopes=SCOPES, redirect_uri=settings.GOOGLE_REDIRECT_URI, state=state
    )


def begin_authorization(session, company):
    flow = _flow()
    url, state = flow.authorization_url(access_type="offline", prompt="consent", login_hint=company.gmail_sender)
    session["gmail_oauth_state"] = state
    session["gmail_code_verifier"] = getattr(flow, "code_verifier", None)
    session["gmail_company_id"] = company.pk
    return url


def finish_authorization(session, query_string, company):
    from google.auth.transport import requests as grequests
    from google.oauth2 import id_token

    state = session.pop("gmail_oauth_state", None)
    verifier = session.pop("gmail_code_verifier", None)
    started_for = session.pop("gmail_company_id", None)
    if not state or started_for != company.pk:
        raise GmailNotConnected("OAuth session expired or belongs to another company. Start the connection again.")
    flow = _flow(state=state)
    if verifier:
        flow.code_verifier = verifier
    flow.fetch_token(authorization_response=f"{settings.GOOGLE_REDIRECT_URI}?{query_string}")
    creds = flow.credentials
    info = id_token.verify_oauth2_token(
        creds.id_token, grequests.Request(), flow.client_config["client_id"], clock_skew_in_seconds=120
    )
    email = (info.get("email") or "").lower()
    if email != company.gmail_sender.lower():
        raise WrongAccount(f"Signed in as {email}, but {company.name}'s sender is {company.gmail_sender}.")
    if not creds.refresh_token:
        raise GmailNotConnected("Google did not return a refresh token. Remove the app's access in your Google "
                                "account and connect again.")
    _save_token(company, creds.to_json(), account_email=email)
    return email


def disconnect(company):
    try:
        os.remove(token_path(company))
    except FileNotFoundError:
        pass
