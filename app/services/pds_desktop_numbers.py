"""Read an existing Desktop transaction and verify its issued number against a PDS handoff."""
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import NAMESPACE_URL, uuid4, uuid5
from xml.etree import ElementTree as ET
import hashlib
import json
import os
import re

from fastapi import HTTPException
from app.services import pds_qbxml
from app.services import pds_desktop_directory as directory
from app.services import pds_quickbooks_bridge as qb
from app.services import pds_quickbooks_numbering as numbering
from app.services import pds_quickbooks_purchase_orders as po

TYPES = {'invoice': ('Invoice', 'CustomerRef'), 'supplier_po': ('PurchaseOrder', 'VendorRef')}
PO_FIELDS = ('id', 'po_number', 'vendor', 'supplier_id', 'vendor_address', 'work_order', 'job_id',
             'date', 'needed_by', 'ship_to', 'line_items', 'tax', 'shipping', 'total', 'description', 'notes')


NO_MATCH = 'QuickBooks has no match for this account, date and number.'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source_hash(kind, source):
    fields = source if kind == 'invoice' else {k: source.get(k) for k in PO_FIELDS}
    return digest(json.dumps(fields, sort_keys=True, default=str).encode())


def status(record):
    if not record.get('company'):
        return {}
    return {key: {k: check[k] for k in ('id','state','reference','message')}
            for key, check in record.get('number_checks', {}).items()
            if check['scope'] == directory.company_scope(record)}


def source_and_check(request, record, kind, number, *, include_references=False, auto_match=False, recovery=False, allow_unlinked=False):
    if kind == 'invoice':
        if not qb.INVOICE_RE.fullmatch(number):
            raise HTTPException(422, 'Choose a saved invoice.')
        source = request.app.state.documents_store.get_document(number+'.pdf')
        row = qb._rows(request).get(number)
        ledger = qb._ledger_path(request)
        party_kind, local, name = 'customers', (row or {}).get('customer_id'), (row or {}).get('customer')
    else:
        if not po.PO_RE.fullmatch(number):
            raise HTTPException(422, 'Choose a saved purchase order.')
        row = po._rows(request).get(number)
        source = next((p for p in po._source(request) if p.get('id') == (row or {}).get('source_id')), None)
        ledger = po._path(request)
        party_kind, local, name = 'suppliers', (row or {}).get('supplier_id'), (row or {}).get('vendor')
    handoff = qb._load(ledger)['items'].get(number) or {}
    if recovery and kind == 'invoice':
        if not source or not row or not (row['ready'] or row.get('can_prepare_without_email')):
            raise HTTPException(409, 'Review the saved PDF, job, customer and amounts before checking a replacement.')
        if row.get('can_prepare_without_email'):
            row['fingerprint'] = row['document_version']
    elif not row or not source or not row['ready'] or handoff.get('state') != 'prepared_for_review' or handoff.get('fingerprint') != row['fingerprint']:
        raise HTTPException(409, 'Prepare the current version of this document first.')
    party = directory.reference_for(request, record, party_kind, local, name, auto_match=auto_match)
    if not party and not (allow_unlinked and local):
        raise HTTPException(409, 'Link this customer or supplier in Setup first.')
    try:
        date.fromisoformat(row['date'])
    except (ValueError, TypeError):
        raise HTTPException(409, 'Review the document date.') from None
    check = {'party':party['list_id'] if party else '', 'date':row['date'], 'total':row['total'],
             'subtotal':row['subtotal'], 'tax':row['tax'], 'version':row['fingerprint'],
             'source_hash':source_hash(kind, source)}
    if kind == 'invoice':
        check['pdf_hash'] = digest((request.app.state.documents_store.dir / (number+'.pdf')).read_bytes())
    if include_references:
        check["company_scope"] = directory.company_scope(record)
        check["document_refs"] = row["desktop_references"]
    return source, check


def shared_customer(request, record, party):
    with directory.connection(request) as db:
        return db.execute("SELECT count(*) FROM links WHERE company=? AND kind='customers' AND remote=?",
                          (directory.company_scope(record), party)).fetchone()[0] > 1


