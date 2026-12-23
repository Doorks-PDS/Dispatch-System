"""QuickBooks Desktop company verification. Read-only company, directory and transaction verification."""
from datetime import datetime, timezone
import hashlib
import hmac
import ntpath
import os
from pathlib import Path
import secrets
import sqlite3
from string import ascii_letters
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from app.services import pds_quickbooks_bridge as qb
from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_numbers as numbers
from app.services import pds_desktop_items as items
from app.services import pds_desktop_posting as posting
from app.services import pds_work_order_header as work_header
from app.services import pds_desktop_invoice_terms as invoice_terms
from app.services.pds_qbo_connection import DEFAULT_SESSION_SECRET, _durable_path

OWNER = UUID('ab8d1fc2-97b4-4f6a-8828-afd08c3d7550')
INTUIT = 'http://developer.intuit.com/'
SOAP = 'http://schemas.xmlsoap.org/soap/envelope/'
LIMIT = 1024 * 1024
SESSION_SECONDS = 600
QUERY = ('<?xml version="1.0"?><?qbxml version="13.0"?>'
         '<QBXML><QBXMLMsgsRq onError="stopOnError"><CompanyQueryRq requestID="1">'
         '<IncludeRetElement>CompanyName</IncludeRetElement>'
         '<IncludeRetElement>LegalCompanyName</IncludeRetElement>'
         '</CompanyQueryRq></QBXMLMsgsRq></QBXML>')
EXPIRED = 'This verification session ended. Choose Update Selected again.'
WRONG_FILE = 'In QuickBooks Hub, save the company file path shown by F2 on the Web Connector computer, then retry.'
NO_ACCESS = 'QuickBooks could not open the registered file. Check its path and local app authorization.'
BAD_RESPONSE = 'QuickBooks did not return a successful company-name response.'


def _path(request):
    return Path(request.app.state.data_dir) / 'pds_quickbooks_desktop.json'


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _origin():
    value = (os.getenv('PDS_QBWC_PUBLIC_URL') or os.getenv('RENDER_EXTERNAL_URL') or '').strip()
    try:
        url = urlsplit(value)
        if (url.scheme == 'https' and url.hostname and not url.username and not url.password
                and url.path in ('', '/') and not url.query and not url.fragment and url.port in (None, 443)
                and not any(c.isspace() or c in '\\<>"' for c in value)):
            return 'https://' + url.netloc
    except ValueError:
        pass
    return ''


def _setup_issue(request):
    secret = os.getenv('DOORKS_SESSION_SECRET', '')
    if len(secret) < 32 or secret == DEFAULT_SESSION_SECRET:
        return 'Set DOORKS_SESSION_SECRET in Render to a strong, stable secret of at least 32 characters.'
    if not _origin():
        return 'Set PDS_QBWC_PUBLIC_URL to the public HTTPS origin of this Doorks service.'
    if os.getenv('RENDER'):
        try:
            _durable_path(request)
        except HTTPException as exc:
            return str(exc.detail)
    return ''


def _guard(request):
    qb._admin(request)
    _check_configuration(request)


def _check_configuration(request):
    if qb._mode(request) != 'desktop':
        raise HTTPException(409, 'Select and save QuickBooks Desktop first.')
    issue = _setup_issue(request)
    if issue:
        raise HTTPException(503, issue)


def _company_file(value):
    value = value.strip()
    drive, tail = ntpath.splitdrive(value)
    local_drive = len(drive) == 2 and drive[0] in ascii_letters and drive[1] == ':'
    network_share = drive.startswith('\\\\') and drive.count('\\') == 3
    path = tail[1:] if local_drive else value[2:]
    if (not (local_drive or network_share) or not tail.startswith('\\') or not tail.lower().endswith('.qbw')
            or any(part in ('', '.', '..') for part in path.split('\\'))
            or any(ord(c) < 32 or c in '/:*?"<>|' for c in path)):
        raise HTTPException(422, 'Enter the full drive or network path ending in .QBW shown by QuickBooks F2.')
    return value


def _store(path, record):
    qb._save(path, {'version': 1, 'items': record})


