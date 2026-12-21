"""One SDC expenditure view over existing stores, with explicit reviewed writes.

Legacy records are projected read-only. Only provenance identities suppress an
older copy; equal dates, merchants and amounts do not identify a transaction.
Documents are evidence, never additional expenditures or bank balances.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app.services import sdc_payers

CENT = Decimal('0.01')
MAX_AMOUNT = Decimal('999999999.99')
SCOPES = {'business', 'personal', 'unclassified'}
FINANCIAL_DOCUMENTS = {'receipt', 'statement', 'vendor_bill', 'other'}
PROTECTED = {'legacy_saddleback_key', 'legacy_saddleback_id', 'legacy_record_type',
             'migrated_at', 'creation_request_id', 'creation_fingerprint', 'document_links'}
EDITABLE = {'date', 'amount', 'vendor', 'category', 'description', 'person_id',
            'expense_scope', 'payment_method', 'reference', 'notes', 'document_id',
            'document_line_id', 'source_order_id', 'legacy_key', 'request_id'}


def guard(request):
    from app.routers.workspaces import guard as workspace_guard
    workspace_guard(request, 'sdc', 'expenses')


def paths(request):
    root = Path(request.app.state.data_dir)
    legacy_store = getattr(request.app.state, 'saddleback_store', None)
    legacy = Path(getattr(legacy_store, 'path', root / 'saddleback_data.json'))
    return root / 'business_workspaces/sdc/expenses.json', legacy, root / 'document_vault/sdc/records.json'


def read_json(path, default, label):
    """Do not use legacy store methods that rewrite files during get/list."""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError, UnicodeError) as exc:
        raise HTTPException(409, label + ' could not be read safely; existing records were left unchanged') from exc


def read_sources(request):
    current_path, legacy_path, vault_path = paths(request)
    current = read_json(current_path, [], 'SDC expenses')
    legacy = read_json(legacy_path, {}, 'Historical SDC records')
    documents = read_json(vault_path, [], 'SDC document index')
    if not isinstance(current, list) or not isinstance(legacy, dict) or not isinstance(documents, list):
        raise HTTPException(409, 'An SDC source has an invalid structure; no records were changed')
    if any(not isinstance(legacy.get(kind, []), list) for kind in ('expenses', 'purchases')):
        raise HTTPException(409, 'Historical SDC spending has an invalid structure; no records were changed')
    return current, legacy, documents


def text(value, limit=4000):
    return str(value if value is not None else '').strip()[:limit]


def money(value):
    if isinstance(value, bool) or value is None or not str(value).strip():
        return None
    try:
        amount = Decimal(str(value).strip())
        if not amount.is_finite() or abs(amount) > MAX_AMOUNT or amount != amount.quantize(CENT):
            return None
        return amount.quantize(CENT)
    except (InvalidOperation, ValueError, TypeError):
        return None


def money_text(value):
    return format(value, '.2f')


def expense_date(value):
    raw = text(value, 80)
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:T.*)?', raw):
            return ''
        return date.fromisoformat(raw[:10]).isoformat()
    except ValueError:
        return ''


def legacy_key(kind, row):
    # Match the existing explicit migration exactly, including its no-ID fallback.
    from app.routers.saddleback import _sdc_legacy_key
    return _sdc_legacy_key(kind, row)


def people(request):
    return sdc_payers.roster(getattr(request.state, 'auth_user', None) or {})


def raw_links(row):
    links = []
    for entry in row.get('document_links', []) if isinstance(row.get('document_links'), list) else []:
        if isinstance(entry, dict) and text(entry.get('document_id')):
            value = {'document_id': text(entry['document_id'], 200), 'document_line_id': text(entry.get('document_line_id'), 200)}
            if value not in links:
                links.append(value)
    if text(row.get('document_id')):
        value = {'document_id': text(row['document_id'], 200), 'document_line_id': text(row.get('document_line_id'), 200)}
        if value not in links:
            links.append(value)
    return links


def normalized(row, source, kind, index, known_people):
    amount = money(row.get('amount'))
    original_date = row.get('transaction_date') or row.get('date')
    when = expense_date(original_date)
    codes, issues = [], []
    def issue(code, message):
        codes.append(code); issues.append(message)
    if amount is None:
        issue('invalid_amount', 'Amount is missing or invalid; excluded from totals.')
    if not when:
        issue('undated', 'Transaction date is missing or invalid; no upload date is substituted.')
    if row.get('atlas_ticket_id') and text(row.get('category')) in ('', 'Uncategorized'):
        issue('missing_category', 'Choose an expense category.')
    identifier = sdc_payers.saved_payer(text(row.get('person_id'), 200), row.get('person_name'))
    if identifier == 'unassigned':
        issue('unassigned', 'Person is unassigned.')
    person = known_people.get(identifier, {'name': text(row.get('person_name')) or 'Unassigned'})
    key = legacy_key(kind, row) if source == 'legacy' else text(row.get('legacy_saddleback_key'))
    record_id = text(row.get('id'), 220)
    if source == 'legacy' and not record_id:
        issue('legacy_missing_id', 'Historical source has no record ID; its exact source fingerprint is retained for review.')
    elif source == 'workspace' and key and 'legacy_saddleback_id' in row and not text(row.get('legacy_saddleback_id')):
        issue('legacy_missing_id', 'Historical source has no record ID; its exact source fingerprint is retained for review.')
    if source == 'workspace' and not record_id:
        issue('missing_id', 'Saved expense has no record ID; review is required before editing.')
    scope = text(row.get('expense_scope'))
    if scope not in SCOPES:
        scope = 'unclassified'
    return {'id': ('legacy:' + key) if key else ('workspace:' + (record_id or 'row-' + str(index))),
            'record_id': record_id if source == 'workspace' else '', 'source': source,
            'source_collection': kind, 'legacy_key': key, 'date': when, 'original_date': text(original_date, 80),
            'vendor': text(row.get('vendor'), 300), 'category': text(row.get('category'), 200) or 'Uncategorized',
            'category_reviewed_at': text(row.get('category_reviewed_at'), 50),
            'description': text(row.get('description') or row.get('item'), 1000),
            'amount': money_text(amount) if amount is not None else None,
            'person_id': identifier, 'person_name': person['name'], 'expense_scope': scope,
            'payment_method': text(row.get('payment_method'), 160), 'reference': text(row.get('reference'), 200),
            'notes': text(row.get('notes')), 'source_order_id': text(row.get('source_order_id'), 200),
            'document_id': text(row.get('document_id'), 200), 'document_line_id': text(row.get('document_line_id'), 200),
            'document_links': raw_links(row), 'authorization_status': text(row.get('authorization_status'), 100),
            'issues': issues, 'issue_codes': codes, 'conflict': False,
            'editable': bool(record_id or source == 'legacy'), 'duplicate_record_ids': [],
            'po_id': text(row.get('po_id')), 'po_number': text(row.get('po_number')),
            'atlas_ticket_id': text(row.get('atlas_ticket_id')), 'source_record_id': record_id, 'source_index': index}


def canonical_rows(current, legacy, known_people):
    groups, issues = {}, []
    for source, kind, rows in [('workspace', 'expenses', current), ('legacy', 'expenses', legacy.get('expenses', [])), ('legacy', 'purchases', legacy.get('purchases', []))]:
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                issues.append(f'{source} {kind} row {index + 1} is not a record; it needs review.')
                continue
            item = normalized(row, source, kind, index, known_people)
            groups.setdefault(item['id'], []).append(item)
    result, deduplicated = [], 0
    for identity, all_copies in groups.items():
        current_copies = [row for row in all_copies if row['source'] == 'workspace']
        candidates = current_copies or all_copies
        # An explicit current copy represents its historical source, even after
        # that copy is edited. Multiple competing current copies are ambiguous.
        candidates = sorted(candidates, key=lambda row: (row['source_record_id'], row['source_index']))
        chosen = dict(candidates[0])
        chosen['issues'], chosen['issue_codes'] = list(chosen['issues']), list(chosen['issue_codes'])
        deduplicated += len(all_copies) - 1
        signature = lambda row: tuple(row[key] for key in ('date', 'amount', 'person_id', 'expense_scope', 'vendor', 'category'))
        historical = [row for row in all_copies if row['source'] == 'legacy']
        ambiguous_history = len(historical) > 1 and (
            len({signature(row) for row in historical}) > 1 or
            any('legacy_missing_id' in row['issue_codes'] for row in historical))
        if len(candidates) > 1 or ambiguous_history:
            chosen['duplicate_record_ids'] = [row['record_id'] for row in candidates if row['record_id']]
            conflict = len({signature(row) for row in candidates}) > 1 or ambiguous_history
            # Identical no-ID rows may be two genuine purchases. Fingerprints
            # alone cannot prove otherwise, so exclude this ambiguous group.
            if not current_copies and any('legacy_missing_id' in row['issue_codes'] for row in candidates):
                conflict = True
            if conflict:
                chosen.update(conflict=True, amount=None, editable=False)
                chosen['issue_codes'].append('conflict')
                chosen['issues'].append('Copies of this source disagree or lack a unique identity; excluded from totals until reviewed.')
                chosen['source_copies'] = [{key: row[key] for key in ('record_id', 'source', 'source_record_id', 'date', 'amount', 'person_name', 'category')}
                                           for row in (all_copies if ambiguous_history else candidates)]
            else:
                chosen['issue_codes'].append('duplicate')
                chosen['issues'].append('Repeated copies of the same source identity are counted once.')
        chosen.pop('source_index', None)
        result.append(chosen)
    return result, issues, deduplicated


def document_rows(documents, expenses):
    by_id, issues = {}, []
    for index, row in enumerate(documents):
        if not isinstance(row, dict) or not text(row.get('id')):
            issues.append(f'Document row {index + 1} has no usable identity; review is required.')
            continue
        if row.get('document_type') not in FINANCIAL_DOCUMENTS:
            continue
        identifier = text(row['id'], 200)
        if identifier in by_id:
            raise HTTPException(409, 'SDC document identities are duplicated; review the document index before continuing')
        by_id[identifier] = {key: text(row.get(key)) for key in ('document_type', 'vendor', 'document_number', 'document_date', 'notes', 'original_filename')}
        by_id[identifier].update(id=identifier,
                                file_url='/document-vault/sdc/' + quote(identifier, safe='') + '/file' if row.get('attachment') else '',
                                linked_expense_ids=[])
        extracted = row.get('extracted') if isinstance(row.get('extracted'), dict) else {}
        suggested = money(extracted.get('amount', extracted.get('total'))) if row['document_type'] == 'receipt' else None
        currency = text(extracted.get('currency'), 12).upper() if row['document_type'] == 'receipt' else ''
        by_id[identifier].update(suggested_amount=money_text(suggested) if suggested is not None else None,
                                suggested_currency=currency if re.fullmatch('[A-Z]{3}', currency) else '')
    for expense in expenses:
        for link in expense['document_links']:
            document = by_id.get(link['document_id'])
            if document:
                link.update(file_url=document['file_url'], document_type=document['document_type'])
                document['linked_expense_ids'].append(expense['id'])
            else:
                expense['issue_codes'].append('missing_evidence')
                expense['issues'].append('A linked SDC document could not be found.')
    return list(by_id.values()), issues


def period_bounds(period, month, year, from_date, to_date):
    today = datetime.now(ZoneInfo('America/Los_Angeles')).date()
    try:
        if period == 'month':
            month = month or today.strftime('%Y-%m')
            if not re.fullmatch(r'\d{4}-\d{2}', month):
                raise ValueError()
            start = date.fromisoformat(month + '-01')
            end = date(start.year, start.month, calendar.monthrange(start.year, start.month)[1])
        elif period == 'year':
            year = year or str(today.year)
            if not re.fullmatch(r'\d{4}', str(year)):
                raise ValueError()
            start, end = date(int(year), 1, 1), date(int(year), 12, 31)
        elif period == 'custom':
            if not from_date or not to_date:
                raise ValueError()
            start, end = date.fromisoformat(from_date), date.fromisoformat(to_date)
            if start > end:
                raise ValueError()
        elif period == 'all':
            return '', '', month or '', str(year or '')
        else:
            raise ValueError()
        return start.isoformat(), end.isoformat(), month or '', str(year or '')
    except (ValueError, TypeError):
        raise HTTPException(422, 'Choose a valid month, year, or complete date range')


def overview(request, *, period='month', month='', year='', from_date='', to_date='', person='all', scope='all'):
    guard(request)
    from app.routers import workspaces as ws, document_vault as vault
    start, end, month, year = period_bounds(period, month, year, from_date, to_date)
    if scope not in SCOPES | {'all'}:
        raise HTTPException(422, 'Choose a valid expense scope')
    with ws._lock, vault._lock:
        current, legacy, raw_documents = read_sources(request)
        known = people(request)
        all_rows, issues, deduplicated = canonical_rows(current, legacy, known)
        from app.services.sdc_card_activity import annotate
        annotate(all_rows,raw_documents,known)
        documents, document_issues = document_rows(raw_documents, all_rows)
        issues.extend(document_issues)
    filter_person = person
    if person == 'self':
        filter_person = next((row['id'] for row in known.values() if row['is_self']), None)
    elif person != 'all' and person not in known:
        raise HTTPException(422, 'Choose a known person or Unassigned')
    rows = []
    for row in all_rows:
        if filter_person != 'all' and row['person_id'] != filter_person or scope != 'all' and row['expense_scope'] != scope:
            continue
        when = row['date']
        if when and start and not start <= when <= end:
            continue
        row['included_in_total'] = row['amount'] is not None and not row['conflict'] and (bool(when) or period == 'all')
        rows.append(row)
    rows.sort(key=lambda row: (row['date'], row['id']), reverse=True)
    outflows = sum((money(row['amount']) for row in rows if row['included_in_total'] and money(row['amount']) >= 0), Decimal(0))
    refunds = -sum((money(row['amount']) for row in rows if row['included_in_total'] and money(row['amount']) < 0), Decimal(0))
    summary = {'net': money_text(outflows - refunds), 'outflows': money_text(outflows), 'refunds': money_text(refunds),
               'transaction_count': len(rows), 'included_count': sum(row['included_in_total'] for row in rows),
               'review_count': sum(bool(row['issues']) for row in rows) + len(issues),
               'undated_count': sum(not row['date'] for row in rows),
               'invalid_amount_count': sum('invalid_amount' in row['issue_codes'] for row in rows),
               'conflict_count': sum(row['conflict'] for row in rows),
               'unassigned_count': sum(row['person_id'] == 'unassigned' for row in rows),
               'legacy_missing_id_count': sum('legacy_missing_id' in row['issue_codes'] for row in rows),
               'deduplicated_count': deduplicated,
               'source_issue_count': len(issues),
               'partial': bool(issues) or any(not row['included_in_total'] for row in rows)}
    def breakdown(key, label):
        groups = {}
        for row in rows:
            identifier = key(row)
            entry = groups.setdefault(identifier, {'id': identifier, 'name': label(row), 'net': Decimal(0), 'outflows': Decimal(0), 'refunds': Decimal(0), 'count': 0, 'review_count': 0})
            entry['count'] += 1
            entry['review_count'] += bool(row['issues'])
            if row['included_in_total']:
                value = money(row['amount'])
                entry['net'] += value
                entry['outflows' if value >= 0 else 'refunds'] += value if value >= 0 else -value
        for entry in groups.values():
            for amount in ('net', 'outflows', 'refunds'):
                entry[amount] = money_text(entry[amount])
        return sorted(groups.values(), key=lambda entry: entry['name'].casefold())
    from app.services.sdc_receipt_details import category_totals
    return {'ok': True, 'workspace': 'sdc', 'currency': 'USD', 'receipt_categories':category_totals(rows,raw_documents),
            'filters': {'period': period, 'month': month, 'year': year, 'from_date': start, 'to_date': end, 'person': person, 'scope': scope},
            'summary': summary, 'items': rows, 'people': sorted(known.values(), key=lambda entry: (entry['id'] != 'unassigned', entry['name'].casefold(), entry['id'])),
            'documents': documents, 'issues': issues,
            'breakdowns': {'by_person': breakdown(lambda row: row['person_id'], lambda row: row['person_name']),
                           'by_category': breakdown(lambda row: row['category'], lambda row: row['category']),
                           'by_month': breakdown(lambda row: row['date'][:7] or 'undated', lambda row: row['date'][:7] or 'Undated'),
                           'by_scope': breakdown(lambda row: row['expense_scope'], lambda row: row['expense_scope'].capitalize())}}


def validate_fields(request, data, current=None, records=(), *, reviewed=False):
    """Validate only supplied fields; existing incomplete records remain visible."""
    current = current or {}
    if any(key in data for key in PROTECTED):
        raise HTTPException(422, 'Source identity and evidence history cannot be supplied or overwritten directly')
    result = dict(data)
    result.pop('category_reviewed_at', None)
    if 'category' in data and text(data['category']) and text(data['category']) != text(current.get('category')):
        result['category_reviewed_at'] = datetime.now(timezone.utc).isoformat()
    for key in ('amount',):
        if key in data:
            parsed = money(data[key])
            if parsed is None and (reviewed or text(data[key])):
                raise HTTPException(422, 'Enter a finite amount with at most two decimal places; use a negative amount for a refund')
            result[key] = money_text(parsed) if parsed is not None else ''
    if 'date' in data:
        when = expense_date(data['date'])
        if not when and (reviewed or text(data['date'])):
            raise HTTPException(422, 'Enter the transaction date as YYYY-MM-DD')
        result['date'] = when
        if 'transaction_date' in current:
            result['transaction_date'] = when
    if 'transaction_date' in data:
        when = expense_date(data['transaction_date'])
        if not when and text(data['transaction_date']):
            raise HTTPException(422, 'Enter the transaction date as YYYY-MM-DD')
        result['transaction_date'] = when
    if 'expense_scope' in data:
        result['expense_scope'] = text(data['expense_scope']) or 'unclassified'
        if result['expense_scope'] not in SCOPES:
            raise HTTPException(422, 'Choose business, personal, or unclassified')
    if 'person_id' in data:
        identifier = text(data['person_id'], 200) or 'unassigned'
        known = people(request)
        if identifier not in known:
            raise HTTPException(422, 'Choose a known person or leave the expense Unassigned')
        result['person_id'], result['person_name'] = identifier, known[identifier]['name']
    elif 'person_name' in data:
        raise HTTPException(422, 'Choose the person by identity; a display name does not establish who spent the money')
    if 'document_id' in data and text(data['document_id']):
        _, legacy, raw_documents = read_sources(request)
        identifier = text(data['document_id'], 200)
        matches = [row for row in raw_documents if isinstance(row, dict) and row.get('id') == identifier]
        if len(matches) != 1 or matches[0].get('document_type') not in FINANCIAL_DOCUMENTS:
            raise HTTPException(422, 'Choose a receipt, statement, bill, or other financial document saved in SDC')
        document = matches[0]
        line = text(data.get('document_line_id'), 200) if document['document_type'] == 'statement' else ''
        if document['document_type'] == 'statement' and not line:
            raise HTTPException(422, 'Identify the individual statement transaction; the statement balance is not an expense')
        link = {'document_id': identifier, 'document_line_id': line}
        if reviewed and document['document_type']=='receipt':
            from app.services.sdc_card_activity import annotate
            known=people(request)
            projected=canonical_rows(records,legacy,known)[0]
            annotate(projected,raw_documents,known)
            for row in projected:
                if link in row['document_links'] and row['record_id']!=current.get('id') and not (
                        row['legacy_key'] and row['legacy_key']==current.get('legacy_saddleback_key')):
                    raise HTTPException(409,'This receipt already supports an expense. Open its linked charge to edit it.')
        same_source = text(current.get('legacy_saddleback_key'))
        for other in records:
            if not isinstance(other, dict) or current.get('id') and other.get('id') == current.get('id'):
                continue
            if same_source and text(other.get('legacy_saddleback_key')) == same_source:
                continue
            if link in raw_links(other):
                raise HTTPException(409, 'That receipt or statement transaction is already linked to an expense; review the existing expense')
        for kind in ('expenses', 'purchases'):
            for other in legacy.get(kind, []):
                if not isinstance(other, dict) or same_source and legacy_key(kind, other) == same_source:
                    continue
                if link in raw_links(other):
                    raise HTTPException(409, 'That receipt or statement transaction is already linked to a historical expense; review that existing source')
        links = raw_links(current)
        if link not in links:
            links.append(link)
        result.update(document_id=identifier, document_line_id=line, document_links=links)
    elif 'document_id' in data:
        # An empty field does not detach an existing source document implicitly.
        result.pop('document_id', None)
        result.pop('document_line_id', None)
    elif 'document_line_id' in data:
        raise HTTPException(422, 'A document identity is required with a statement transaction reference')
    if 'source_order_id' in data:
        from app.services.sdc_order_documents import validate_link
        validate_link(request, 'expenses', result, current or None)
    return result


def save_atomic(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, prefix='.sdc-expenses-', delete=False) as output:
            temporary = Path(output.name)
            json.dump(rows, output, indent=2, ensure_ascii=False, allow_nan=False)
            output.flush()
            os.fchmod(output.fileno(), stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644)
            os.fsync(output.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def classify_historical_spending(app):
    """Apply the owner's December 2026 instruction once, preserving the historical source."""
    import logging
    from types import SimpleNamespace
    from app.routers import workspaces
    request = SimpleNamespace(app=app)
    path, legacy_path, _ = paths(request)
    marker = path.with_name('legacy-expense-classification-788.json')
    with workspaces._lock:
        if marker.exists() or not legacy_path.is_file():
            return
        current, legacy, _ = read_sources(request)
        rows, _, _ = canonical_rows(current, legacy, sdc_payers.roster({}))
        origins = {legacy_key(kind, row): row for kind in ('expenses', 'purchases')
                   for row in legacy.get(kind, []) if isinstance(row, dict)}
        if not origins and not any(row.get('legacy_key') for row in rows):
            return
        indexed = {row.get('id'): row for row in current if isinstance(row, dict)}
        changed = 0
        for row in rows:
            key = row.get('legacy_key')
            if (not key or row['conflict'] or row['duplicate_record_ids'] or not row['editable']
                    or not row['date'] or row['date'] > '2026-12-15' or row['amount'] is None):
                continue
            if row['person_id'] not in ('unassigned', 'sdc:jason-brewster') or row['expense_scope'] == 'personal':
                continue
            if row['person_id'] == 'sdc:jason-brewster' and row['expense_scope'] == 'business':
                continue
            record = indexed.get(row['record_id']) if row['source'] == 'workspace' else origins.get(key)
            if (not record or record.get('atlas_ticket_id') or record.get('document_line_id')
                    or record.get('category_reviewed_at') or record.get('classification_reviewed_at')
                    or record.get('person_name') and row['person_id'] == 'unassigned'
                    or record.get('person_id') not in (None, '', 'unassigned', 'sdc:jason-brewster')):
                continue
            now = datetime.now(timezone.utc).isoformat()
            if row['source'] == 'legacy':
                record = dict(record, id=uuid.uuid4().hex, legacy_saddleback_key=key,
                              legacy_saddleback_id=text(record.get('id')), legacy_record_type=row['source_collection'],
                              source='historical_saddleback', migrated_at=now)
                current.append(record)
            record['legacy_classification_788'] = {k: record.get(k) for k in ('person_id','person_name','expense_scope')}
            record.update(person_id='sdc:jason-brewster', person_name='Jason Brewster',
                          expense_scope='business', classification_reviewed_at=now)
            changed += 1
        if changed:
            save_atomic(path, current)
        total_classified = sum(isinstance(r, dict) and 'legacy_classification_788' in r for r in current)
        save_atomic(marker, {'classified': total_classified, 'completed_at': datetime.now(timezone.utc).isoformat()})
        logging.getLogger('uvicorn.error').info('SDC historical expense classification completed: %d records', total_classified)