def enqueue(request, kind, number, reference):
    from app.services import pds_qbwc as desktop
    number = number.strip().upper()
    reference = reference.strip()
    if len(reference) > 11 or (reference and not reference.isprintable()):
        raise HTTPException(422, 'Enter the invoice or PO number shown in QuickBooks.')
    with directory.profile(request) as (path, record):
        key = kind + ':' + number
        if key in numbering._references(request):
            raise HTTPException(409, 'This document already has a confirmed QuickBooks transaction.')
        from app.services import pds_desktop_posting as posting
        post = qb._load(posting.journal(request))['items'].get(key, {})
        if post.get('state') in ('queued','created'):
            raise HTTPException(409, 'Refresh Activity to see the pending request or returned number.')
        _, values = source_and_check(request, record, kind, number, include_references="document_refs" in post.get("check", {}))
        shared = kind == 'invoice' and shared_customer(request, record, values['party'])
        checks = record.setdefault('number_checks', {})
        prior = checks.get(key, {})
        if prior.get('state') == 'queued' and prior.get('reference') == reference and prior.get('version') == values['version'] and prior.get('party') == values['party'] and bool(prior.get('shared_payer')) == shared:
            return status(record)[key]
        # A replaced request has a new id. An in-flight reply can only complete its original request.
        checks[key] = dict(values, id=uuid4().hex, scope=directory.company_scope(record), kind=kind,
                           reference=reference, shared_payer=shared, post_attempt_id=post.get('id', ''), state='queued', message='Run Update Selected on the server.')
        desktop._store(path, record)
        return status(record)[key]


def start(record, session):
    for key, check in record.get('number_checks', {}).items():
        if check['state'] == 'queued' and check['scope'] == directory.company_scope(record):
            session.update(stage='lookup_ready', lookup_key=key, lookup_id=check['id'],
                           lookup_type=check['kind'], reference=check['reference'],
                           lookup_party=check['party'], lookup_date=check['date'],
                           sequence=session.get('sequence', 1)+1)
            return True
    return False


def query(session):
    entity, party = TYPES[session['lookup_type']]
    root = ET.Element('QBXML')
    messages = ET.SubElement(root, 'QBXMLMsgsRq', onError='stopOnError')
    rq = ET.SubElement(messages, entity+'QueryRq', requestID=str(session['sequence']))
    if session['reference']:
        ET.SubElement(rq, 'RefNumber').text = session['reference']
    else:
        # Request one extra row so a truncated candidate set can never appear unique.
        ET.SubElement(rq, 'MaxReturned').text = '31'
        dates = ET.SubElement(rq, 'TxnDateRangeFilter')
        ET.SubElement(dates, 'FromTxnDate').text = session['lookup_date']
        ET.SubElement(dates, 'ToTxnDate').text = session['lookup_date']
        ET.SubElement(ET.SubElement(rq, 'EntityFilter'), 'ListID').text = session['lookup_party']
    money_fields = ['Subtotal', 'SalesTaxTotal'] if entity == 'Invoice' else ['TotalAmount']
    for field in ['TxnID','RefNumber','TxnDate',party,'CurrencyRef','Memo','ExternalGUID',*money_fields]:
        ET.SubElement(rq, 'IncludeRetElement').text = field
    return pds_qbxml.serialize(root)


def amount(value):
    if value is None:
        raise ValueError('Missing Desktop amount')
    try:
        d = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError('Invalid Desktop amount') from exc
    if not d.is_finite():
        raise ValueError('Invalid Desktop amount')
    return d


