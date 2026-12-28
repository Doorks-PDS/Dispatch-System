"""Classify PDS invoice correspondence without changing the signed mail snapshot."""

PO_UPDATE_NOTE = "Please update the purchase order for the attached document and send us the revised PO."
INVOICE_COPY_NOTE = "A copy of the requested invoice is attached for your records."


def is_invoice_copy(snap: object) -> bool:
    """A PO request or courtesy copy is correspondence, not a billing submission."""
    return (
        isinstance(snap, dict)
        and snap.get("kind") == "invoice"
        and snap.get("service_note") in (PO_UPDATE_NOTE, INVOICE_COPY_NOTE)
    )