def save_expense(request, payload, record_id=None, *, atlas_ticket_id=None):
    guard(request)
    return _write_expense(request,payload,record_id,atlas_ticket_id,request.state.auth_user)


def _write_expense(request,payload,record_id,atlas_ticket_id,actor,*,purchase_link=None):
    from app.routers import workspaces as ws, document_vault as vault
    if not isinstance(payload, dict) or set(payload) - EDITABLE:
        raise HTTPException(422, 'Unsupported expense fields')
    for key, value in payload.items():
        if not isinstance(value, (str, int, float, type(None))) or len(str(value or '')) > 4000:
            raise HTTPException(422, 'Expense fields must be short scalar values')
    incoming = dict(payload)
    token = text(incoming.pop('request_id', ''), 100)
    if token and not re.fullmatch(r'[A-Za-z0-9_-]{8,100}', token):
        raise HTTPException(422, 'Invalid request identity')
    try:
        fingerprint = hashlib.sha256(json.dumps(incoming, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    except ValueError as exc:
        raise HTTPException(422, 'Expense values must be finite') from exc
    requested_legacy = text(incoming.pop('legacy_key', ''), 300)
    with ws._lock, vault._lock:
        rows, legacy, docs = read_sources(request)
        if any(not isinstance(row, dict) for row in rows):
            raise HTTPException(409, 'An existing SDC expense is invalid; review it before writing')
        if token and record_id is None:
            prior = [row for row in rows if row.get('creation_request_id') == token]
            if prior:
                if len(prior) != 1 or prior[0].get('creation_fingerprint') != fingerprint:
                    raise HTTPException(409, 'This request identity has already been used for different expense data')
                return {'ok': True, 'item': prior[0], 'already_saved': True}
        current = None
        if record_id is not None:
            matches = [row for row in rows if row.get('id') == record_id]
            if not matches and record_id.startswith('amex-'):
                from app.services.sdc_card_activity import annotate
                known=people(request)
                entries=canonical_rows(rows,legacy,known)[0]
                annotate(entries,docs,known)
                derived=next((r for r in entries if r.get('statement_charge') and r['record_id']==record_id),None)
                if not derived:raise HTTPException(409,'This charge changed. Reopen it in Spending.')
                current={k:derived[k] for k in ('date','amount','vendor','category','description','person_id','person_name','expense_scope',
                                                 'payment_method','notes','document_id','document_line_id','document_links')}
                current.update(id=record_id,created_by_name='Atlas',created_at=datetime.now(timezone.utc).isoformat())
                rows.append(current);matches=[current]
            if len(matches) != 1:
                raise HTTPException(404 if not matches else 409, 'Expense identity was not found or is duplicated')
            current = matches[0]
            if requested_legacy and requested_legacy != current.get('legacy_saddleback_key'):
                raise HTTPException(422, 'An expense cannot be reassigned to another historical source')
        origin = None
        if requested_legacy and current is None:
            if any(row.get('legacy_saddleback_key') == requested_legacy for row in rows):
                raise HTTPException(409, 'This historical source already has a current expense; edit that expense')
            origins = [(kind, row) for kind in ('expenses', 'purchases') for row in legacy.get(kind, [])
                       if isinstance(row, dict) and legacy_key(kind, row) == requested_legacy]
            if len(origins) != 1:
                raise HTTPException(409, 'Historical source identity is missing or ambiguous; review the source first')
            origin = origins[0]
        if current is None and (not expense_date(incoming.get('date')) or money(incoming.get('amount')) is None):
            raise HTTPException(422, 'Review and enter the transaction date and amount before saving an expense')
        validation_current = current
        if origin:
            # This is a new current record representing exactly this legacy
            # source, not an unrelated record with a coincidentally equal ID.
            validation_current = {**origin[1], 'legacy_saddleback_key': requested_legacy}
            validation_current.pop('id', None)
        data = validate_fields(request, incoming, validation_current, rows, reviewed=True)
        now = datetime.now(timezone.utc).isoformat()
        if current is None:
            current = dict(origin[1]) if origin else {}
            current.update(id=uuid.uuid4().hex, created_at=now,
                           created_by_id=text(actor.get('id'), 180),
                           created_by_name=text(actor.get('name') or actor.get('username'), 180))
            if atlas_ticket_id:
                current['atlas_ticket_id'] = atlas_ticket_id
                if purchase_link:
                    current.update(po_id=purchase_link['id'],po_number=purchase_link['number'])
            if origin:
                current.update(legacy_saddleback_key=requested_legacy, legacy_saddleback_id=text(origin[1].get('id')),
                               legacy_record_type=origin[0], source='historical_saddleback', migrated_at=now)
            if token:
                current.update(creation_request_id=token, creation_fingerprint=fingerprint)
            rows.append(current)
        current.update(data, updated_at=now, authorization_status='Pending Authorization')
        current.pop('authorized_by', None); current.pop('authorized_at', None)
        save_atomic(paths(request)[0], rows)
        return {'ok': True, 'item': current, 'already_saved': False}
