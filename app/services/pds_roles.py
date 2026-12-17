"""Account roles, financial access and safe field descriptions."""
import re

ACCOUNT_ROLES = ("office_admin", "office", "hybrid", "lead", "tech")
FIELD_ROLES = frozenset(("tech", "lead", "hybrid"))
OFFICE_ROLES = frozenset(("office", "office_admin"))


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
    """Existing lead checks also apply to a hybrid, including field-only restrictions."""
    return "lead" if account_role == "hybrid" else account_role


def is_hybrid(request):
    user = getattr(request.state, "auth_user", None) or {}
    return isinstance(user, dict) and user.get("role") == "hybrid" and getattr(request.state, "auth_role", None) in {"hybrid", "lead"}


def may_purchase(request, platform):
    return can_view_prices(request)


def require_job_author(role):
    from fastapi import HTTPException
    if role not in {"office_admin", "office", "lead", "hybrid"}:
        raise HTTPException(403, "A lead, hybrid or office account is required to create a job.")
