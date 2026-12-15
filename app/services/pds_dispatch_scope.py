"""Keep intake ticket descriptions short while retaining location and hardware details."""
import re


def concise_scope(text):
    if not text:
        return text
    # Deduplicate adjoining sentences only. Identical instructions under different
    # door headings can refer to separate openings and must remain separate.
    result = []
    for line in text.splitlines():
        sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z])", line.strip())
        kept = []
        for sentence in sentences:
            sentence=re.sub(r",\s*test (?:the )?door and ensure proper operation[.]$", ", then test operation.", sentence, flags=re.I)
            if kept and sentence.casefold() == kept[-1].casefold():
                continue
            if kept:
                primary = re.fullmatch(r"Replace (?:the )?(?:existing |old )?(door closer|closer|exit device|lockset) (on|at|for) (.+)\.", kept[-1], re.I)
                if primary:
                    part = r"(?:door )?closer" if "closer" in primary[1].lower() else re.escape(primary[1])
                    detail = re.fullmatch(r"(?:Furnish and install|Supply and install|Install) (one|a|an|1x) ([\w -]*?" + part + r")\.", sentence, re.I)
                    if detail:
                        kept[-1] = f"Replace the {primary[1]} {primary[2]} {primary[3]} with {detail[1]} {detail[2]}."
                        continue
                # Only remove an immediately repeated generic instruction for the
                # same hardware. A part number, qualification or location survives.
                remove = re.fullmatch(r"Remove (?:the )?(?:old|existing) (closer|door closer|exit device|lockset) and install (?:the )?new (?:unit|one)\.", sentence, re.I)
                if remove and re.match(r"Replace (?:the )?(?:old |existing )?(?:door )?" + re.escape(remove[1]) + r"\b", kept[-1], re.I):
                    continue
            kept.append(sentence)
        result.append(" ".join(kept))
    return "\n".join(result).strip()


def labeled_customer_order(text):
    """Read a labeled customer PO without guessing at an unlabeled table or email thread."""
    labels = {
        "customer": "customer", "billing customer": "customer", "issued by": "customer",
        "service address": "address", "jobsite": "address", "jobsite address": "address",
        "work requested": "job_notes", "scope of work": "job_notes", "work description": "job_notes",
        "po number": "po_number", "purchase order number": "po_number", "customer po": "po_number",
        "estimate number": "estimate_number", "estimate": "estimate_number",
        "site contact": "contact", "site phone": "phone", "reply email": "email",
        "priority": "priority", "nte": "nte", "site instructions": "instructions",
    }
    fields = {}
    saw_po = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        heading = re.fullmatch(r"(?:customer )?purchase order(?:\s*#\s*([\w-]+))?",line,re.I)
        if heading:
            if saw_po:
                return None
            saw_po = True
            if heading[1]:
                fields["po_number"] = heading[1]
            continue
        label, separator, value = line.partition(":")
        key = labels.get(label.strip().casefold())
        if not separator or not key or not value.strip():
            return None
        if key in fields and fields[key] != value.strip():
            return None
        fields[key] = value.strip()
    if not saw_po or not all(fields.get(key) for key in ("customer","address","po_number","job_notes")):
        return None
    if fields.get("estimate_number") and not re.fullmatch(r"RE\d{4,}",fields["estimate_number"],re.I):
        return None
    fields["job_notes"] = concise_scope(fields["job_notes"])
    facts = [f"{label}: {fields.pop(key)}" for key,label in (("priority","Priority"),("nte","NTE"),("instructions","Site instructions")) if key in fields]
    fields["office_notes"] = "\n".join(facts)
    return fields
