"""Period earnings and chronological pay, using synthetic data and local stores."""
import csv
from datetime import date
from decimal import Decimal
from io import StringIO
from copy import deepcopy

import pytest

from app.services import pds_payroll as pay
from app.services.shared_settings_store import SharedSettingsStore


@pytest.mark.parametrize("source", ["payroll", "rollup"])
@pytest.mark.parametrize("order", [(0,1), (1,0)])
def test_new_backdated_rate_preserves_current_base_and_scheduled_raise(tmp_path, monkeypatch, source, order):
    monkeypatch.setattr(pay, "office_today", lambda: date(2026,12,21))
    store = SharedSettingsStore(tmp_path)
    person = "Fixture employee"
    store.change(lambda data: data["rollup_profiles"].update({person: {"wage": 30}}))
    changes = [("2026-11-01",28), ("2027-01-01",35)]
    for i in order:
        day, value = changes[i]
        pay.change_setting(store, person, "wage", day, Decimal(value), pay.revision(store.get_all(),person),
                           actor={"id":"test-office"}, reason="Fixture revision", origin=source)
    data = SharedSettingsStore(tmp_path).get_all()
    profile = data["rollup_profiles"][person]
    assert [pay.hourly(profile,d) for d in ("2026-10-31","2026-11-01","2026-12-14","2027-01-01")] == [30,28,30,35]
    assert len(data["payroll_history"][person]["wage_changes"]) == 2
    assert profile["wage"] == 30


def test_period_credits_survive_later_closing_but_do_not_increase_bank_twice():
    person = "Fixture employee"
    balances = [{"date":"2026-11-30","value":10}]
    settings = {"opening_balance":balances,"accrual":[{"date":"2026-11-01","value":2.5}]}
    data = {"payroll_history":{person:settings},"rollup_profiles":{person:{"wage":20}}}
    leave = [dict(id="example",start_date="2026-12-05",status="approved",use_pto=True,pto_hours=4)]
    def run(start="2026-12-01",end="2026-12-31"):
        return pay.person_report(person,[],leave,[],data,start,end,"2026-12-21")
    original = run()
    balances.append({"date":"2026-12-10","value":8.5})
    saved = deepcopy(data)
    revised = run()
    assert revised["totals"] == original["totals"]
    t = revised["totals"]
    assert t["accrued"] == 5 and t["used"] == 4 and t["balance"] == 11 and t["gross"] == 80
    assert run(end="2026-12-09")["totals"]["accrued"] + run(start="2026-12-10")["totals"]["accrued"] == t["accrued"]
    assert revised["pto_bank_detail"]["earned"] == Decimal("2.5")
    assert [r["date"] for r in revised["prior_accrual"]] == ["2026-12-01"]
    assert [r["date"] for r in revised["events"]] == ["2026-12-15"]
    result = dict(start="2026-12-01",end="2026-12-31",people=[revised],totals=t)
    rows = list(csv.DictReader(StringIO(pay.export(result,person).lstrip("\ufeff"))))
    assert Decimal(rows[-1]["PTO earned hours"]) == 5
    assert Decimal(rows[-1]["PTO balance hours"]) == 11
    assert data == saved
    assert run(start="2026-11-01",end="2026-11-30")["totals"]["accrued"] == 0
    balances.append({"date":"2026-12-15","value":11})
    assert run()["totals"] == t
    assert run()["pto_bank_detail"]["earned"] == 0
    assert run(start="2026-12-16")["totals"]["accrued"] == 0
