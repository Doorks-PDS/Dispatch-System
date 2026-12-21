"""Synthetic, explicit report access for local tests."""
import secrets


def sample_pin():
    return f'{secrets.randbelow(100_000_000):08d}'


def unlock_reports(request, monkeypatch):
    from app.routers import pds_office_reports as reports
    pin = sample_pin()
    monkeypatch.setenv('PDS_OFFICE_REPORT_PIN', pin)
    assert reports.unlock(reports.PinInput(pin=pin), request)['unlocked']