def status(request):
    qb._admin(request)
    issue = _setup_issue(request)
    record = {} if issue else qb._load(_path(request))['items']
    if record and record['origin'] != _origin():
        issue = 'The service address changed. Disconnect and create a new connector profile.'
    scope = directory.company_scope(record) if record.get('verified_at') and not issue else ''
    from app.services import pds_desktop_waiting as waiting
    postings = posting.summary(request, record)
    return {'invoice_terms':invoice_terms.summary(record), 'awaiting_matches':waiting.summary(record, scope, postings), 'configured': bool(record), 'company_scope': scope, 'setup_issue': issue,
            'file': record.get('file', ''), 'company': record.get('company', ''),
            'item_catalog': items.status(record), 'postings': postings, 'directory': directory.summary(record), 'number_checks': numbers.status(record),
            'verified_at': record.get('verified_at', ''), 'error': record.get('error', '')}


def _issue_password(path, record):
    password = secrets.token_urlsafe(27)
    record['password_hash'] = _digest(password)
    record.pop('session', None)
    _store(path, record)
    return {'password': password}


def pair(request, company_file):
    _guard(request)
    target = _company_file(company_file)
    path = _path(request)
    with qb._lock(path):
        if qb._load(path)['items']:
            raise HTTPException(409, 'An office connector is already paired. Disconnect it to replace it.')
        return _issue_password(path, {'file': target, 'username': 'pds-' + uuid4().hex, 'origin': _origin()})


def _profile_file_id(record):
    # Older pairings derived the installed FileID from the original path.
    return record.get('file_id') or '{' + str(uuid5(OWNER, ntpath.normcase(record['file']))) + '}'


def update_company_file(request, company_file, previous_file):
    _guard(request)
    target = _company_file(company_file)
    path = _path(request)
    with qb._lock(path):
        record = qb._load(path)['items']
        if not record or record['origin'] != _origin():
            raise HTTPException(409, 'Refresh QuickBooks Hub to see the current connector setup.')
        current = ntpath.normcase(record['file'])
        if current == ntpath.normcase(target):
            return {'file': record['file']}
        if current != ntpath.normcase(previous_file):
            raise HTTPException(409, 'The saved path changed. Click Check result before saving again.')
        record['file_id'] = _profile_file_id(record)
        record['file'] = target
        for key in ('session', 'company', 'verified_at', 'error', 'directory', 'directory_requested', 'number_checks', 'items_requested', 'item_catalog', 'awaiting_matches', 'invoice_terms'):
            record.pop(key, None)
        _store(path, record)
    return {'file': target}


def reset_password(request):
    _guard(request)
    path = _path(request)
    with qb._lock(path):
        record = qb._load(path)['items']
        if not record:
            raise HTTPException(409, 'Create the office connector first.')
        if record['origin'] != _origin():
            raise HTTPException(409, 'The connector address has changed. Create a new profile.')
        return _issue_password(path, record)


def disconnect(request):
    _guard(request)
    path = _path(request)
    with qb._lock(path):
        _store(path, {})
    return {'disconnected': True}


def profile(request):
    _guard(request)
    record = qb._load(_path(request))['items']
    if not record:
        raise HTTPException(409, 'Create the office connector first.')
    root = ET.Element('QBWCXML')
    origin = record['origin']
    # Web Connector writes its FileID to the company file during registration.
    # Desktop only receives a transaction after the office queues an individual handoff.
    values = [('AppName', 'Doorks PDS Company Verification'), ('AppID', ''),
              ('AppURL', origin + '/pds-quickbooks/desktop/service'),
              ('AppDescription', 'Verify the PDS QuickBooks company name.'),
              ('AppSupport', origin + '/pds-quickbooks/desktop/help'), ('UserName', record['username']),
              ('OwnerID', '{' + str(OWNER) + '}'),
              ('FileID', _profile_file_id(record)),
              ('QBType', 'QBFS'), ('IsReadOnly', 'false'), ('PersonalDataPref', 'pdpNotNeeded')]
    for name, value in values:
        ET.SubElement(root, name).text = value
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def _parse_xml(data):
    if isinstance(data, bytes):
        data = data.decode('utf-8-sig')
    if len(data) > LIMIT or '<!' in data or '\0' in data:
        raise ValueError('Invalid XML document')
    return ET.fromstring(data)