def consume(record, session, root):
    entity, party = TYPES[session['lookup_type']]
    body = root.find('QBXMLMsgsRs')
    if root.tag != 'QBXML' or body is None or len(body) != 1:
        raise ValueError('Invalid transaction response')
    rs = body[0]
    if rs.tag != entity+'QueryRs' or rs.get('requestID') != str(session['sequence']):
        raise ValueError('Unexpected transaction response')
    check = record.get('number_checks', {}).get(session['lookup_key'], {})
    session['stage'] = 'verified'
    if check.get('id') != session['lookup_id']:
        return '100'
    check.update(state='review', message='No unique matching transaction. Check the number, account, date and amount.')
    code = rs.get('statusCode')
    if (code, rs.get('statusSeverity','').lower()) in {('0', 'info'), ('1', 'info'), ('500', 'warn')} and len(rs) == 0:
        check.update(no_rows=True, message=NO_MATCH)
        return '100'
    if rs.get('statusCode') != '0':
        raise ValueError('Desktop transaction query failed')
    rows = rs.findall(entity+'Ret')
    if (session['reference'] and len(rows) != 1) or len(rows) > 30:
        check['message'] = 'The search returned multiple records or reached its limit. Check the number in QuickBooks.'
        return '100'
    matches = [row for row in rows if transaction_matches(row, check, entity, party)]
    number = session['lookup_key'].split(':', 1)[1]
    def memo_number(row):
        marker = re.match(r'^Doorks (JS[0-9]+|PO-[0-9]+)(?:[ \t]*\||\s*$|\r?\n)', row.findtext('Memo', ''))
        return marker.group(1) if marker else ''
    guid = str(uuid5(NAMESPACE_URL, "doorks:" + check.get("scope", "") + ":" + session["lookup_key"]))
    def guid_matches(row):
        return row.findtext("ExternalGUID", "").strip("{}").lower() == guid
    if check.get('shared_payer'):
        matches = [row for row in matches if memo_number(row) == number or guid_matches(row)]
        if not matches:
            check['message'] = 'Shared payer. Verify that the QuickBooks memo starts with Doorks ' + number + ' and run the check again.'
    else:
        matches = [row for row in matches if memo_number(row) in ('', number)
                   or (check.get('recovery') and memo_number(row) in check.get('retired_matches', {})
                       and check['retired_matches'][memo_number(row)] == row.findtext('TxnID'))]
    if len(matches) == 1:
        row = matches[0]
        check['matched_guid'] = guid_matches(row)
        check['matched_memo_number'] = memo_number(row)
        check.update(state='matched', txn=row.findtext('TxnID'), reference=row.findtext('RefNumber'),
                     message='Account, date and amount match. Confirm the QuickBooks number.')
    elif len(matches) > 1:
        check['message'] = 'Several transactions match. Enter the exact QuickBooks number to narrow the search.'
    return '100'


def transaction_matches(row, check, entity, party):
    currency = row.findtext('CurrencyRef/FullName')
    if row.find('CurrencyRef') is not None and (currency or '').casefold() not in ('usd','us dollar','us dollars','united states dollar'):
        return False
    ref, txn = row.findtext('RefNumber'), row.findtext('TxnID')
    if (not txn or len(txn) > 128 or not ref or len(ref)>11 or not ref.isprintable()
            or (check['reference'] and ref != check['reference']) or row.findtext(party+'/ListID') != check['party']
            or row.findtext('TxnDate') != check['date']):
        return False
    if entity == 'Invoice':
        subtotal = amount(row.findtext('Subtotal'))
        tax = amount(row.findtext('SalesTaxTotal', '0'))
        return subtotal == amount(check['subtotal']) and tax == amount(check['tax']) and subtotal+tax == amount(check['total'])
    return amount(row.findtext('TotalAmount')) == amount(check['total'])


def uses_desktop_numbers(data_dir):
    from app.services import pds_qbwc as desktop
    path = Path(data_dir) / 'pds_quickbooks_desktop.json'
    if not path.is_file() or qb.mode_for_directory(path.parent) != 'desktop':
        return False
    record = qb._load(path)['items']
    return bool(record.get('verified_at') and record.get('origin') == desktop._origin())


def scoped_refs(request):
    from app.services import pds_qbwc as desktop
    data_dir = getattr(request.app.state, 'data_dir', None)
    if not data_dir or not (Path(data_dir) / 'pds_quickbooks_verified_refs.json').exists() or qb._mode(request) != 'desktop':
        return {}
    record = qb._load(desktop._path(request))['items']
    if not record.get('verified_at') or record.get('origin') != desktop._origin():
        return {}
    scope = directory.company_scope(record)
    return {k:v for k,v in numbering._references(request).items() if v.get('quickbooks_company_id') == scope}


def invoice_attachment(request, filename):
    """Select the immutable, confirmed copy only for the precise original PDF revision."""
    store = request.app.state.documents_store
    original = store.dir / filename
    if not qb.INVOICE_RE.fullmatch(Path(filename).stem) or original.name != filename:
        return original, ''
    ref = scoped_refs(request).get('invoice:' + original.stem)
    if not ref:
        return original, ''
    if digest(original.read_bytes()) != ref['pdf_hash'] or source_hash('invoice', store.get_document(filename)) != ref['source_hash']:
        raise HTTPException(409, 'The saved invoice changed after QuickBooks verification. Reconcile it before issuing a copy.')
    path = Path(request.app.state.data_dir) / 'pds_desktop_pdfs' / (ref['numbered_pdf_sha256']+'.pdf')
    if not path.is_file() or digest(path.read_bytes()) != ref['numbered_pdf_sha256']:
        raise HTTPException(409, 'The numbered PDF needs office review.')
    return path, ref['quickbooks_number']


