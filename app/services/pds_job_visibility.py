"""Project calendar and imported job records for a field reader, never changing storage."""
from functools import lru_cache
from pathlib import Path
import json
import re

from app.services.pds_roles import can_view_prices, scope_text


# Current jobs and imported legacy records use snake case, camel case and
# QuickBooks column labels. Keep quantities, hours, and document identifiers.
_MONEY = re.compile(
    r"(?:prices?|pricing|costs?|tax(?:es|able)?|subtotal|totals?|amounts?|"
    r"rates?|balances?|payments?|discounts?|profit|revenue|margin|markup|"
    r"charges?|fees?|freight|commission|deposit|paid|unpaid|due|dollars?|"
    r"currency|extended|cents|msrp|value|net|gross|sale|sell|retail|wholesale)"
)
_PRIVATE = {
    "raw", "payload", "snapshot", "raw_payload", "extracted", "extracted_json",
    "pdf", "html", "file", "files", "attachment", "filename", "path",
    "file_path", "file_url", "download_url", "pdf_url", "document_url", "preview_url",
    "document_json", "line_items_json", "original_filename", "data_url", "base64",
}
_MEDIA = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".mov", ".mp4", ".m4v", ".webm"}
_FINANCIAL_FILE = re.compile(
    r"estimate|proposal|quote|invoice|purchase[ _.-]*order|price|cost|receipt|"
    r"bill|payment|statement|finance|pricing|subtotal|tax|[$€£]|"
    r"(?:^|[^a-z])(?:po|p\.o\.|inv|est|qb|re|js)(?:[^a-z]|$)", re.I)
_MEDIA_FIELDS = {"attachment_id", "filename", "name", "bytes", "created_at", "sha256", "upload_key"}


@lru_cache(maxsize=1024)
def _key(name):
    words = re.sub(r"([a-z])([A-Z])", r"\1_\2", str(name))
    return re.sub(r"[^a-z0-9]+", "_", words.casefold()).strip("_")


@lru_cache(maxsize=1024)
def _private(key):
    if key in {"total_hours", "total_quantity", "total_qty", "due_date", "paid_as_of", "payment_status"}:
        return False
    return (key in _PRIVATE or key.startswith("raw_")
            or key.endswith(("_json", "_payload", "_snapshot", "_pdf", "_html"))
            or any(_MONEY.fullmatch(token) for token in key.split("_"))
            or key.endswith(("cost", "costs", "total", "tax", "amount", "price", "value", "markup", "unitrate")))


def field_media(entry):
    """Only ordinary photos and videos may be linked or opened in field views."""
    if isinstance(entry, str):
        name = entry
    elif isinstance(entry, dict):
        if any(_private(_key(k)) for k in entry if k not in _MEDIA_FIELDS and k != "path"):
            return False
        if any(_FINANCIAL_FILE.search(str(v)) for k, v in entry.items() if k not in {"path", "sha256", "upload_key", "attachment_id"}):
            return False
        name = entry.get("filename") or entry.get("name")
    else:
        return False
    return (isinstance(name, str) and Path(name).name == name and "\\" not in name
            and Path(name).suffix.lower() in _MEDIA and not _FINANCIAL_FILE.search(name))


def visible_attachments(request, entries):
    if can_view_prices(request):
        return entries
    return _field_attachments(entries)


def _field_attachments(entries):
    return [{k: v for k, v in item.items() if k in _MEDIA_FIELDS} if isinstance(item, dict) else item
            for item in entries or [] if field_media(item)]


def _field_view(value, key=""):
    if isinstance(value, dict):
        safe = {}
        for original, child in value.items():
            name = _key(original)
            if name in {"attachments", "photos", "job_attachments", "completion_attachments"}:
                safe[original] = _field_attachments(child) if isinstance(child, list) else []
            elif name == "slips" and isinstance(child, list):
                safe[original] = [dict(date=item.get("date"), restricted=True) for item in child if isinstance(item, dict)]
            elif name in {"labor", "materials", "shipping", "fuel", "trip"} and isinstance(child, (int, float)):
                continue
            elif not _private(name):
                safe[original] = _field_view(child, name)
        return safe
    if isinstance(value, (tuple, list)):
        return type(value)(_field_view(child, key) for child in value)
    if isinstance(value, str):
        # Older imports serialized line items into a text column. Never echo
        # unparsed JSON through a description or another scalar field.
        if re.match(r'^\s*(?:\{|\[\s*[{"])', value):
            if key not in {"items", "line_items", "qb_documents", "parts_order"}:
                return ""
            try:
                parsed = json.loads(value)
                return json.dumps(_field_view(parsed), ensure_ascii=False)
            except (ValueError, RecursionError):
                return ""
        if key in {"qty", "quantity", "hours", "total_quantity", "total_qty", "total_hours"}:
            return value if re.fullmatch(r"\d+(?:\.\d+)?", value.strip()) else scope_text(value)
        if (key.endswith(("_id", "_ids", "_at", "_date", "_hours", "_email", "_phone"))
                or key in {"id", "date", "phone", "email"}):
            return value
        if key == "url":
            return value if value.startswith("/calendar/jobs/") and "/attachments/" in value else ""
        return scope_text(value)
    return value


def visible_job(request, record):
    return record if can_view_prices(request) else _field_view(record)


def visible_jobs(request, rows):
    return rows if can_view_prices(request) else [_field_view(row) for row in rows]


def field_update(stored, changes):
    """A returned field projection cannot replace hidden text or attachments on save."""
    fields = dict(changes)
    for key, value in changes.items():
        original = stored.get(key)
        if isinstance(original, str) and value == scope_text(original):
            fields[key] = original
        if key == "parts_order" and isinstance(value, dict):
            previous = original if isinstance(original, dict) else {}
            fields[key] = {**previous, **field_update(previous, {k:v for k,v in value.items() if not _private(_key(k))})}
    if isinstance(fields.get("completion_forms"), list):
        # The legacy edit/delete action sends *all* remaining forms. Reattach
        # the server-side metadata while the calendar transaction is held.
        old = [row for row in stored.get("completion_forms") or [] if isinstance(row, dict)]
        by_id = {row["id"]:row for row in old if row.get("id")}
        kept = set()
        forms = []
        for source in fields["completion_forms"]:
            row = {k:v for k,v in source.items() if k not in {"attachments", "completion_forms"} and not _private(_key(k))}
            original = by_id.get(row.get("id"))
            if original is None and not row.get("id"):
                original = next((f for f in old if not f.get("id") and _field_view(f) == source), None)
            if original is not None:
                kept.add(id(original))
                row = {**original, **field_update(original, row)}
            forms.append(row)
        if any(id(row) not in kept and any(not field_media(a) for a in row.get("attachments") or []) for row in old):
            raise ValueError("Contact the office to remove a form with restricted documents.")
        fields["completion_forms"] = forms
    return fields
