"""Service-site recognition, conservative Desktop mapping and daily lookup reuse."""
from datetime import date, timedelta
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.routers.addresses import pds_service_tax, ServiceTaxLookup
from app.services import pds_address_tax as tax
from app.services import pds_desktop_posting as posting
from app.services import pds_desktop_learning as learning
from app.services import pds_qbwc as connector
from app.services import pds_quickbooks_bridge as qb
from test_desktop_learning_800 import paired

SITE = '450 N St, Sacramento, CA 95814'
ALIAS = '450 North Street, Suite 10, Sacramento, California 95814-3333, USA'
DAY = date(2026, 12, 17)


def paid(scope, *, site=SITE, **extra):
    values = dict(site=site, site_confirmed=True, tax_rate='7.750', terms='Net Thirty',
                  taxable_code='Tax', source_terms='Net 30', lines=[{'taxable': True}])
    values.update(extra)
    return dict(state='created', txn='transaction', reference='100', kind='invoice', scope=scope,
                values=values, ids=dict(terms='n30', tax_item='district', taxable_code='tc'),
                check=dict(party='payer', date='2026-12-10', tax='7.75',
                           document_refs=dict(local_customer='account')))


def test_jobsite_maps_distinct_district_and_terms_at_same_payer(paired):
    req, record, db, scope = paired
    invoice = paid(scope)
    other = paid(scope, site='451 N St, Sacramento, CA 95814', terms='Other', taxable_code='TAX')
    other['ids'] = dict(terms='other', tax_item='tax', taxable_code='other')
    docs = dict(items=dict(first=invoice, second=other))
    new = dict(lines=[dict(taxable=True, match=dict(id='a', verified_code=True))],
               terms='Net - 30 Days', site=ALIAS, site_confirmed=True, tax_rate='7.75')

    def reuse(**changes):
        return posting.saved_settings(db, record, docs, 'invoice', invoice['check'], dict(new, **changes))

    assert reuse() == dict(tax_item_id='district', tax_item='District', taxable_code='Tax',
                           exempt_code='', terms='Net Thirty')
    assert reuse(site=other['values']['site'])['terms'] == 'Other'
    for change in [dict(site=SITE.replace('95814', '95815')), dict(site=SITE.replace(' N ', ' S ')),
                   dict(site=SITE.replace('Sacramento', 'Folsom')), dict(site_confirmed=False),
                   dict(tax_rate='7.76'), dict(terms='Net 45'), dict(terms='2% 10 Net 30')]:
        assert reuse(**change) is None
    docs['items']['conflict'] = paid(scope, site=ALIAS)
    docs['items']['conflict']['ids']['tax_item'] = 'tax'
    assert reuse() is None
    docs['items']['conflict']['scope'] = 'another-company'
    assert reuse()['tax_item_id'] == 'district'
    # A previously shared payer cannot transfer choices to a remaining local customer.
    check = dict(invoice['check'], document_refs={'local_customer':'different'})
    assert posting.saved_settings(db, record, docs, 'invoice', check, new) is None
    db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)",(scope,'customers','different','payer','office','day'))
    assert posting.saved_settings(db, record, docs, 'invoice', dict(party='payer'), new) is None
    db.execute("DELETE FROM links WHERE company=?", (scope,))
    invoice['values']['terms'] = 'Net 45'
    assert reuse() is None
    # Explicit immediate payment terms are equivalent. COD and discounts stay distinct.
    assert learning.terms_key('Due upon receipt') == learning.terms_key('Due on Receipt')
    assert learning.terms_key('COD') != learning.terms_key('Upon receipt')


def test_rate_change_cannot_inherit_company_standard_from_elsewhere(paired):
    _, record, db, scope = paired
    old = paid(scope, tax_rate='8.125')
    other = paid(scope, site='A different property')
    other['ids']['tax_item'] = 'tax'
    docs = dict(items=dict(old=old, second=other))
    new = dict(lines=[dict(taxable=True)], terms='Net 30', site=ALIAS, tax_rate='7.75')
    settings, _ = posting.learned_settings(db, record, docs, 'invoice', old['check'], new)
    assert settings['tax_item_id'] == '' and settings['terms'] == 'Net Thirty'


