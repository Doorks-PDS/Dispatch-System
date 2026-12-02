"""Account roles and the PDS purchasing extension to field-lead permissions."""
ACCOUNT_ROLES = ("office_admin", "office", "hybrid", "lead", "tech")
FIELD_ROLES = frozenset(("tech", "lead", "hybrid"))


def effective_role(account_role):
    """Existing lead checks also apply to a hybrid, including field-only restrictions."""
    return "lead" if account_role == "hybrid" else account_role


def is_hybrid(request):
    user = getattr(request.state, "auth_user", None) or {}
    return isinstance(user, dict) and user.get("role") == "hybrid" and getattr(request.state, "auth_role", None) in {"hybrid", "lead"}


def may_purchase(request, platform):
    return getattr(request.state, "auth_role", None) in {"office", "office_admin"} or (platform == "pds" and is_hybrid(request))
