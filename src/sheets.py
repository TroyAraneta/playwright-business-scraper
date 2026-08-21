"""Google Sheets integration using gspread with a service account JSON key."""

from __future__ import annotations

import functools
import inspect
import json
import logging
from pathlib import Path
from datetime import datetime
from typing import Any

import requests
import gspread
from google.oauth2.service_account import Credentials


SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# Wait at most this many seconds for each Sheets API request (connect + read).
# Without an explicit timeout a hung request would block the caller indefinitely.
GSPREAD_TIMEOUT = 30

# Handles are cached per run so API calls are not repeated for every lead.
# Keys include credentials_path so multiple service accounts never collide.
_client_cache: dict[str, gspread.Client] = {}
_spreadsheet_cache: dict[tuple[str, str], gspread.Spreadsheet] = {}
_worksheet_cache: dict[tuple[str, str, str], gspread.Worksheet] = {}
# Rejected-sheet headers verified to exist, keyed by (credentials_path, spreadsheet_id).
_rejected_verified_headers: dict[tuple[str, str], list[str]] = {}


# ---- Service account key location ------------------------------------------
# The key is resolved through a single helper so callers can pass a stale or
# missing path and still find the file after it moved (e.g. into credentials/).
# The file name lives in exactly one place — here — not in the callers.

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SERVICE_ACCOUNT_FILENAME = "mythic-ego-496503-p4-da9073de8d38.json"


def resolve_credentials_path(configured_path: str = "") -> str:
    """Return an existing path to the Google service account JSON key.

    Resolution order:
      1. ``configured_path`` itself, when it already exists (an explicit,
         current choice, e.g. one picked via the file browser).
      2. ``credentials/<filename>`` under the project root — the canonical
         location.
      3. ``<filename>`` at the project root — the legacy location, kept for
         backwards compatibility.

    When ``configured_path`` is set but no longer exists (e.g. a stored path
    pointing at the old root location after the key moved into ``credentials/``),
    its file name is reused for steps 2 and 3 so the moved key is still found.

    Raises
    ------
    FileNotFoundError
        With an actionable message when the key cannot be found anywhere.
    """
    configured = (configured_path or "").strip()
    if configured:
        configured_file = Path(configured)
        if configured_file.is_file():
            return str(configured_file)
        filename = configured_file.name
    else:
        filename = SERVICE_ACCOUNT_FILENAME

    candidates = [
        PROJECT_ROOT / "credentials" / filename,
        PROJECT_ROOT / filename,
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)

    raise FileNotFoundError(
        "Google service account JSON key not found.\n\n"
        "Place your service account JSON key in one of these locations:\n"
        f"  • {candidates[0]}\n"
        f"  • {candidates[1]}\n"
        "\n"
        "Or select the key file directly in the 'Service Account JSON' field "
        "of the Maps Batch GUI."
    )


# ---- Google Sheets permission-error handling --------------------------------
# A 403 from the Sheets API almost always means the spreadsheet was never
# shared with the service account, so instead of a bare "APIError: [403]"
# we print an actionable banner with the spreadsheet ID and account email.

_explained_permission_errors: set[gspread.exceptions.APIError] = set()


def _is_permission_error(exc: gspread.exceptions.APIError) -> bool:
    """Return True when the APIError is a 403 permission error."""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code == 403
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status == 403:
        return True
    return "[403]" in str(exc)


