import io
import json
from decimal import Decimal
import pytest
from app.services import pds_address_tax as tax
from app.services import pds_external_estimate as estimate


def provider(monkeypatch, rates=(0.0875,), matched='450 N St, Sacramento, CA 95814', confidence='High'):
    def request(*args,**kwargs):
        return io.BytesIO(json.dumps(dict(
            geocodeInfo=dict(formattedAddress=matched, confidence=confidence, matchCodes=['Good']),
            taxRateInfo=[dict(rate=r,jurisdiction='Test district') for r in rates])).encode())
    monkeypatch.setattr(tax,'urlopen',request)


@pytest.mark.parametrize('address', [
    '450 North Street, Sacramento, CA 95814-2222',
    '450 North Street, Suite 220, Sacramento, CA 95814, USA',
    '450 N St #5, Sacramento, California 95814, United States',
    '450 N St\nSacramento, CA 95814',
])
def test_current_jobsite_rate_matches_normalized_building(monkeypatch,address):
    provider(monkeypatch)
    assert tax.lookup(address)['percent']==8.75


def test_incomplete_address_requires_one_exact_regional_street_and_city(monkeypatch):
    provider(monkeypatch)
    row=dict(formatted_address='450 N St, Sacramento, CA 95814',city='Sacramento',zip='95814')
    monkeypatch.setattr(tax,'suggest',lambda _: [row])
    assert tax.lookup('450 N St, Sacramento')['percent']==8.75
    assert tax.lookup('450 N St, Sacramento 95814')['percent']==8.75
    assert 'percent' not in tax.lookup('450 N St, Sacramento 99999')
    monkeypatch.setattr(tax,'suggest',lambda _: [row, dict(row,zip='95815')])
    assert 'percent' not in tax.lookup('450 N St, Sacramento')


def test_ambiguous_or_different_building_never_sets_a_rate(monkeypatch):
    for options in [dict(rates=(0.08,0.09)),dict(matched='451 N St, Sacramento, CA 95814'),dict(confidence='Medium')]:
        provider(monkeypatch,**options)
        assert 'percent' not in tax.lookup('450 N St, Sacramento, CA 95814')


def test_estimate_pdf_reads_labeled_percent_and_preserves_conflicts():
    assert estimate.printed_tax_rates(' Sales Tax (8.125%)      $17.23')=={Decimal('8.125')}
    assert not estimate.printed_tax_rates('Sales Tax     $7.75\nDiscount 4%')
    assert len(estimate.printed_tax_rates('Tax Rate 7.75%\nSales Tax: 8.5%'))==2


@pytest.mark.parametrize('role',['office_admin','office','lead','tech'])
def test_jobsite_lookup_for_pds_document_editors(monkeypatch,role):
    from types import SimpleNamespace
    from app.routers.addresses import pds_service_tax,ServiceTaxLookup
    req=SimpleNamespace(state=SimpleNamespace(auth_user={'id':'qa'},auth_role=role),session={'active_platform':'pds'})
    provider(monkeypatch)
    assert pds_service_tax(ServiceTaxLookup(address='450 N St, Sacramento, CA 95814'),req)['percent']==8.75

@pytest.mark.parametrize('address',['450 N St, , Sacramento, CA 95814','450 N St, Sacramento, CA 95814 Suite B','450 N St Ste B Sacramento CA 95814'])
def test_loose_suite_and_separator_formats(monkeypatch,address):
    provider(monkeypatch)
    assert tax.lookup(address)['percent']==8.75
