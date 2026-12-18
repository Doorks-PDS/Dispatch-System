"""Payment terms for new customer documents. Never infer terms for a historical PDF."""
DEFAULT = "Net 30"
# Older stores persisted the factory selection alongside the rates. New explicit
# settings (including a deliberate return to immediate payment) take precedence.
EXPLICIT = "_document_default_selected"


def configured(saved):
    terms = str(saved.get("default_terms") or "").strip()
    if terms.casefold() == "due on receipt" and not saved.get(EXPLICIT):
        return DEFAULT
    return terms or DEFAULT


def fallback(request, pricing=None):
    if pricing is None:
        store = getattr(request.app.state, "pricing_store", None)
        pricing = store.load() if store else {}
    return str(pricing.get("default_terms") or "").strip() or DEFAULT


def for_customer(request, job, *, pricing=None):
    """Preserve explicit account terms and never borrow from a lookalike."""
    crm = getattr(request.app.state, "crm_store", None)
    customers = crm.list_customers() if crm else []
    def norm(text):
        return " ".join(str(text or "").casefold().split())
    name = norm(job.get("customer") or job.get("customer_name"))
    if job.get("customer_id"):
        matches = [c for c in customers if c.get("id")==job["customer_id"]]
    else:
        matches = [c for c in customers if name and norm(c.get("company_name")) == name]
    if len(matches)==1 and not matches[0].get("deactivated_at") and matches[0].get("active") is not False:
        value = str(matches[0].get("payment_terms") or "").strip()
        if value:
            return value
    return fallback(request, pricing)