def _service_account_email(credentials_path: str) -> str:
    """Return the ``client_email`` from the service account JSON for display."""
    if not credentials_path:
        return "<not configured>"
    try:
        resolved = resolve_credentials_path(credentials_path)
        with open(resolved, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        email = data.get("client_email")
        return email if email else "<no 'client_email' key in JSON>"
    except FileNotFoundError:
        return "<credentials file not found>"
    except Exception:
        return "<could not read credentials file>"


def _explain_permission_error(
    exc: gspread.exceptions.APIError,
    credentials_path: str,
    spreadsheet_id: str,
) -> None:
    """Print an actionable banner for a 403 permission error.

    The original exception is never swallowed; the caller re-raises it.  The
    ``_explained_permission_errors`` set stops the same exception (which can
    bubble through several nested guarded calls) from printing the banner
    more than once.
    """
    if exc in _explained_permission_errors:
        return
    _explained_permission_errors.add(exc)

    banner = (
        "=" * 74 + "\n"
        "GOOGLE SHEETS PERMISSION ERROR (403)\n"
        "\n"
        "The Google Service Account does not have permission to modify this spreadsheet.\n"
        "\n"
        "This usually happens when:\n"
        "  • You created a new Google Sheet.\n"
        "  • You forgot to share it with the Service Account.\n"
        "  • The spreadsheet ID points to a different sheet.\n"
        "  • The service account JSON belongs to another Google Cloud project.\n"
        "\n"
        "How to fix:\n"
        "  1. Open the service account JSON.\n"
        "  2. Copy the \"client_email\".\n"
        "  3. Open the target Google Spreadsheet.\n"
        "  4. Click Share.\n"
        "  5. Add the service account email as an Editor.\n"
        "  6. Verify the spreadsheet_id matches the sheet you intended.\n"
        "\n"
        f"Current spreadsheet ID:\n{spreadsheet_id or '<not configured>'}\n"
        "\n"
        f"Current service account:\n{_service_account_email(credentials_path)}\n"
        "\n"
        "Original Google API error:\n"
        f"{exc!r}\n"
        + "=" * 74
    )
    print(banner, flush=True)


def _guard_sheet_permission(func):
    """Explain 403 permission errors raised by the wrapped sheet function.

    On ``gspread.exceptions.APIError`` with a 403 status, prints the actionable
    banner (once per exception) and re-raises the original exception unchanged,
    so normal behavior (including other handlers and the traceback) is kept.
    """
    sig = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except gspread.exceptions.APIError as exc:
            if _is_permission_error(exc):
                bound = sig.bind(*args, **kwargs)
                _explain_permission_error(
                    exc,
                    bound.arguments.get("credentials_path", ""),
                    bound.arguments.get("spreadsheet_id", ""),
                )
            raise

    return wrapper


def _get_gspread_client(credentials_path: str) -> gspread.Client:
    """Authenticate and return a gspread client using a service account JSON key.

    Parameters
    ----------
    credentials_path:
        Path to the service account JSON key file.

    Returns
    -------
    gspread.Client
        An authorized gspread client.
    """
    resolved = resolve_credentials_path(credentials_path)
    client = _client_cache.get(resolved)
    if client is not None:
        return client
    creds = Credentials.from_service_account_file(resolved, scopes=SCOPES)
    client = gspread.authorize(creds)
    # Bound each request so a hung API call can't block the Rejected-sheet
    # flush forever. Timeouts surface as requests.exceptions.Timeout.
    client.http_client.set_timeout(GSPREAD_TIMEOUT)
    _client_cache[resolved] = client
    return client


def is_timeout_error(exc: BaseException) -> bool:
    """Return True when *exc* — or anything it was chained from — is a network timeout.

    gspread surfaces transport failures (timeouts, connection errors) directly
    rather than wrapping them, so the caller sees ``requests.exceptions.Timeout``.
    The cause chain is walked so a future wrapper can't hide a timeout behind a
    generic exception.
    """
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (requests.exceptions.Timeout, TimeoutError)):
            return True
        current = current.__cause__ or current.__context__
    return False


@_guard_sheet_permission
def _get_spreadsheet(
    client: gspread.Client,
    credentials_path: str,
    spreadsheet_id: str,
) -> gspread.Spreadsheet:
    """Return a cached ``Spreadsheet`` handle for the given spreadsheet ID.

    The first call opens the spreadsheet (one API read); later calls reuse the
    cached handle so per-lead writes do not re-read the spreadsheet.
    """
    cache_key = (credentials_path, spreadsheet_id)
    spreadsheet = _spreadsheet_cache.get(cache_key)
    if spreadsheet is None:
        spreadsheet = client.open_by_key(spreadsheet_id)
        _spreadsheet_cache[cache_key] = spreadsheet
    return spreadsheet


@_guard_sheet_permission
def _get_worksheet(
    spreadsheet: gspread.Spreadsheet,
    credentials_path: str,
    spreadsheet_id: str,
    sheet_name: str,
) -> gspread.Worksheet:
    """Return a cached ``Worksheet`` handle, or raise ``WorksheetNotFound``.

    In gspread, ``Spreadsheet.worksheet()`` fetches the spreadsheet metadata
    (one API read) every call, so caching the handle avoids a read per lookup.
    """
    cache_key = (credentials_path, spreadsheet_id, sheet_name)
    worksheet = _worksheet_cache.get(cache_key)
    if worksheet is None:
        worksheet = spreadsheet.worksheet(sheet_name)
        _worksheet_cache[cache_key] = worksheet
    return worksheet


