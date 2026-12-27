"""Account roles, financial access and safe field descriptions."""
import re

# Only these three roles can be issued. Accept field aliases on old records,
# in-flight forms and requests while workers roll to the new release.
ACCOUNT_ROLES = ("office_admin", "office", "tech")
LEGACY_FIELD = frozenset(("lead", "hybrid", "lead tech", "lead technician", "technician"))
FIELD_ROLES = frozenset(("tech", "lead", "hybrid"))
OFFICE_ROLES = frozenset(("office", "office_admin"))
STAFF_ROLES = OFFICE_ROLES | FIELD_ROLES


def can_view_prices(request, role=None):
    """A signed-in field role wins over an optional authenticated key role."""
    state = getattr(request, "state", None)
    effective = getattr(state, "auth_role", None) or role
    user = getattr(state, "auth_user", None)
    account = user.get("role") if isinstance(user, dict) else None
    return effective in OFFICE_ROLES and (account is None or account in OFFICE_ROLES)


# Field projections only take structured quantities and descriptions. Also
# remove financial annotations typed directly into an otherwise useful scope.
_FINANCIAL = re.compile(
    r"(?i)(?:\b(?:unit[ _-]?)?(?:price|pricing|costs?|rates?|markup|margin|"
    r"profit|revenue|discount|freight charge|sales tax|tax(?:es)?|subtotal|"
    r"grand total|total|balance due|amount due|amount paid|payment terms|"
    r"billable|extended amount|labor charge|freight|fees?|charges?|msrp|list price|amount|"
    r"shipping cost|cogs|retail|wholesale|sell|paid|quoted|profit margin)\b"
    r"(?=\s*[:=$€£#\d-]|\s+(?:is|was|of|at|for)\b)"
    r"|(?:\b(?:USD|CAD|EUR|GBP)\b|[$€£])\s*[\d.,]+"
    r"|\b[\d,.]+\s*(?:%|dollars?\b|USD\b|each\b|ea\b|/hr\b|per hour\b)"
    r"|\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|\b\d+\.\d{2}\b(?!\s*(?:inches|mm|ft|[\"']))"
    r"|\s@\s*\d|(?:^|\s)(?:sale|buy|material|labor|parts)\s*[:=]\s*"
    r"(?!\d+(?:\.\d+)?\s*(?:x\b|hrs?\b|hours?\b|minutes?\b|pcs\b|pieces?\b))[\d$])")


def scope_text(value):
    """Remove pricing tails and price-only rows, retaining the remaining work."""
    if not isinstance(value, str) or re.match(r'^\s*(?:\{|\[\s*[{"])', value):
        return ""
    kept = []
    for raw in value.splitlines():
        line = raw.strip()
        price = _FINANCIAL.search(line)
        if price:
            line = line[:price.start()].rstrip(" \t:;|,()@=-–—·•")
            if not re.search(r"[A-Za-z]", line) or re.fullmatch(
                    r"(?i)(?:sub[ -]?)?total|(?:unit )?(?:price|cost|amount|rate)|(?:sales )?tax|balance due", line):
                continue
        if line:
            kept.append(line)
    return "\n".join(kept)


def effective_role(account_role):
    """Map only field aliases. Never promote an unrecognized value."""
    if isinstance(account_role, str) and account_role.strip().casefold() in LEGACY_FIELD | {"tech"}:
        return "tech"
    return account_role


def migrate_field_roles(data):
    """Called under the directory lock. Preserve the prior label in the same
    atomic write, outside the public records. No credentials or profiles copied.
    A restored backup converts on its next read without replaying other edits.
    """
    changed = []
    for row in data["items"]:
        if not isinstance(row, dict):
            continue
        role = row.get("role")
        if role != "tech" and effective_role(role) == "tech":
            changed.append({"id": row.get("id"), "role": role})
            row["role"] = "tech"
    if changed:
        data.setdefault("field_role_history_813", []).extend(changed)
    return len(changed)


def former_crew_leads(data):
    """Crew mentoring is a scheduling preference, independent of app access."""
    return {str(row["id"]) for row in data.get("field_role_history_813", [])
            if row.get("id") and str(row.get("role")).strip().casefold()
            in {"lead", "hybrid", "lead tech", "lead technician"}}


def may_purchase(request, platform):
    return can_view_prices(request)


def require_job_author(role):
    from fastapi import HTTPException
    if role not in STAFF_ROLES:
        raise HTTPException(403, "A PDS staff account is required to create a job.")
