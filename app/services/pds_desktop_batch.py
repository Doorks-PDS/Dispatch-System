"""Prepare the exact invoices and ordered POs shown to the office in one review."""
from fastapi import HTTPException
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_posting as posting
from app.services import pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering
from app.services import pds_quickbooks_purchase_orders as po


def prepare(request, review):
    qb._admin(request, mutation=True)
    if not review.confirm:
        raise HTTPException(422, 'Confirm preparation of the selected documents.')
    outcomes = []
    with directory.profile(request, require_catalog=False) as (_, company):
        if review.company_scope != directory.company_scope(company):
            raise HTTPException(409, 'The selected QuickBooks company changed. Refresh the hub.')
        existing = set(numbering._references(request)) | set(qb._load(posting.journal(request))['items'])
        existing.update(key for key, check in company.get('number_checks', {}).items()
                        if check.get('state') in ('queued', 'matched', 'confirmed'))
        for kind in ('invoice', 'supplier_po'):
            entries = [entry for entry in review.documents if entry.kind == kind]
            if not entries:
                continue
            path = qb._ledger_path(request) if kind == 'invoice' else po._path(request)
            with qb._lock(path):
                ledger = qb._load(path)
                rows = qb._rows(request, handoffs=ledger['items']) if kind == 'invoice' else po._rows(request)
                changed = False
                for entry in entries:
                    number = entry.number
                    row = rows.get(number)
                    prior = ledger['items'].get(number)
                    if kind + ':' + number in existing:
                        result = 'Existing QuickBooks activity'
                    elif not row or row['fingerprint'] != entry.fingerprint:
                        result = 'Source changed since preview'
                    elif not row['ready'] or (kind == 'invoice' and not row['resend_accepted']):
                        result = 'Requires individual review'
                    elif prior:
                        result = ('Already prepared' if prior.get('fingerprint') == entry.fingerprint
                                  else 'Previously prepared version differs')
                    else:
                        ledger['items'][number] = (qb.prepared_entry(request, entry.fingerprint)
                                                   if kind == 'invoice' else po.prepared_entry(request, row))
                        changed = True
                        result = 'Prepared'
                    outcomes.append({'kind': kind, 'number': number, 'result': result})
                if changed:
                    qb._save(path, ledger)
    return {'documents': outcomes, 'pushed_to_quickbooks': False}