@_guard_sheet_permission
def _ensure_rejected_headers(
    spreadsheet: gspread.Spreadsheet,
    credentials_path: str,
    spreadsheet_id: str,
    expected_headers: list[str],
) -> gspread.Worksheet:
    """Ensure the Rejected sheet exists with the expected header row.

    The header row is verified (and corrected if needed) at most once per
    ``(credentials_path, spreadsheet_id, expected_headers)`` combination, then
    recorded so later calls skip the read entirely.

    Returns the Rejected worksheet with its header row matching
    ``expected_headers``.
    """
    cache_key = (credentials_path, spreadsheet_id)
    worksheet_key = (credentials_path, spreadsheet_id, "Rejected")
    worksheet = _worksheet_cache.get(worksheet_key)
    if _rejected_verified_headers.get(cache_key) == expected_headers and worksheet is not None:
        return worksheet

    try:
        worksheet = _get_worksheet(spreadsheet, credentials_path, spreadsheet_id, "Rejected")
    except gspread.exceptions.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title="Rejected", rows=1000, cols=len(expected_headers))
        worksheet.append_row(expected_headers)
        _worksheet_cache[worksheet_key] = worksheet
    else:
        # The existing tab's grid may be narrower than the required schema
        # (e.g. it was created before more columns were configured).  add_cols()
        # only adds empty columns; existing data is never modified or deleted.
        if worksheet.col_count < len(expected_headers):
            worksheet.add_cols(len(expected_headers) - worksheet.col_count)
        existing = worksheet.get_all_values()
        if not existing:
            worksheet.append_row(expected_headers)
        elif existing[0] != expected_headers:
            # Replace header row with the expected schema
            for i, h in enumerate(expected_headers):
                worksheet.update_cell(1, i + 1, h)
            # Clear any stale header cells beyond the expected schema
            for i in range(len(expected_headers), len(existing[0])):
                worksheet.update_cell(1, i + 1, "")
    _rejected_verified_headers[cache_key] = expected_headers
    return worksheet


