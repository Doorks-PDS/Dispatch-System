"""Normalize only explicit transaction fields in Atlas mail. Preserve the original for review."""

from email.utils import parseaddr
import re

from fastapi import HTTPException

from app.services import pds_bill_reading as bills, pds_inquiry_reading as mail
from app.services import sdc_paid_receipts as paid, sdc_spending
from app.services.mail_filing_review import layout, stop_requested

_DATE = re.compile(
    r"(?im)^[ \t]*(invoice date|date of issue|date issued|bill date|(?:payment )?due date|"
    r"purchase date|transaction date|receipt date|payment date|date of payment|paid on|date paid)"
    r"[ \t]*[:|]?[ \t]*(?:\n[ \t]*)?(" + paid.STAMP + r")\b"
)
_AMOUNT = r"((?:\d{1,3}(?:,\d{3})+|\d{1,10})(?:\.\d\d)?)(?![\w.,])"
_LABEL = r"[ \t]*[:|]?[ \t]*(?:\n[ \t]*)?"
_USD = r"(?:USD[ \t]*)?\$?[ \t]*" + _AMOUNT + r"(?:[ \t]*USD\b)?"
_PRICE = re.compile(
    r"(?im)^[ \t]*(total paid|total charged|amount paid|amount charged|paid amount|"
    r"paid(?=[ \t:|\n]*(?:USD|\$))|amount billed|charged today|grand total|invoice total|bill total|total|"
    r"amount due|balance due|total due|remaining balance)" + _LABEL + _USD
)
_REF = re.compile(
    r"(?im)^[ \t]*(?:your )?(receipt|transaction|payment)\s*(?:id|number|no\.?|#)"
    r"[ \t]*[:#|]?[ \t]*(?:\n[ \t]*)?(" + bills.TOKEN + r")(?![\w./-])"
)
_VENDOR = re.compile(r"(?im)^\s*(?:merchant|vendor|supplier|sold by|retailer)\s*:\s*([^\n|]+)")
_BUSY = re.compile(
    r"(?i)\b(?:amount billed|amount paid|total paid|transaction id|invoice total|receipt number|balance due|"
    r"amount due|payment date|transaction date|payment received|paid in full|date paid)\b"
)
_WRONG_COMPANY = re.compile(
    r"(?i)\b(?:bill(?:ed)? to|sold to|customer|purchaser|ad account(?: name)?|account name|"
    r"receipt for|for|belongs to|file (?:in|under))\s*[:\-]?\s*(?:priority door systems|PDS\b)|"
    r"(?im:^[ \t]*(?:PDS|Priority Door Systems) (?:bill|receipt|expense|invoice)\b)"
)
_RISK = re.compile(
    r"(?i)\b(?:pending (?:payment|charge)|payment (?:is |was )?(?:scheduled|pending|failed|declined|reversed)|"
    r"payment (?:could not be|not) processed|(?:charge|payment) (?:has been )?refunded|"
    r"chargeback|refund(?:ed)?|reversed|partially paid|partial payment|past due|payment plan|unauthori[sz]ed|"
    r"didn['’]t (?:make|recognize|authorize)|do not recognize|not (?:ours|mine)|"
    r"GBP|MXN|CAD|AUD|NZD|EUR|JPY|BRL|INR|ZAR|CHF|SGD|HKD|CNY)\b|[€£¥₹]"
)


def normalize(text):
    """Read date and currency cells without using the email's transmission date."""

    def stamp(match):
        name = match[1].casefold()
        value = paid.iso_date(match[2])
        if not value:
            return match[0]
        if name in ("date of issue", "date issued"):
            name = "Invoice date"
        if name in ("payment date", "date paid", "paid on", "date of payment"):
            name = "Transaction date"
        return name + ": " + value

    def price(match):
        label = match[1].lower()
        if label in ("total charged", "amount charged", "paid amount", "charged today"):
            label = "Amount paid"
        value = sdc_spending.money(match[2].replace(",", ""))
        return label + ": $" + str(value) if value is not None else match[0]

    text = layout(text)
    text = re.sub(r"(?im)^[ \t]*(merchant|retailer|supplier|vendor|sold by)[ \t]*\n(?=[^\n]+)", r"\1: ", text)
    text = re.sub(
        r"(?im)^[ \t]*(receipt|invoice|transaction|payment) (?:no\.?|id|number)[ \t]*[:|#]?[ \t]*(?=[A-Z0-9.-]*\d)",
        r"\1 number: ",
        text,
    )
    text = _DATE.sub(stamp, text)
    return _PRICE.sub(price, text)


