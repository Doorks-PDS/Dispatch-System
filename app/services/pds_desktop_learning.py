"""Derive invoice defaults only from confirmed Desktop receipts for this company."""
from decimal import Decimal, InvalidOperation
import re

from app.services import pds_desktop_directory as directory, pds_desktop_items as items


def terms_key(value):
    # Equivalent Net spellings only. COD, discounts and month-end terms stay distinct.
    value = items.key(value)
    match = re.fullmatch(r'net[ -]?(\d{1,3})(?: days)?', value)
    return 'net '+match[1] if match else value


def same_rate(a, b):
    try:
        first, second = Decimal(str(a)), Decimal(str(b))
        return first.is_finite() and second.is_finite() and first == second
    except InvalidOperation:
        return False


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
    shared = db.execute("SELECT count(*) FROM links WHERE company=? AND kind='customers' AND remote=?",
                        (scope,party)).fetchone()[0] > 1
    if shared:
        local = check.get('document_refs',{}).get('local_customer')
        own = [p for p in own if local and p['check'].get('document_refs',{}).get('local_customer')==local]
        history = own

    def inherit(field, eligible):
        # Prefer the payer's choice. A company default must be unanimous for this input.
        matches = [p for p in own if eligible(p['values'])] or [p for p in history if eligible(p['values'])]
        names = {p['values'].get(field,'') for p in matches}
        ids = {p['ids'][field] for p in matches if p.get('ids',{}).get(field)}
        if len(names)==1 and len(ids)<=1:
            settings[field] = names.pop()
            if ids and settings[field]:
                expected[field] = ids.pop()

    terms = terms_key(values.get('terms'))
    if terms:
        inherit('terms', lambda v: terms_key(v.get('source_terms',v.get('terms')))==terms)
    for taxable, field in ((True,'taxable_code'),(False,'exempt_code')):
        if taxable in flags:
            inherit(field, lambda v: any(line.get('taxable') is taxable for line in v['lines']))

    if True in flags:
        rate = values['tax_rate']
        site = items.key(values.get('site'))
        def applies(p):
            old = p['values']
            return same_rate(old.get('tax_rate'),rate) and any(line.get('taxable') for line in old['lines'])
        same_site = [p for p in own if site and items.key(p['values'].get('site'))==site and applies(p)]
        # District-specific tax names never cross sites. The configured PDS standard can
        # transfer only with a confirmed receipt and no conflicting same-rate history.
        candidates = same_site or ([p for p in history if applies(p)] if standard else [])
        ids = {p.get('ids',{}).get('tax_item') for p in candidates}
        if len(ids)==1 and (same_site or ids=={standard['id']}):
            target = db.execute("SELECT id,name,tax_rate FROM desktop_items WHERE run=? AND id=? AND category='tax'",
                                (run,ids.pop())).fetchone()
            if target and same_rate(target['tax_rate'], rate):
                settings.update(tax_item=target['name'], tax_item_id=target['id'])
    return settings, expected