@_guard_sheet_permission
def write_results_to_sheet(
    credentials_path: str,
    spreadsheet_id: str,
    results: list[dict[str, Any]],
    sheet_name: str = "Sheet1",
) -> None:
    """Write business results to a Google Sheet.

    Parameters
    ----------
    credentials_path:
        Path to the service account JSON key file.
    spreadsheet_id:
        The Google Sheets document ID (found in the spreadsheet URL).
    results:
        List of dicts with keys like business_name, rating, website, email.
    sheet_name:
        Name of the worksheet tab to write to.

    Raises
    ------
    gspread.exceptions.SpreadsheetNotFound
        If the spreadsheet ID does not exist or the service account lacks access.
    gspread.exceptions.APIError
        On API-level errors.
    """
    if not results:
        logging.warning("No results to write to Google Sheets.")
        return

    client = _get_gspread_client(credentials_path)

    try:
        spreadsheet = _get_spreadsheet(client, credentials_path, spreadsheet_id)
    except gspread.exceptions.SpreadsheetNotFound as exc:
        logging.error("Spreadsheet not found: %s", spreadsheet_id)
        raise

    # Find or create the target worksheet
    try:
        worksheet = _get_worksheet(spreadsheet, credentials_path, spreadsheet_id, sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        worksheet = spreadsheet.add_worksheet(title=sheet_name, rows=1000, cols=20)
        _worksheet_cache[(credentials_path, spreadsheet_id, sheet_name)] = worksheet

    # Build the data grid from dict keys, converting lists to comma-separated strings
    headers = list(results[0].keys())
    rows: list[list[str]] = [headers]
    for item in results:
        rows.append([_cell_value(item.get(h)) for h in headers])

    worksheet.clear()
    worksheet.update("A1", rows)


def _cell_value(value: object) -> str:
    """Convert a value to a string suitable for a spreadsheet cell.

    Lists are joined with ', ' to prevent iterating over characters.
    Everything else becomes str(value) or empty string.
    """
    if isinstance(value, list):
        return ", ".join(str(v) for v in value)
    return str(value) if value else ""


def escape_sheet_value(value: str) -> str:
    """Neutralize a leading formula character so Sheets stores it as text.

    Apps Script writes cells with USER_ENTERED semantics, so a value beginning
    with '=', '+', '-', or '@' is parsed as a formula and can render as
    #ERROR!. Prefixing a single apostrophe forces Google Sheets to treat it as
    literal text (the apostrophe is not shown in the cell).
    """
    if value and value[0] in "=+-@":
        return "'" + value
    return value


def send_result_to_sheet(
    webhook_url: str,
    headers: list[str],
    values: dict[str, str],
    timeout: int = 30,
    extra_payload: dict[str, object] | None = None,
) -> dict[str, object]:
    """Post a single row of data to a Google Sheet via an Apps Script Web App URL.

    Parameters
    ----------
    webhook_url:
        The Apps Script Web App URL (from Deploy > Web app).
    headers:
        Ordered list of column header names.
    values:
        Dictionary mapping each column header to its string value.
    timeout:
        Request timeout in seconds.
    extra_payload:
        Optional additional fields merged into the JSON payload
        (e.g. ``{"extra_key": "extra_value"}``).  The function itself is agnostic
        to the content — it is forwarded verbatim to the webhook.

    Returns
    -------
    dict
        The parsed JSON response from the webhook.

    Raises
    ------
    requests.exceptions.RequestException
        On network or HTTP errors.
    """
    payload: dict[str, object] = {
        "headers": headers,
        # Escape every cell value so a leading = + - @ is written as text.
        "values": {header: escape_sheet_value(value) for header, value in values.items()},
    }
    if extra_payload:
        payload.update(extra_payload)
    response = requests.post(webhook_url, json=payload, timeout=timeout)
    response.raise_for_status()
    return dict(response.json())


@_guard_sheet_permission
def download_processed_cache(
    credentials_path: str,
    spreadsheet_id: str,
) -> tuple[set[str], set[str]]:
    """Load processed business names and websites from Accepted + Rejected sheets.

    Reads the *Accepted* (falling back to *Sheet1*) and *Rejected* sheets from
    the given spreadsheet and returns dedup sets used to skip already-processed
    businesses on subsequent runs.

    If the *Rejected* sheet does not exist it is created with fixed headers so the
    first reject write has a header row.

    Parameters
    ----------
    credentials_path:
        Path to the service account JSON key file.
    spreadsheet_id:
        The Google Sheets document ID.

    Returns
    -------
    tuple[set[str], set[str]]
        ``(seen_names, seen_websites)`` — both lowercase, stripped.
        Websites are **not** normalized here; the caller normalizes via
        ``_normalize_website()``.
    """
    client = _get_gspread_client(credentials_path)
    spreadsheet = _get_spreadsheet(client, credentials_path, spreadsheet_id)

    seen_names: set[str] = set()
    seen_websites: set[str] = set()

    # --- Read Accepted sheet (try "Accepted", fall back to "Sheet1") ---
    accepted_sheet_name = "Accepted"
    try:
        leads_ws = _get_worksheet(spreadsheet, credentials_path, spreadsheet_id, accepted_sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        accepted_sheet_name = "Sheet1"
        try:
            leads_ws = _get_worksheet(spreadsheet, credentials_path, spreadsheet_id, accepted_sheet_name)
        except gspread.exceptions.WorksheetNotFound:
            leads_ws = None

    if leads_ws is not None:
        leads_rows = leads_ws.get_all_values()
        if leads_rows:
            header_row = [h.strip().lower() for h in leads_rows[0]]
            # Try header-name matching; fall back to position-based (col 0, col 1)
            name_col = -1
            for candidate in ("company name", "business name"):
                try:
                    name_col = header_row.index(candidate)
                    break
                except ValueError:
                    continue
            if name_col < 0 and len(header_row) >= 1:
                name_col = 0  # fallback: first column

            website_col = -1
            for candidate in ("website", "website url", "web", "site"):
                try:
                    website_col = header_row.index(candidate)
                    break
                except ValueError:
                    continue
            if website_col < 0 and len(header_row) >= 2:
                website_col = 1  # fallback: second column

            for row in leads_rows[1:]:
                if name_col >= 0 and name_col < len(row):
                    name = row[name_col].strip().lower()
                    if name:
                        seen_names.add(name)
                if website_col >= 0 and website_col < len(row):
                    site = row[website_col].strip().lower()
                    if site:
                        seen_websites.add(site)
    # --- Read Rejected sheet ---
    try:
        rejected_ws = _get_worksheet(spreadsheet, credentials_path, spreadsheet_id, "Rejected")
        rejected_rows = rejected_ws.get_all_values()
        for row in rejected_rows[1:]:  # skip header
            if len(row) >= 2:
                name = row[0].strip().lower() if row[0] else ""
                site = row[1].strip().lower() if row[1] else ""
                if name:
                    seen_names.add(name)
                if site:
                    seen_websites.add(site)
    except gspread.exceptions.WorksheetNotFound:
        pass  # Rejected sheet may not exist yet; append_rejected() will create it

    return seen_names, seen_websites


@_guard_sheet_permission
def append_rejected(
    credentials_path: str,
    spreadsheet_id: str,
    business_name: str,
    website: str,
    search_location: str,
    reject_reason: str,
    columns: list[dict[str, str]] | None = None,
    field_values: dict[str, str] | None = None,
) -> None:
    """Append a rejected lead to the Rejected sheet.

    When *columns* and *field_values* are provided, the Rejected sheet mirrors
    the same column structure as the Accepted sheet with an additional
    *Reject Reason* column appended at the end.  This makes both tabs look
    alike for easy comparison.

    Parameters
    ----------
    credentials_path:
        Path to the service account JSON key file.
    spreadsheet_id:
        The Google Sheets document ID.
    business_name:
    website:
    search_location:
    reject_reason:
        Short human-readable reason (e.g. ``"Missing Required Field(s): email"``).
    columns:
        Same column config as used for the Accepted webhook payload.
    field_values:
        Same field-values dict as used for the Accepted webhook payload.
    """
    client = _get_gspread_client(credentials_path)
    spreadsheet = _get_spreadsheet(client, credentials_path, spreadsheet_id)

    if columns and field_values:
        # --- Rich row: same columns as Accepted + Reject Reason ---
        rich_headers = [str(col["header"]) for col in columns] + ["Reject Reason"]
        rich_row = [field_values.get(str(col["field"]), "") for col in columns] + [reject_reason]
        worksheet = _ensure_rejected_headers(spreadsheet, credentials_path, spreadsheet_id, rich_headers)
        worksheet.append_row(rich_row)
    else:
        # --- Legacy: minimal columns ---
        worksheet = _ensure_rejected_headers(
            spreadsheet,
            credentials_path,
            spreadsheet_id,
            ["Business Name", "Website", "Search Location", "Reject Reason", "Date Added"],
        )
        worksheet.append_row([
            business_name,
            website,
            search_location,
            reject_reason,
            datetime.now().isoformat(),
        ])


@_guard_sheet_permission
def append_rejected_rows(
    credentials_path: str,
    spreadsheet_id: str,
    expected_headers: list[str],
    rows: list[list[str]],
) -> None:
    """Append multiple rejected leads to the Rejected sheet in one request.

    Sends all ``rows`` in a single ``values.append`` write request (instead of
    one request per lead), so large batches stay within the Sheets API's
    write-quota per minute.  The header row and grid are ensured exactly as in
    ``append_rejected`` (via ``_ensure_rejected_headers``).

    Parameters
    ----------
    credentials_path:
        Path to the service account JSON key file.
    spreadsheet_id:
        The Google Sheets document ID.
    expected_headers:
        Header row the Rejected sheet must have (grid is expanded if needed).
    rows:
        Each entry is the values for one rejected lead, in the same order as
        ``expected_headers``.
    """
    if not rows:
        return
    client = _get_gspread_client(credentials_path)
    spreadsheet = _get_spreadsheet(client, credentials_path, spreadsheet_id)
    worksheet = _ensure_rejected_headers(spreadsheet, credentials_path, spreadsheet_id, expected_headers)
    worksheet.append_rows(rows)


@_guard_sheet_permission
def write_summary_sheet(
    credentials_path: str,
    spreadsheet_id: str,
    summary_data: list[dict[str, str]],
) -> None:
    """Create or overwrite a 'Summary' tab in the spreadsheet.

    Parameters
    ----------
    credentials_path:
        Path to the service account JSON key file.
    spreadsheet_id:
        The Google Sheets document ID.
    summary_data:
        List of dicts, each with ``Label`` and ``Value`` keys.
    """
    if not summary_data:
        return

    client = _get_gspread_client(credentials_path)
    spreadsheet = _get_spreadsheet(client, credentials_path, spreadsheet_id)

    # Remove existing Summary tab if present, then create a fresh one
    summary_key = (credentials_path, spreadsheet_id, "Summary")
    try:
        existing = _get_worksheet(spreadsheet, credentials_path, spreadsheet_id, "Summary")
        spreadsheet.del_worksheet(existing)
    except gspread.exceptions.WorksheetNotFound:
        pass
    # The recreated tab is a different object (its sheetId changes), so drop
    # any cached handle and cache the fresh one instead.
    _worksheet_cache.pop(summary_key, None)
    worksheet = spreadsheet.add_worksheet(title="Summary", rows=len(summary_data) + 5, cols=3)
    _worksheet_cache[summary_key] = worksheet

    headers = list(summary_data[0].keys())
    rows: list[list[str]] = [headers]
    for item in summary_data:
        rows.append([_cell_value(item.get(h)) for h in headers])

    worksheet.update("A1", rows)
    worksheet.format("A1:B1", {"textFormat": {"bold": True}})