def readable_body(subject, body, visible, sender, warnings):
    """Use a complete visible HTML receipt over a plain-text placeholder, never over conflicting evidence."""
    if not visible.strip() or visible.strip() == body.strip() or not _BUSY.search(visible):
        return body
    if not body.strip():
        return visible
    plain = normalize(body)
    html = normalize(visible)

    def values(text):
        refs = {(k.casefold(), v.casefold()) for k, v in _REF.findall(text)}
        tags = {(k.casefold(), v) for k, v in _PRICE.findall(text)}
        dates = {(k.casefold(), v) for k, v in _DATE.findall(text)}
        return refs | tags | dates

    a, b = values(plain), values(html)

    def contradictory(one, two):
        labels = {k for k, _ in two}
        return any(k in labels and (k, v) not in two for k, v in one)

    if contradictory(a, b) or contradictory(b, a):
        warnings.append("Plain text and HTML disagree. Check the original payment details.")
        return body
    if not (a < b or not a and _BUSY.search(html) and not _BUSY.search(plain)):
        return body
    # Do not lose an instruction, a forwarding identity or money printed only in the plain copy.
    from app.services.sdc_purchase_mail import needs_review

    origin, _, cover = mail.forward(subject, body, sender)
    online, _, _ = mail.forward(subject, visible, sender)
    if (
        (
            origin.get("original_sender")
            and parseaddr(origin.get("original_sender") or "")[1].casefold()
            != parseaddr(online.get("original_sender") or "")[1].casefold()
        )
        or needs_review(body)
        or _WRONG_COMPANY.search(body)
        or _RISK.search(body)
        or not set(re.findall(r"\$[ \t]*[\d,.]+", plain)).issubset(re.findall(r"\$[ \t]*[\d,.]+", html))
        or cover.strip()
        and cover.strip() not in visible
        and not re.fullmatch(
            r"(?i)(?:open|view|read) (?:this )?(?:email|message) in (?:a |your )?browser[.!]?", cover.strip()
        )
    ):
        return body
    return visible


def original_sender(email):
    """Only restore a provider display name for the same single mailbox."""
    actual = email.get("from") or ""
    headers = email.get("headers")
    printed = headers.get("from") if isinstance(headers, dict) else ""
    if (
        isinstance(printed, str)
        and printed
        and "@" in actual
        and not parseaddr(actual)[0]
        and not re.search(r"[\r\n]", printed)
        and len(printed) <= 320
        and mail.mailbox(printed)[1].casefold() == actual.strip().casefold()
    ):
        return printed
    return actual


def verify(kind, subject, body, sender, attachment, fields):
    """Require agreement among totals, references and dates before writing to SDC."""
    forward, original, cover = mail.forward(subject, body, sender)
    text = "\n".join((subject, original or body, attachment))
    if _RISK.search(text) or stop_requested(text):
        raise HTTPException(422, "Check the payment, adjustment or currency on the original document.")
    if (
        original
        and cover
        and (_PRICE.search(cover) or _REF.search(cover) or _DATE.search(cover) or _VENDOR.search(cover))
    ):
        raise HTTPException(422, "Check the forwarding note against the original purchase.")
    if kind == "Expense receipt":
        dates = {
            paid.iso_date(v)
            for k, v in _DATE.findall(text)
            if k.casefold() in {"receipt date", "purchase date", "transaction date"}
        }
        by_label = {}
        for key, ref in _REF.findall(text):
            by_label.setdefault(key.casefold(), set()).add(ref.casefold())
        if (
            len(dates) > 1
            or dates
            and fields["date"] not in dates
            or any(len(v) > 1 for v in by_label.values())
        ):
            raise HTTPException(422, "Compare the receipt dates and transaction references.")
        if re.search(r"\b(?:unpaid|not paid|declined|failed)\b", text, re.I):
            raise HTTPException(422, "Check payment status before recording the receipt.")
    total = sdc_spending.money(fields["amount"])
    for label, value in _PRICE.findall(text):
        balance = label.lower() in ("balance due", "amount due", "total due", "remaining balance")
        expected = 0 if balance and kind == "Expense receipt" else total
        if sdc_spending.money(value.replace(",", "")) != expected:
            raise HTTPException(422, "Compare the labeled totals, payment and balance on this document.")


def wrong_company(text):
    return bool(_WRONG_COMPANY.search(text))


def paired(texts, fields):
    """Two documents qualify together only for an explicitly paid invoice with the same receipt."""
    if len(texts) != 2 or not fields.get("reference") or not fields.get("amount"):
        return False
    docs = [normalize(t) for t in texts]
    invoice = [bills.fields(d)[0].get("bill_number") for d in docs]
    if not all(invoice) or invoice[0].casefold() != invoice[1].casefold():
        return False
    merchant = paid.merchant_key(fields.get("vendor"))
    if not merchant or any(
        {paid.merchant_key(name) for name in _VENDOR.findall(d)} != {merchant} for d in docs
    ):
        return False
    if any(bills.fields(d)[1] for d in docs):
        return False
    total = sdc_spending.money(fields["amount"])

    def subtotal(d):
        return {
            sdc_spending.money(v.replace(",", ""))
            for k, v in _PRICE.findall(d)
            if k.lower() not in ("balance due", "amount due", "total due", "remaining balance")
        }

    if not total or any(subtotal(d) != {total} for d in docs):
        return False
    if not any(any(r.casefold() == fields["reference"].casefold() for _, r in _REF.findall(d)) for d in docs):
        return False
    return all(re.search(r"(?i)\b(?:paid in full|total paid|amount paid)\b", d) for d in docs)