def confirm(request, kind, number, check_id):
    from app.services import pds_qbwc as desktop
    key = kind+':'+number
    with directory.profile(request) as (path, record):
        checks = record.get('number_checks', {})
        check = checks.get(key, {})
        from app.services import pds_desktop_posting as posting
        receipt = qb._load(posting.journal(request))['items'].get(key, {})
        if (receipt.get('id') == check_id and receipt.get('state') == 'created'
                and receipt.get('scope') == directory.company_scope(record)):
            posting.attach_check(record, receipt)
            check = record['number_checks'][key]
        scope = directory.company_scope(record)
        if (check.get('id') != check_id or check.get('state') not in ('matched','confirmed')
                or check.get('scope') != scope):
            raise HTTPException(409, 'Review the returned QuickBooks transaction first.')
        if check.get('recovery'):
            raise HTTPException(409, 'Use Fix QuickBooks link to review this correction.')
        result=save_checked_reference(request,record,kind,number,check,request.state.auth_user['id'],'office')
        desktop._store(path, record)
        return result


def save_checked_reference(request, record, kind, number, check, actor, method, *, replacing=None):
    key=kind+':'+number
    scope=directory.company_scope(record)
    old = numbering._references(request).get(key, {})
    if replacing is None and old and old.get('quickbooks_record_id') == check['txn'] and old.get('quickbooks_company_id') == scope and old.get('quickbooks_number') == check['reference']:
        check.update(state='confirmed', message='QuickBooks number confirmed.')
        return {'number':old['quickbooks_number']}
    source, current = source_and_check(request, record, kind, number, include_references="document_refs" in check, recovery=replacing is not None)
    if any(check.get(k) != value for k,value in current.items()):
        raise HTTPException(409, 'The document or account match changed. Review it again.')
    if kind == 'invoice' and shared_customer(request, record, current['party']) and check.get('matched_memo_number') != number and not check.get('matched_guid'):
        from app.services import pds_desktop_posting as posting
        receipt = qb._load(posting.journal(request))['items'].get(key, {})
        if not (receipt.get('scope') == scope and receipt.get('state') == 'created'
                and receipt.get('id') == check.get('id') and receipt.get('txn') == check.get('txn')
                and receipt.get('reference') == check.get('reference')):
            raise HTTPException(409, 'Shared payer. Check the Doorks invoice reference in the QuickBooks memo and run the lookup again.')
    details = {'job_id':str(source.get('job_id') or ''), 'source_hash':current['source_hash'], 'confirmed_by':actor, 'confirmation_method':method}
    if kind == 'invoice':
        folder = Path(request.app.state.data_dir) / 'pds_desktop_pdfs'
        folder.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=folder) as tmp:
            copy = Path(tmp) / 'invoice.pdf'
            request.app.state.documents_store._write_pdf(copy, kind, source, check['reference'], desktop_confirmed=True)
            sha = digest(copy.read_bytes())
            os.replace(copy, folder/(sha+'.pdf'))
        details.update(pdf_hash=current['pdf_hash'], numbered_pdf_sha256=sha)
    result = numbering._store_verified_reference(request, kind=kind, doorks_number=number, company_id=scope,
                quickbooks_id=check['txn'], quickbooks_number=check['reference'], checked_against_provider=True,
                source_details=details, replacing=replacing)
    check.update(state='confirmed', message='QuickBooks number confirmed.')
    return {'number':result['record']['quickbooks_number']}


def annotate(rows, kind, request):
    from app.services.pds_desktop_references import document_aliases
    aliases = document_aliases(request)
    refs = scoped_refs(request)
    key = 'number' if kind == 'invoice' else 'po_number'
    for row in rows:
        doc_key=kind+':'+str(row.get(key) or '')
        ref = refs.get(doc_key)
        if not ref and doc_key in aliases and (kind != 'invoice' or row.get('type') == 'invoice'):
            row['quickbooks_returned_number']=aliases[doc_key]['number']
        if ref and (kind != 'invoice' or row.get('type') == 'invoice'):
            changed = source_hash(kind, row) != ref.get('source_hash')
            row['quickbooks_number'] = ref['quickbooks_number']
            row['quickbooks_revision_changed'] = changed
    return rows
