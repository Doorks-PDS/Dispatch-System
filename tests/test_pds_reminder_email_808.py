"""Reminder presentation uses only the same data the office reviewed."""
import re
from html import escape
from html.parser import HTMLParser

import pytest

from app.services.pds_inquiry_reading import REMINDER_REPLY
from app.services.pds_invoice_tracker import reminder_copy, reminder_html
from app.services.pds_mail_signature import signed_text


PAY = "https://connect.intuit.com/portal/app/CommerceNetwork/view/sample_42?x=1&y=two"


def invoice(**fields):
    return dict(dict(number="JS00042", qb_number="1042", due="2028-02-29", balance="1234.50",
                     due_in=-2, days_left=0, status="Past due", payment_url=PAY), **fields)


class Content(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.words, self.links = [], []
        self.feed(markup)

    def handle_data(self, data):
        self.words.extend(data.split())

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs)["href"])


@pytest.mark.parametrize("desktop", [True, False])
@pytest.mark.parametrize(("offset", "status", "subject", "label"), [
    (14, "Open", "Payment reminder", "Due in 14 days"),
    (1, "Open", "Payment reminder", "Due tomorrow"),
    (0, "Due today", "Due today", "Payment due today"),
    (-1, "Past due", "Past due", "1 day late"),
    (-2, "Past due", "Past due", "2 days late"),
    (-14, "Past due", "Past due", "14 days late"),
    (-155, "Past due", "Past due", "155 days late"),
])
def test_both_formats_and_reply_routing(desktop, offset, status, subject, label):
    row = invoice(number="QB-internal" if desktop else "JS00042", desktop=desktop,
                  status=status, due_in=offset, days_left=999)
    title, body = reminder_copy(row)
    html = reminder_html(row)
    assert title.startswith(subject + " · ") and REMINDER_REPLY.fullmatch("Re: " + title)[1] == "1042"
    assert "QB-internal" not in title + body + html
    assert ("attached" in body) is (not desktop)
    assert ("JS00042" in body) is (not desktop)
    for part in (label, "$1,234.50", "February 29, 2028", "1042"):
        assert part in body and escape(part) in html
    assert ("#b42318" in html) is (offset < 0)
    assert ("friendly reminder" in body) is (offset > 0)
    assert ("arrange payment today" in body) is (offset < 0)
    assert "999" not in body and "999" not in html
    assert "Already sent payment?" in body and "Already sent payment?" in html
    parsed = Content(html)
    assert parsed.links == [PAY]
    assert parsed.words == body.replace(": " + PAY, "").split()
    assert reminder_html(row, signed_text(body)) == html


@pytest.mark.parametrize("url", [
    None, "", "http://connect.intuit.com/portal/app/CommerceNetwork/view/sample",
    "https://shop.example.test/view/sample", "https://connect.intuit.com.example.test/pay",
    PAY + '" onclick="run()', PAY + "\n", PAY + "#redirect", "javascript:alert(1)", ["url"]
])
def test_only_verified_intuit_invoice_links(url):
    row = invoice(payment_url=url)
    body = reminder_copy(row)[1]
    html = reminder_html(row)
    assert "contact our office" in body and "contact our office" in html
    assert not Content(html).links and "https://" not in html + body and "javascript:" not in html + body


@pytest.mark.parametrize("fields", [
    dict(status="Refresh balance"), dict(status="Awaiting sync"), dict(balance="0.00"),
    dict(balance=None), dict(balance="unavailable"), dict(balance="-15.40"), dict(balance="NaN"),
    dict(balance="Infinity"), dict(balance="0.001"), dict(balance="9e9999999"),
    dict(closed=True), dict(office_paid=True), dict(sync_review=True),
])
def test_no_stale_balance_link_or_demand(fields):
    row = invoice(**fields)
    subject, body = reminder_copy(row)
    html = reminder_html(row)
    assert subject.startswith("Payment reminder")
    assert not Content(html).links
    for part in ("$", PAY, "late", "today", "Past due", "arrange payment"):
        assert part not in body + html


@pytest.mark.parametrize("fields", [
    dict(due=""), dict(due="2027-02-29"), dict(due_in=None), dict(due_in=False), dict(due_in="2"),
])
def test_missing_timing_never_invents_urgency(fields):
    row = invoice(**fields)
    title, body = reminder_copy(row)
    assert title.startswith("Payment reminder") and "late" not in body and "today" not in body
    assert "#b42318" not in reminder_html(row)


def test_html_preserves_edits_and_does_not_reinsert_removed_payment_link():
    row = invoice(qb_number="A<&>\r\n123")
    subject, body = reminder_copy(row)
    assert "\r" not in subject and "\n" not in subject
    edited = body.replace("Hello,", "Hello <AP> & team,").replace("Pay this invoice online: " + PAY, "Reply with questions.")
    html = reminder_html(row, edited)
    assert "Hello &lt;AP&gt; &amp; team," in html and "A&lt;&amp;&gt; 123" in html
    assert html.count("Priority Door Systems") == 1 and "#b42318" in html
    assert not Content(html).links and PAY not in html
    assert Content(html).words == edited.split()
    personal = "Hello <AP>,\n\nPlease call our office.\n\nThanks,\nSample user"
    custom = reminder_html(row, personal)
    assert Content(custom).words == personal.split() and "$" not in custom and not Content(custom).links


@pytest.mark.parametrize("desktop", [True, False])
@pytest.mark.parametrize("days,label", [(-14, "14 days late"), (0, "Payment due today"), (2, "Due in 2 days")])
def test_reminder_readable_without_styles_and_in_flattened_inbox_preview(desktop, days, label):
    row = invoice(desktop=desktop, balance="400", due_in=days)
    text = reminder_copy(row)[1]
    assert label + "\nBalance due $400.00\n" in text
    for html in (reminder_html(row), reminder_html(row, text.replace("Hello,", "Good morning,"))):
        assert label + "</strong> <br>" in html
        preview = " ".join(re.sub("<[^>]*>", "", html).split())
        assert label + " Balance due $400.00 " in preview
