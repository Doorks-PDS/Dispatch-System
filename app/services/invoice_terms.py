"""Calendar-day payment terms shared by invoices, Desktop and payment reminders."""
from datetime import date, timedelta
import re


def payment_days(terms):
    text = str(terms or '').strip().casefold()
    if text in {'due on receipt', 'upon receipt', 'due upon receipt', 'cod', 'c.o.d.'}:
        return 0
    match = re.fullmatch(r'net[\s-]*(\d{1,3})(?:\s+days)?', text)
    return int(match[1]) if match else None


def due_date(terms, basis):
    days = payment_days(terms)
    if days is None:
        return ''
    try:
        return (date.fromisoformat(str(basis)) + timedelta(days=days)).isoformat()
    except (ValueError, OverflowError):
        return ''


def display_date(value):
    day = date.fromisoformat(value)
    return f'{day:%B} {day.day}, {day.year}'
