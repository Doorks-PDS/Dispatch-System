"""Read-only PDS estimate/invoice activity from saved documents and send evidence.

Creating a PDF is not sending it. This report counts each numbered document once
in the month of its first recorded provider acceptance, using Pacific time. It
keeps older saved documents visible without manufacturing email history.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from app.services.pds_invoice_purpose import is_invoice_copy
from app.services.pds_roles import can_view_prices

from app.services import moses_pds_document_email as delivery


TIMEZONE = 'America/Los_Angeles'
LOCAL_ZONE = ZoneInfo(TIMEZONE)
KINDS = {'estimate': 'RE', 'invoice': 'JS'}
APPROVED_JOB_STATUSES = {'Dispatch', 'Parts on Order', 'Complete/Quote', 'Complete', 'Done'}


def _text(value):
    return ' '.join(value.split()) if isinstance(value, str) else ''


def _guard(request):
    if not getattr(request.state, 'auth_user', None):
        raise HTTPException(401, 'Sign in to view document activity')
    if (request.session.get('active_platform') != 'pds'
            or not can_view_prices(request)):
        raise HTTPException(403, 'PDS office access required')


def _configured_path(request, store, attribute, fallback):
    owner = getattr(request.app.state, store, None)
    value = getattr(owner, attribute, None)
    return Path(value) if value is not None else Path(request.app.state.data_dir) / fallback


def _read(path, label, default):
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return default
    except (OSError, ValueError, UnicodeDecodeError) as exc:
        raise HTTPException(503, f'{label} cannot be read; activity is unavailable') from exc


def _records(path, label, key):
    # These stores are initialized at application startup. Their disappearance
    # must not silently turn a populated business report into zero activity.
    data = _read(path, label, None)
    if (not isinstance(data, dict) or not isinstance(data.get(key), list)
            or any(not isinstance(row, dict) for row in data[key])):
        raise HTTPException(503, f'{label} is invalid; activity is unavailable')
    return data[key]


def _key(kind, number):
    kind = _text(kind).lower()
    number = _text(number).upper()
    if kind not in KINDS or not re.fullmatch(KINDS[kind] + r'[0-9]+', number):
        return None
    return kind, number


def _when(value, *, sending=False):
    raw = _text(value)
    if not raw:
        return None
    try:
        result = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    except ValueError:
        return None
    if result.tzinfo is None:
        if sending:
            # A provider timestamp without a zone cannot establish the send
            # month at the UTC/Pacific boundary.
            return None
        result = result.replace(tzinfo=LOCAL_ZONE)
    try:
        return result.astimezone(LOCAL_ZONE)
    except (OverflowError, ValueError):
        return None


def _boolean(value):
    if isinstance(value, bool):
        return value
    if value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        clean = value.strip().lower()
        if clean in ('true', 'yes', '1'):
            return True
        if clean in ('false', 'no', '0'):
            return False
    return None


def _linked_job(source, jobs):
    identifier = _text(source.get('job_id'))
    number = _text(source.get('job_number'))
    customer = _text(source.get('customer')).casefold()
    matches = [job for job in jobs if (
        (identifier and _text(job.get('id')) == identifier)
        or (not identifier and number and _text(job.get('job_number')).casefold() == number.casefold())
    )]
    if len(matches) != 1 or not customer:
        return None
    job = matches[0]
    if (_text(job.get('customer') or job.get('customer_name')).casefold() != customer
            or (number and _text(job.get('job_number')).casefold() != number.casefold())):
        return None
    return {
        'id': _text(job.get('id')), 'job_number': _text(job.get('job_number')),
        'customer': _text(job.get('customer') or job.get('customer_name')),
        'status': _text(job.get('status')),
        'address': _text(job.get('address') or job.get('job_address') or job.get('street_address')),
        'approved': _boolean(job.get('approved')), 'approved_at': _text(job.get('approved_at')),
        'estimate_number': _text(job.get('estimate_number') or job.get('estimate_no')),
        'sent_quote_number': _text(job.get('sent_quote_number')),
    }


def _approved(kind, number, job, approvals):
    if kind != 'estimate':
        return False
    override = approvals.get('estimate:' + number)
    if isinstance(override, dict) and 'approved' in override:
        explicit = _boolean(override['approved'])
        if explicit is None:
            raise HTTPException(503, 'Document approvals are invalid; activity is unavailable')
        return explicit
    if not job or number not in {
        _text(job.get('estimate_number')).upper(), _text(job.get('sent_quote_number')).upper()
    }:
        return False
    if job['approved'] is not None:
        return job['approved']
    return job['status'] in APPROVED_JOB_STATUSES


def _same_identity(document, snapshot):
    customer = _text(snapshot.get('customer')).casefold()
    return bool(customer and customer == _text(document.get('customer')).casefold()
                and _text(document.get('job_id')) == _text(snapshot.get('job_id'))
                and _text(document.get('job_number')).casefold() == _text(snapshot.get('job_number')).casefold())


def _safe_pdf(directory, number, filename):
    filename = _text(filename)
    if (not filename or Path(filename).name != filename or '/' in filename or '\\' in filename
            or Path(filename).suffix.lower() != '.pdf' or Path(filename).stem.upper() != number):
        return ''
    try:
        candidate = (directory / filename).resolve()
        return filename if candidate.parent == directory.resolve() and candidate.is_file() else ''
    except OSError:
        return ''


def read_approval_items(request, *, validate_rows=True):
    approval_data = _read(_configured_path(request, 'document_approvals_store', 'path', 'document_approvals.json'),
                          'Document approvals', {'items': {}})
    if (not isinstance(approval_data, dict) or not isinstance(approval_data.get('items'), dict)
            or (validate_rows and any(not isinstance(value, dict) for value in approval_data['items'].values()))):
        raise HTTPException(503, 'Document approvals are invalid; activity is unavailable')
    return approval_data['items']


def report(request, month):
    _guard(request)
    if not isinstance(month, str) or not re.fullmatch(r'[0-9]{4}-(0[1-9]|1[0-2])', month):
        raise HTTPException(422, 'Choose a valid month (YYYY-MM)')
    try:
        datetime.strptime(month, '%Y-%m')
    except ValueError as exc:
        raise HTTPException(422, 'Choose a valid month (YYYY-MM)') from exc

    # The normal calendar/approval/user getters normalize and write their files.
    # Reports deliberately read configured files without invoking those getters.
    documents = _records(_configured_path(request, 'documents_store', 'index_path', 'documents_index.json'),
                         'Saved documents', 'items')
    jobs = _records(_configured_path(request, 'calendar_store', 'path', 'calendar_jobs.json'),
                    'Saved jobs', 'jobs')
    users = _records(_configured_path(request, 'users_store', 'path', 'users.json'),
                     'Employee identities', 'items')
    approvals = read_approval_items(request, validate_rows=False)
    ledger = _read(Path(request.app.state.data_dir) / 'moses_pds_document_delivery_actions.json',
                   'Document send history', [])
    if (not isinstance(ledger, list) or any(not isinstance(row, dict)
            or not isinstance(row.get('snapshot'), dict) for row in ledger)):
        raise HTTPException(503, 'Document send history is invalid; activity is unavailable')
    directory = _configured_path(request, 'documents_store', 'dir', 'documents')
    warnings = Counter()

    names = defaultdict(set)
    for user in users:
        identifier, name = _text(user.get('id')), _text(user.get('name'))
        if identifier and name:
            names[identifier].add(name)
    verified_names = {identifier: next(iter(values)) for identifier, values in names.items() if len(values) == 1}

    by_document = defaultdict(list)
    for doc in documents:
        key = _key(doc.get('type'), doc.get('number'))
        if key:
            by_document[key].append(doc)
        elif _text(doc.get('type')).lower() in KINDS:
            warnings['number'] += 1
    by_attempt = defaultdict(list)
    for row in ledger:
        snap = row['snapshot']
        if is_invoice_copy(snap) and row.get('state') not in ('sending', 'uncertain'):
            continue
        if snap.get('workspace') not in (None, '', 'pds'):
            continue
        key = _key(snap.get('kind'), snap.get('number'))
        if key:
            by_attempt[key].append(row)
    provider_ids = {_text(row.get('provider_message_id')) for rows in by_attempt.values() for row in rows
                    if row.get('state') == 'sent' and _text(row.get('provider_message_id'))}
    invalid_providers = set()
    events = delivery._delivery_events(request, provider_ids, invalid_providers=invalid_providers)
    created_counts = Counter()

    # Unknown PDF files have no reliable document/creation metadata. Preserve
    # their presence as a warning, not an invented dated activity record.
    indexed_files = {_text(doc.get('filename')) for doc in documents}
    try:
        warnings['unindexed'] = sum(1 for path in directory.glob('*.pdf')
                                   if path.name not in indexed_files and _key(
                                       'estimate' if path.stem.upper().startswith('RE') else 'invoice', path.stem))
    except OSError as exc:
        raise HTTPException(503, 'Saved PDFs cannot be checked; activity is unavailable') from exc

    items = []
    for kind, number in sorted(set(by_document) | set(by_attempt)):
        docs = by_document[(kind, number)]
        attempts = by_attempt[(kind, number)]
        # Duplicate import rows must not turn one official document into several
        # employee accomplishments. Retain the latest saved metadata for display.
        doc = max(docs, key=lambda value: (_text(value.get('updated_at') or value.get('created_at')),
                                          _text(value.get('filename'))), default=None)
        if doc:
            saved = _when(doc.get('created_at'))
            if saved and saved.strftime('%Y-%m') == month:
                created_counts[kind] += 1
        if len(docs) > 1:
            warnings['duplicates'] += 1
        accepted = [row for row in attempts if row.get('state') == 'sent' and _text(row.get('provider_message_id'))]
        if any(row.get('state') == 'sent' and not _text(row.get('provider_message_id')) for row in attempts):
            warnings['acceptance'] += 1
        dated = [(row, _when(row.get('completed_at'), sending=True)) for row in accepted]
        if accepted and any(stamp is None for _, stamp in dated):
            warnings['send_date'] += 1
            continue
        sent = bool(accepted)
        first = min(dated, key=lambda pair: pair[1])[0] if sent else None
        if sent:
            # A number can be reimported or its live metadata edited after send.
            # The immutable receipt owns the customer/job identity of that send.
            matching = [candidate for candidate in docs if _same_identity(candidate, first['snapshot'])]
            if len(matching) != len(docs):
                warnings['identity'] += 1
            doc = max(matching, key=lambda value: (_text(value.get('updated_at') or value.get('created_at')),
                                                  _text(value.get('filename'))), default=None)
            source = dict(first['snapshot'])
            if doc:
                for field in ('completed_by', 'created_by', 'created_at'):
                    source[field] = doc.get(field)
            activity_at = _text(first.get('completed_at'))
            activity_date = _when(activity_at, sending=True)
        else:
            source = doc or {}
            activity_at = _text(source.get('created_at'))
            activity_date = _when(activity_at)
            if activity_date is None:
                warnings['saved_date'] += 1
                continue
        if activity_date.strftime('%Y-%m') != month:
            continue

        job = _linked_job(source, jobs)
        employee = _text(source.get('completed_by') or source.get('created_by'))
        if not employee:
            ordered = ([first] if first else []) + sorted(attempts, key=lambda value: _text(value.get('requested_at')))
            for attempt in ordered:
                for field in ('requested_by', 'decided_by'):
                    employee = verified_names.get(_text(attempt.get(field)), '')
                    if employee:
                        break
                if employee:
                    warnings['attribution'] += 1
                    break
        employee = employee or 'Unassigned'
        filename = _safe_pdf(directory, number, doc.get('filename') if doc else '')
        if not filename:
            warnings['pdf'] += 1
        state, delivery_status = 'saved', 'not_confirmed'
        if sent:
            # First acceptance determines the document's activity month. The
            # latest accepted attempt determines its current delivery badge;
            # a late event for an older email must not hide a newer failure.
            same_receipt = [pair for pair in dated if pair[0] is first
                            or _same_identity(pair[0]['snapshot'], first['snapshot'])]
            if len(same_receipt) != len(dated):
                warnings['receipt_identity'] += 1
            latest, _ = max(same_receipt, key=lambda pair: pair[1])
            provider = _text(latest.get('provider_message_id'))
            event = events.get(provider, {})
            # Status-only provider checks have an explicit null event date.
            # A webhook, in contrast, must have a reliable timestamp. Never
            # treat the date of either observation as the date of acceptance.
            event_at = event.get('delivery_event_at')
            if provider in invalid_providers or (event_at is not None and _when(event_at, sending=True) is None):
                warnings['delivery'] += 1
                event = {}
            state = 'sent'
            delivery_status = _text(event.get('delivery_status')) or 'accepted_by_provider'
        elif attempts:
            latest = max(attempts, key=lambda value: _text(value.get('requested_at')))
            state = _text(latest.get('state'))
            if state == 'sent':
                state = 'send_unconfirmed'
            if state in ('not_sent', 'not_sent_confirmed'):
                delivery_status = 'not_sent'
        approval_key = 'estimate:' + number if kind == 'estimate' else ''
        override = approvals.get(approval_key, {})
        if approval_key and (not isinstance(override, dict)
                             or ('approved' in override and _boolean(override['approved']) is None)):
            # Do not infer approval from a job or offer an overwrite when its
            # explicit approval cannot be read. Other documents remain usable.
            approval_key, approved = '', False
            warnings['approval'] += 1
        else:
            approved = _approved(kind, number, job, approvals)
        items.append({
            'kind': kind, 'number': number, 'filename': filename,
            'customer': _text(source.get('customer')), 'employee': employee,
            'job_id': job['id'] if job else '',
            'job_number': job['job_number'] if job else _text(source.get('job_number')),
            'address': job['address'] if job else '',
            'created_at': _text(source.get('created_at')),
            'activity_at': activity_at, 'activity_date': activity_date.date().isoformat(),
            'sent': sent, 'sent_at': activity_at if sent else '',
            'delivery_status': delivery_status, 'state': state, 'linked_job': job,
            'approval_key': approval_key, 'approved': approved,
            'activity_basis': 'sent' if sent else 'saved',
        })
    items.sort(key=lambda item: (item['activity_date'], item['number']), reverse=True)
    warning_text = {
        'number': 'saved documents have no usable document number and are excluded.',
        'unindexed': 'PDFs lack saved metadata; their dates and employees cannot be established.',
        'duplicates': 'duplicate document numbers are counted once.',
        'identity': 'saved document identities differ from their send receipts; the receipt identity is retained.',
        'receipt_identity': 'document numbers have conflicting send identities; only the first identity is reported.',
        'delivery': 'emails have invalid delivery evidence. Only provider acceptance is shown for them.',
        'approval': 'estimate approvals need review and are excluded from approved totals.',
        'acceptance': 'send records lack provider acceptance and are not counted as sent.',
        'send_date': 'sent documents have no reliable send date and are excluded from monthly totals.',
        'saved_date': 'saved documents have no reliable creation date and are excluded from this month.',
        'attribution': 'documents use the email employee because Prepared By is blank.',
        'pdf': 'listed documents have no verified matching PDF available.',
    }
    return {
        'month': month, 'timezone': TIMEZONE, 'items': items,
        'created_counts': {kind: created_counts[kind] for kind in KINDS},
        'totals': {
            'estimates_sent': sum(item['kind'] == 'estimate' and item['sent'] for item in items),
            'invoices_sent': sum(item['kind'] == 'invoice' and item['sent'] for item in items),
            'estimates_approved': sum(item['kind'] == 'estimate' and item['approved'] for item in items),
            'saved_unconfirmed': sum(not item['sent'] for item in items),
        },
        'dashboard_warnings': [f'{warnings[key]} {message}' for key, message in warning_text.items()
                               if warnings[key] and key not in {'unindexed', 'attribution', 'pdf'}],
        'warnings': [f'{warnings[key]} {message}' for key, message in warning_text.items() if warnings[key]],
    }
