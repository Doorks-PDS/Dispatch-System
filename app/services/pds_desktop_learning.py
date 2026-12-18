"""Derive invoice defaults only from confirmed Desktop receipts for this company."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re
import sqlite3

from fastapi import HTTPException
from app.services.invoice_terms import payment_days
from app.services.pds_address_tax import building_key
from app.services import pds_desktop_directory as directory, pds_desktop_items as items


def terms_key(value):
    # COD, discounts and month-end terms stay distinct.
    value = items.key(value)
    if value in {'due on receipt', 'due upon receipt', 'upon receipt'}:
        return 'due on receipt'
    match = re.fullmatch(r'net ?-? ?(\d{1,3})(?: days)?', value) or re.fullmatch(r'(\d{1,3}) days', value)
    return 'net '+str(int(match[1])) if match else value


def same_rate(a, b):
    try:
        first, second = Decimal(str(a)), Decimal(str(b))
        return first.is_finite() and second.is_finite() and first == second
    except InvalidOperation:
        return False


def site_key(values):
    # Old handoffs only carry the site text. New ones distinguish an explicitly
    # selected service address from a legacy document's address fallback.
    if values.get('site_confirmed') is False:
        return None
    address = items.key(values.get('site'))
    return building_key(values.get('site')) or address or None


def prior_site_rate(request, customer_id, site, today):
    """Offer a previous taxable invoice for review only when CDTFA is offline."""
    from app.services import pds_desktop_references as references
    try:
        if (not site or not customer_id or not getattr(request.app.state, 'data_dir', None)
                or not directory.database(request).exists()):
            return None
        record = references.profile(request)
        if not record or not (run := items.status(record).get('run')):
            return None
        with directory.connection(request) as db:
            party = directory.link_row(db, directory.company_scope(record), 'customers', customer_id)
            if not party or not db.execute(
                "SELECT 1 FROM names WHERE run=? AND entity='Customer' AND id=?",
                (directory.summary(record)['run'], party)
            ).fetchone():
                return None
            matches = []
            for post in references.receipts(request, record).values():
                check = post.get('check', {})
                previous = post.get('values', {})
                if (post.get('kind') != 'invoice' or check.get('party') != party
                        or check.get('document_refs', {}).get('local_customer') != customer_id
                        or site_key(previous) != site or Decimal(check.get('tax') or '0') <= 0):
                    continue
                if 'site_confirmed' not in previous:
                    # Older receipts could include a fallback billing address. Require
                    # the same saved invoice and an explicit service site to use them.
                    from app.services.pds_desktop_numbers import source_hash
                    store = getattr(request.app.state, 'documents_store', None)
                    doc = store and store.get_document(post['number'] + '.pdf')
                    if (not doc or building_key(doc.get('service_address')) != site
                            or source_hash('invoice', doc) != check.get('source_hash')):
                        continue
                issued = date.fromisoformat(check['date'])
                if issued > today:
                    continue
                matches.append((issued, post['ids']['tax_item'], Decimal(previous['tax_rate'])))
            if len({(ident, rate) for _, ident, rate in matches}) != 1:
                return None
            issued, ident, rate = max(matches)
            tax = db.execute("SELECT tax_rate FROM desktop_items WHERE run=? AND id=? AND category='tax'",
                             (run, ident)).fetchone()
            if tax and 0 < rate < 100 and same_rate(rate, tax['tax_rate']):
                return {'date': issued.isoformat(), 'percent': float(rate)}
    except (HTTPException, OSError, sqlite3.Error, ValueError, KeyError, TypeError, InvalidOperation):
        # An unavailable accounting history cannot block manual tax entry.
        return None


def invoice_defaults(db, record, ledger, check, values, standard=None):
    """Learn each field independently. A missing item must not erase a learned term."""
    scope = directory.company_scope(record)
    run = items.status(record).get('run')
    flags = {line['taxable'] for line in values['lines']}
    settings = dict(terms='', taxable_code='', exempt_code='', tax_item='', tax_item_id='')
    expected = {}
    if not run:
        return settings, expected
    history = [p for p in ledger['items'].values()
               if p.get('state')=='created' and p.get('txn') and p.get('reference')
               and p.get('scope')==scope and p.get('kind')=='invoice']
    party = check['party']
    own = [p for p in history if p['check']['party']==party]
    linked = db.execute("SELECT local FROM links WHERE company=? AND kind='customers' AND remote=?",
                        (scope,party)).fetchall()
    local = check.get('document_refs',{}).get('local_customer')
    if not local and len(linked) == 1:
        local = linked[0]['local']
    if len(linked) > 1 or any(local and p['check'].get('document_refs',{}).get('local_customer') not in (None, '', local)
                              for p in own):
        # Also isolate former shared accounts after one customer is unlinked.
        own = [p for p in own if local and p['check'].get('document_refs',{}).get('local_customer')==local]
        history = own
    site = site_key(values)
    at_site = [p for p in own if site and site_key(p['values']) == site]

    def inherit(field, eligible):
        # The exact site can disambiguate two mappings for the same payer.
        # Never fall back past a conflict in a more specific group.
        for group in (at_site, own, history):
            matches = [p for p in group if eligible(p['values'])]
            if matches:
                break
        names = {p['values'].get(field,'') for p in matches}
        ids = {p['ids'][field] for p in matches if p.get('ids',{}).get(field)}
        if len(names)==1 and len(ids)<=1:
            settings[field] = names.pop()
            if ids and settings[field]:
                expected[field] = ids.pop()

    terms = terms_key(values.get('terms'))
    if terms:
        inherit('terms', lambda v: terms_key(v.get('source_terms',v.get('terms')))==terms)
        # Do not repeat a historical override with a different payment deadline.
        days = payment_days(terms)
        if days is not None and payment_days(terms_key(settings['terms'])) not in (days, None):
            settings['terms'] = ''
            expected.pop('terms', None)
    for taxable, field in ((True,'taxable_code'),(False,'exempt_code')):
        if taxable in flags:
            inherit(field, lambda v: any(line.get('taxable') is taxable for line in v['lines']))

    if True in flags:
        rate = values['tax_rate']
        def applies(p):
            old = p['values']
            return same_rate(old.get('tax_rate'),rate) and any(line.get('taxable') for line in old['lines'])
        taxable_here = [p for p in at_site if any(line.get('taxable') for line in p['values']['lines'])]
        same_site = [p for p in taxable_here if applies(p)]
        # District-specific tax names never cross sites. The configured PDS standard can
        # transfer only with a confirmed receipt and no conflicting same-rate history.
        candidates = same_site or ([p for p in history if applies(p)] if standard and not taxable_here else [])
        ids = {p.get('ids',{}).get('tax_item') for p in candidates}
        if len(ids)==1 and (same_site or ids=={standard['id']}):
            target = db.execute("SELECT id,name,tax_rate FROM desktop_items WHERE run=? AND id=? AND category='tax'",
                                (run,ids.pop())).fetchone()
            if target and same_rate(target['tax_rate'], rate):
                settings.update(tax_item=target['name'], tax_item_id=target['id'])
    return settings, expected