def configure(req):
    req.state = SimpleNamespace(auth_user={'id':'office-user'}, auth_role='office')
    req.session = dict(active_platform='pds')
    return req


def test_daily_success_only_cache_is_per_application_customer_and_site(monkeypatch):
    req = configure(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))
    today = [DAY]
    monkeypatch.setattr(tax, 'today', lambda: today[0])
    calls = []

    def lookup(address):
        calls.append(address)
        if len(calls) == 1:
            return {'message':'Ambiguous address'}
        return dict(percent=8.125, address=address)

    monkeypatch.setattr(tax, 'lookup', lookup)

    def inspect(site=SITE, local='account'):
        return pds_service_tax(ServiceTaxLookup(address=site, customer_id=local), req)

    assert 'percent' not in inspect()
    assert inspect()['percent'] == 8.125
    assert inspect(ALIAS)['percent'] == 8.125
    assert calls == [SITE, SITE]
    inspect(local='elsewhere')
    inspect(site=SITE.replace('450', '455'))
    today[0] += timedelta(days=1)
    inspect()
    req.app.state = SimpleNamespace()
    inspect()
    assert len(calls) == 6
    req.state.auth_role = 'hybrid'
    with pytest.raises(HTTPException) as denied:
        inspect()
    assert denied.value.status_code == 403 and len(calls) == 6


def test_offline_prior_is_a_suggestion_for_one_verified_site_only(paired, monkeypatch):
    req, record, db, scope = paired
    configure(req)
    monkeypatch.setenv('PDS_QUICKBOOKS_EDITION','desktop')
    monkeypatch.setenv('PDS_QBWC_PUBLIC_URL','https://test.example.org')
    monkeypatch.setattr(tax, 'today', lambda: DAY)
    monkeypatch.setattr(tax, 'lookup', lambda _: {'message':tax.UNAVAILABLE})
    record['origin'] = connector._origin()
    connector._store(connector._path(req), record)
    db.execute("INSERT INTO names VALUES ('directory', 'Customer', 'payer', 'demo', '{}')")
    for local in ('account', 'other'):
        db.execute("INSERT INTO links VALUES (?,?,?,?,?,?)", (scope, 'customers', local, 'payer', 'office', 'now'))
    db.commit()
    invoice = paid(scope)
    docs = dict(version=1, items=dict(old=invoice))

    def inspect(site=ALIAS, local='account'):
        qb._save(posting.journal(req), docs)
        return pds_service_tax(ServiceTaxLookup(address=site, customer_id=local), req)

    result = inspect()
    assert result == {'message':tax.UNAVAILABLE, 'previous':{'date':'2026-12-10','percent':7.75}}
    assert 'previous' not in inspect(local='other')
    assert 'previous' not in inspect(SITE.replace('450', '451'))
    assert 'previous' not in inspect('450 N St')
    assert 'previous' not in inspect(local='')
    invoice['state'] = 'queued'
    assert 'previous' not in inspect()
    invoice['state'] = 'created'
    invoice['values']['site_confirmed'] = False
    assert 'previous' not in inspect()
    invoice['values']['site_confirmed'] = True
    invoice['check']['tax'] = '0.00'
    assert 'previous' not in inspect()
    invoice['check']['tax'] = '7.75'
    docs['items']['inconsistent'] = paid(scope, tax_rate='8.125')
    assert 'previous' not in inspect()
    docs['items']['inconsistent']['scope'] = 'different'
    assert 'previous' in inspect()
    db.execute("UPDATE desktop_items SET tax_rate='8.125' WHERE id='district'")
    db.commit()
    assert 'previous' not in inspect()
    db.execute("UPDATE desktop_items SET tax_rate='7.75' WHERE id='district'")
    db.commit()
    monkeypatch.setattr(tax, 'lookup', lambda _: {'message':'Ambiguous result'})
    assert 'previous' not in inspect()
