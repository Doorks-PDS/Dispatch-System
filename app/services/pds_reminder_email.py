"""Render the same reviewed reminder for plain-text and HTML email clients."""
from datetime import date
from decimal import Decimal, InvalidOperation
from html import escape

from app.services.pds_mail_signature import SIGN_OFF

# Inline colors work in mail clients without stylesheet support.
OPEN = ("#11564f", "#eef8f5")
TODAY = ("#92400e", "#fff6e7")
LATE = ("#b42318", "#fff1ef")


def _balance(row):
    if (row.get("status") not in {"Open", "Due today", "Past due"} or
            row.get("closed") or row.get("office_paid") or row.get("sync_review")):
        return ""
    try:
        balance = Decimal(str(row.get("balance"))).quantize(Decimal("0.01"))
    except InvalidOperation:
        return ""
    if not balance.is_finite() or balance <= 0:
        return ""
    return f"${balance:,.2f}"


def _payment_url(row, balance):
    # Only use the invoice-specific URL supplied by the verified receivables row.
    from app.services.pds_desktop_masters import INVOICE_PAY_URL
    link = row.get("payment_url")
    if balance and isinstance(link, str) and INVOICE_PAY_URL.fullmatch(link):
        return link
    return ""


def _facts(row):
    number = " ".join(str(row["number"]).split())
    quickbooks = " ".join(str(row["qb_number"]).split())
    reference = f"QuickBooks invoice #{quickbooks}" if row.get("desktop") else f"PDS invoice {number} (QuickBooks #{quickbooks})"
    # The reply classifier recognizes these exact subject formats. Never show a QB-… internal key.
    suffix = reference if row.get("desktop") else f"{number} · QuickBooks #{quickbooks}"
    balance = _balance(row)
    url = _payment_url(row, balance)
    try:
        day = date.fromisoformat(str(row.get("due")))
        due = f"{day:%B} {day.day}, {day.year}"
    except ValueError:
        due = ""
    # Both tracker paths compute due_in against the Pacific business day. days_left is
    # the time until the next reminder and must never be used to calculate lateness.
    days = row.get("due_in")
    topic, colors = "Payment reminder", OPEN
    title = "Invoice balance" if balance else "Invoice reminder"
    intro = f"We’re following up on {reference}."
    note = "Due date • " + due if due else ""
    request = ""
    if due and balance and type(days) is int:
        if days < 0:
            topic, colors = "Past due", LATE
            title = f"{-days} {'day' if days == -1 else 'days'} late"
            note = f"Payment was due on {due}."
            request = "Please arrange payment today or reply with the date we can expect it."
        elif days == 0:
            topic, colors = "Due today", TODAY
            title = "Payment due today"
            note = due
            request = "Please send payment today. If you have any questions, we’re happy to help."
        else:
            title = "Due tomorrow" if days == 1 else f"Due in {days} days"
            intro = f"Here’s a friendly reminder about {reference}."
            note = f"Payment is due on {due}."
    summary = "\n".join(part for part in (title, "Balance due " + balance if balance else "", note) if part)
    payment = ("Pay this invoice online: " + url if url else
               "For payment options, please reply to this email or contact our office.")
    parts = ["Hello,", intro, summary, request,
             "" if row.get("desktop") else "A copy of the invoice is attached.",
             payment, "Already sent payment? Please reply with the payment date or reference so we can match it.",
             SIGN_OFF]
    return f"{topic} · {suffix}", "\n\n".join(filter(None, parts)), summary, colors, payment, url


def reminder_copy(row):
    subject, text, *_ = _facts(row)
    return subject, text


def reminder_html(row, text=None):
    """Style only intact sections. Preserve edited text and personal sign-offs verbatim."""
    _, generated, summary, (ink, tint), payment, url = _facts(row)
    body = (generated if text is None else text).replace("\r\n", "\n").replace("\r", "\n")
    blocks = []
    for part in body.split("\n\n"):
        safe = escape(part).replace("\n", "<br>")
        if part == summary:
            title, *detail = summary.splitlines()
            lines = [f'<strong style="display:block;font-size:25px;line-height:1.25;color:{ink}">{escape(title)}</strong>']
            for line in detail:
                if line.startswith("Balance due "):
                    lines.append(f'<strong style="display:block;margin-top:5px;font-size:22px;color:{ink}">{escape(line)}</strong>')
                else:
                    lines.append(f'<div style="margin-top:6px">{escape(line)}</div>')
            blocks.append(f'<div style="padding:16px 18px;margin:0 0 18px;background:{tint};border-left:5px solid {ink}">'
                          + "".join(lines) + "</div>")
        elif url and part == payment:
            blocks.append(f'<p style="margin:0 0 20px"><a href="{escape(url, quote=True)}" '
                          f'style="display:inline-block;padding:12px 20px;background:{ink};color:#fff;'
                          'font-weight:bold;text-decoration:underline;border-radius:6px">Pay this invoice online</a></p>')
        else:
            blocks.append(f'<p style="margin:0 0 16px">{safe}</p>')
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
            '<body style="margin:0;padding:12px;background:#f3f6f6">'
            '<div style="max-width:540px;margin:0 auto;background:#fff;padding:24px 20px;'
            'border:1px solid #d9e3e3;border-radius:10px;color:#19363a;overflow-wrap:anywhere;'
            'font:16px/1.5 Arial,Helvetica,sans-serif">'
            + "".join(blocks) + '</div></body></html>')