def _company_name(data):
    root = _parse_xml(data)
    rows = root.findall('./QBXMLMsgsRs/CompanyQueryRs')
    if root.tag != 'QBXML' or len(rows) != 1:
        return ''
    row = rows[0]
    if row.get('statusCode') != '0' or row.get('requestID') != '1' or len(row.findall('CompanyRet')) != 1:
        return ''
    return (row.findtext('CompanyRet/CompanyName') or row.findtext('CompanyRet/LegalCompanyName') or '').strip()[:255]


from app.services import pds_native_receivables as receivables, pds_native_purchase_orders as payables, pds_native_estimates as estimates, pds_native_supplier_bills as supplier_bills
from decimal import InvalidOperation
from app.services import pds_desktop_masters as masters
from app.services import pds_po_receipt_sync as receipts


def _refresh_catalogs(request, record, session):
    # Refresh previously imported lists after transaction work, at most once per session.
    scope = directory.company_scope(record)
    for kind, snapshot in (("items", items.status(record)), ("directory", directory.summary(record))):
        if not snapshot.get("run") or session.get("refreshed_" + kind):
            continue
        try:
            age = time.time() - datetime.fromisoformat(snapshot["updated_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            age = 900
        if age < 900:
            continue
        session["refreshed_" + kind] = True
        if kind == "items":
            record["items_requested"] = scope
            return items.start_pending(request, record, session)
        record["directory_requested"] = scope
        directory.start(request, record, session)
        return True
    return False


def _next_work(request, record, session):
    # Resolve any lost item receipts before checking documents that depend on them.
    if session.get("run") and session["run"] != session.get("reconciled_run"):
        masters.recover_issued(request, record, session["run"])
        session["reconciled_run"] = session["run"]
    if items.start_pending(request, record, session):
        return True
    from app.services import pds_desktop_waiting as waiting
    waiting.recheck(request, record, session)
    return (numbers.start(record, session) or invoice_terms.start(record, session)
            or posting.start(request, record, session) or masters.start(request, record, session)
            or _refresh_catalogs(request, record, session) or receivables.start(record, session))


def _rpc(request, method, args):
    if method in ('serverVersion', 'getServerVersion'):
        return '6.21'
    if method == 'clientVersion':
        return ''
    unauthorized = {'authenticate': ['', 'nvu'], 'closeConnection': 'Done', 'connectionError': 'done',
                    'sendRequestXML': '', 'receiveResponseXML': '-1', 'getLastError': EXPIRED}
    if method not in unauthorized:
        raise ValueError('Unknown Web Connector method')
    path = _path(request)
    if qb._mode(request) != 'desktop' or _setup_issue(request) or not path.is_file():
        return unauthorized[method]
    with qb._lock(path):
        record = qb._load(path)['items']
        if not record or record.get('origin') != _origin():
            return unauthorized[method]
        now = time.time()
        session = record.get('session', {})
        if method == 'authenticate':
            if not (hmac.compare_digest(_digest(args.get('strPassword', '')), record['password_hash'])
                    and hmac.compare_digest(args.get('strUserName', '').encode(), record['username'].encode())):
                return unauthorized[method]
            if session.get('expires', 0) > now and session.get('stage') in ('new', 'requested', 'page_ready', 'page_requested', 'lookup_ready', 'lookup_requested',
                    'terms_check_ready', 'terms_check_requested', 'terms_mod_ready', 'terms_mod_requested',
                    'post_header_ready', 'post_header_requested', 'post_check_ready', 'post_check_requested', 'post_add_ready', 'post_add_requested', 'master_check_ready', 'master_check_requested', 'master_add_ready', 'master_add_requested', 'balance_ready', 'balance_requested', 'ar_ready', 'ar_requested', 'ap_ready', 'ap_requested', 'estimate_ready', 'estimate_requested', 'bill_ready', 'bill_requested', 'receipt_query_ready', 'receipt_query_requested', 'receipt_add_ready', 'receipt_add_requested'):
                return ['', 'none']
            ticket = str(uuid4())
            record['session'] = {'token': _digest(ticket), 'expires': now + SESSION_SECONDS, 'stage': 'new'}
            _store(path, record)
            return [ticket, record['file']]
        if (session.get('expires', 0) <= now
                or not hmac.compare_digest(session.get('token', ''), _digest(args.get('ticket', '')))):
            return unauthorized[method]
        if method == 'closeConnection':
            record.pop('session')
            _store(path, record)
            return 'Done'
        if method == 'getLastError':
            return record.get('error') or 'No additional requests.'
        if method == 'connectionError':
            record['error'] = NO_ACCESS
            session['stage'] = 'failed'
            _store(path, record)
            return 'done'
        if method == 'sendRequestXML':
            if session['stage'] not in ('new', 'requested', 'page_ready', 'page_requested', 'lookup_ready', 'lookup_requested',
                    'terms_check_ready', 'terms_check_requested', 'terms_mod_ready', 'terms_mod_requested',
                    'post_header_ready', 'post_header_requested', 'post_check_ready', 'post_check_requested', 'post_add_ready', 'post_add_requested', 'master_check_ready', 'master_check_requested', 'master_add_ready', 'master_add_requested', 'balance_ready', 'balance_requested', 'ar_ready', 'ar_requested', 'ap_ready', 'ap_requested', 'estimate_ready', 'estimate_requested', 'bill_ready', 'bill_requested', 'receipt_query_ready', 'receipt_query_requested', 'receipt_add_ready', 'receipt_add_requested'):
                return ''
            if ntpath.normcase(args.get('strCompanyFileName', '')) != ntpath.normcase(record['file']):
                record['error'] = WRONG_FILE
                session['stage'] = 'failed'
                _store(path, record)
                return ''
            session['expires'] = now + SESSION_SECONDS
            # Skip locally blocked records in this poll. Never repeat an issued Add.
            while session['stage'].startswith(('terms_', 'bill_', 'estimate_', 'ap_', 'ar_', 'receipt_', 'master_', 'balance_', 'post_', 'page_', 'lookup_')):
                stage = session['stage']
                if stage.startswith('terms_'):
                    xml = invoice_terms.transmit(request, record, session)
                elif stage.startswith('bill_'):
                    xml=supplier_bills.query(session)
                elif stage.startswith('estimate_'):
                    xml=estimates.query(session)
                elif stage.startswith('ap_'):
                    xml=payables.query(session)
                elif stage.startswith('ar_'):
                    xml=receivables.query(session)
                elif stage.startswith('receipt_'):
                    xml = receipts.transmit(record, session)
                elif stage.startswith(('master_', 'balance_')):
                    xml = masters.transmit(request, record, session)
                elif stage == 'post_header_requested':
                    return ''
                elif stage == 'post_header_ready':
                    xml = work_header.transmit(request,record,session)
                elif stage.startswith('post_'):
                    if stage == 'post_add_requested':
                        return ''
                    xml = posting.transmit(request, record, session)
                else:
                    lookup = stage.startswith('lookup_')
                    session['stage'] = 'lookup_requested' if lookup else 'page_requested'
                    xml = numbers.query(session) if lookup else directory.query(session)
                if xml or session['stage'] != 'verified' or not _next_work(request, record, session):
                    _store(path, record)
                    return xml
            session['stage'] = 'requested'
            _store(path, record)
            return QUERY
        if session['stage'] == 'verified':
            return '100'
        response = args.get('response', '')
        digest = _digest(response)
        if session.get('last_response') == digest and not args.get('hresult') and session.get('stage') != 'failed':
            return session['last_progress']
        if session['stage'] in ('ar_requested','ap_requested','estimate_requested','bill_requested'):
            stage=session['stage']
            try:
                if args.get('hresult'):
                    raise ValueError('Desktop transaction query failed')
                module={"bill_requested":supplier_bills,"ap_requested":payables,"estimate_requested":estimates,"ar_requested":receivables}[stage]
                progress=module.consume(request,record,session,_parse_xml(response))
                if stage=='estimate_requested' and progress=='100':
                    supplier_bills.start(session)
                    progress='99'
                elif stage=='ap_requested' and progress=='100':
                    request.state.completed_purchase_scope = directory.company_scope(record)
                    estimates.start(session)
                    progress='99'
                elif stage=='ar_requested' and progress=='100':
                    payables.start(session)
                    progress='98'
            except (ET.ParseError, ValueError, InvalidOperation, sqlite3.DatabaseError):
                record['error']={'bill_requested':'Supplier bill','ap_requested':'Purchase order','ar_requested':'Receivables','estimate_requested':'Estimate'}[stage]+' refresh did not finish. The prior complete list is available. Run Update Selected again.'
                session['stage']='failed'
                progress='-1'
            session.update(last_response=digest,last_progress=progress,expires=now+SESSION_SECONDS)
            _store(path,record)
            return progress
        if session['stage'] in ('receipt_query_requested','receipt_add_requested'):
            progress=receipts.consume(request,record,session,response,args.get('hresult'))
            if progress=='100' and _next_work(request, record, session):
                progress='90'
            session.update(last_response=digest,last_progress=progress,expires=now+SESSION_SECONDS)
            _store(path,record)
            return progress
        if session['stage'] in ('master_check_requested','master_add_requested','balance_requested'):
            progress = masters.consume(request,record,session,response,args.get('hresult'))
            if progress == '100':
                session["resolved_master"] = digest
            if progress == '100' and _next_work(request, record, session):
                progress = '90'
            session.update(last_response=digest,last_progress=progress,expires=now+SESSION_SECONDS)
            _store(path,record)
            return progress
        if session['stage'] in ('post_header_requested','post_check_requested','post_add_requested','terms_check_requested','terms_mod_requested'):
            module = (work_header if session['stage']=='post_header_requested' else
                      invoice_terms if session['stage'].startswith('terms_') else posting)
            progress = module.consume(request, record, session, response, args.get('hresult'))
            if progress == '100' and _next_work(request, record, session):
                progress = '90'
            session.update(last_response=digest, last_progress=progress, expires=now + SESSION_SECONDS)
            _store(path, record)
            return progress
        if session['stage'] in ('page_requested', 'lookup_requested'):
            try:
                if args.get('hresult'):
                    raise ValueError('Desktop query failed')
                root = _parse_xml(response)
                if session['stage'] == 'lookup_requested':
                    progress = numbers.consume(record, session, root)
                else:
                    progress = directory.consume(request, record, session, root)
                if progress == '100' and _next_work(request, record, session):
                    progress = '90'
                session.update(last_response=digest, last_progress=progress, expires=now + SESSION_SECONDS)
            except (ET.ParseError, ValueError, sqlite3.DatabaseError):
                record['error'] = 'Desktop lookup did not complete. Check the Web Connector log and retry Update Selected.'
                session['stage'] = 'failed'
                progress = '-1'
            _store(path, record)
            return progress
        if session['stage'] != 'requested':
            return '-1'
        try:
            name = '' if args.get('hresult') else _company_name(args.get('response', ''))
        except (ET.ParseError, ValueError):
            name = ''
        if name:
            session["ar_skip"] = not record.get("verified_at")
            record.update(company=name, verified_at=datetime.now(timezone.utc).isoformat(), error='')
            if record.get('directory_requested') == directory.company_scope(record):
                directory.start(request, record, session)
                session.update(last_response=digest, last_progress='1')
                _store(path, record)
                return '1'
            if _next_work(request, record, session):
                session.update(last_response=digest, last_progress='90')
                _store(path, record)
                return '90'
            session['stage'] = 'verified'
        else:
            record['error'] = BAD_RESPONSE
            session['stage'] = 'failed'
        _store(path, record)
        return '100' if name else '-1'


def exchange(request, payload):
    doc = _parse_xml(payload)
    body = doc.find(f'{{{SOAP}}}Body')
    if doc.tag != f'{{{SOAP}}}Envelope' or body is None or len(body) != 1:
        raise ValueError('Invalid SOAP envelope')
    operation = body[0]
    if not operation.tag.startswith('{' + INTUIT + '}'):
        raise ValueError('Invalid SOAP operation')
    method = operation.tag.split('}', 1)[1]
    args = {}
    for child in operation:
        key = child.tag.removeprefix('{' + INTUIT + '}')
        if len(child) or '{' in key or key in args:
            raise ValueError('Invalid SOAP parameter')
        args[key] = child.text or ''
    value = _rpc(request, method, args)
    envelope = ET.Element(f'{{{SOAP}}}Envelope')
    response_body = ET.SubElement(envelope, f'{{{SOAP}}}Body')
    response = ET.SubElement(response_body, method + 'Response', {'xmlns': INTUIT})
    result = ET.SubElement(response, method + 'Result')
    if isinstance(value, list):
        for part in value:
            ET.SubElement(result, 'string').text = part
    else:
        result.text = value
    return ET.tostring(envelope, encoding='utf-8', xml_declaration=True)
