"""Read-only SDC order sales, recorded cash movements and balance evidence.

Order dates and payment dates have different meanings. A paid/delivered label,
an upload timestamp, an invoice copy or an equal-dollar customer record never
creates another sale or a dated cash receipt. All arithmetic uses Decimal.
"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from fastapi import HTTPException

from app.services import sdc_spending as spending

ZERO = Decimal('0.00')
CANCELLED = {'cancelled', 'canceled', 'void', 'voided', 'deleted'}
TRANSFERS = {'transfer', 'internal transfer', 'account transfer', 'bank transfer',
             'credit card payment', 'credit card repayment', 'card repayment',
             'owner contribution', 'owner draw', 'owner transfer'}
REFUNDS = {'refund', 'customer refund', 'sales refund', 'refund payment'}
ORDER_REFS = ('order_number', 'ref', 'job_number', 'work_order_number')
text, money, money_text = spending.text, spending.money, spending.money_text


def norm(value):
    return text(value).casefold()


def field(row, names):
    """The first populated alias wins; a malformed populated value is not skipped."""
    for name in names:
        if name in row and row[name] not in (None, ''):
            return row[name], name
    return None, ''


def add_issue(row, code, message):
    if code not in row['issue_codes']:
        row['issue_codes'].append(code)
        row['issues'].append(message)


def amount_field(row, names):
    value, key = field(row, names)
    return money(value), key, value


def dated(row, names):
    value, key = field(row, names)
    return spending.expense_date(value), text(value, 80), key


def in_period(when, start, end, *, undated=False):
    return (not when and undated) or bool(when and (not start or start <= when <= end))


def transfer(row):
    return any(norm(row.get(key)).replace('_', ' ').replace('-', ' ') in TRANSFERS
               for key in ('transaction_type', 'payment_type', 'kind', 'expense_type', 'category'))


def refund(row):
    return any(norm(row.get(key)).replace('_', ' ').replace('-', ' ') in REFUNDS
               for key in ('transaction_type', 'payment_type', 'kind', 'category'))


def read_list(path, label):
    rows = spending.read_json(path, [], label)
    if not isinstance(rows, list):
        raise HTTPException(409, label + ' has an invalid structure; no records were changed')
    return rows


def financial_copy(row):
    result = {key: row.get(key) for key in (
        'id', 'record_id', 'source', 'source_collection', 'source_record_id', 'legacy_key',
        'date', 'original_date', 'total', 'refund_amount', 'status', 'category', 'channel',
        'amount', 'original_amount', 'direction', 'reference_id') if key in row}
    raw = row.get('_raw', {})
    result['source_financial_fields'] = {key: raw[key] for key in (
        'total', 'amount', 'invoice_total', 'payment_received', 'paid_amount', 'paid',
        'order_date', 'date', 'invoice_date', 'payment_date', 'paid_date', 'date_paid',
        'received_date', 'refund_amount', 'refunded_amount', 'refund_date', 'refunded_date',
        'source_order_id', 'order_id', 'source_invoice_id', 'invoice_id', 'source_estimate_id',
        'order_number', 'ref', 'job_number', 'work_order_number', 'document_number',
        'invoice_number', 'reference_id', 'legacy_saddleback_key', 'legacy_saddleback_id') if key in raw}
    return result


def order_row(raw, source, index, identity):
    total, amount_key, original_amount = amount_field(raw, ('total', 'amount'))
    when, original_date, date_key = dated(raw, ('order_date', 'date'))
    returned, refund_key, original_refund = amount_field(raw, ('refund_amount', 'refunded_amount'))
    status = text(raw.get('status'), 100)
    result = {
        'id': identity, 'record_id': text(raw.get('id')) if source == 'workspace' else '',
        'source': source, 'source_collection': 'orders', 'source_record_id': text(raw.get('id')),
        'legacy_key': identity.removeprefix('legacy:') if identity.startswith('legacy:') else '',
        'order_number': next((text(raw.get(k)) for k in ORDER_REFS if text(raw.get(k))), text(raw.get('id'))),
        'date': when, 'original_date': original_date, 'date_field': date_key,
        'customer': text(raw.get('customer') or raw.get('customer_name'), 300),
        'category': text(raw.get('category') or raw.get('product_category') or raw.get('order_category'), 200) or 'Uncategorized',
        'channel': text(raw.get('channel'), 200) or 'Unspecified', 'status': status,
        'description': text(raw.get('item') or raw.get('description'), 1000),
        'total': money_text(total) if total is not None else None,
        'original_amount': text(original_amount, 100), 'amount_field': amount_key,
        'refund_amount': money_text(returned) if returned is not None else ('0.00' if not refund_key else None),
        'original_refund_amount': text(original_refund, 100),
        'net_sales': None, 'cancelled': norm(status) in CANCELLED,
        'issues': [], 'issue_codes': [], 'conflict': False,
        'source_estimate_id': text(raw.get('source_estimate_id')),
        '_raw': raw, '_source_index': index,
    }
    if total is None:
        add_issue(result, 'invalid_amount', 'Order total is missing or invalid; excluded from sales totals.')
    if not when:
        add_issue(result, 'undated', 'Order date is missing or invalid; no creation or upload date is substituted.')
    if not text(raw.get('id')):
        add_issue(result, 'missing_id', 'The source order has no stable record ID; its source location is retained.')
    if refund_key and (returned is None or returned < ZERO):
        result['refund_amount'] = None
        add_issue(result, 'invalid_refund', 'Recorded refund amount is invalid; net order sales need review.')
    elif norm(status) in {'refunded', 'partially refunded'} and not refund_key and total is not None and total >= ZERO:
        result['refund_amount'] = None
        add_issue(result, 'invalid_refund', 'Refunded status has no numeric refund amount; no full refund is assumed.')
    if total is not None and total < ZERO:
        if refund_key:
            result['refund_amount'] = None
            add_issue(result, 'invalid_refund', 'Negative order total and a separate refund amount overlap; review before totaling refunds.')
        else:
            result['refund_amount'] = money_text(-total)
    if total is not None and result['refund_amount'] is not None:
        result['net_sales'] = money_text(max(total, ZERO) - money(result['refund_amount']))
    return result


def canonical_orders(current, historical):
    groups, source_issues = defaultdict(list), []
    legacy_ids = {text(row.get('id')) for row in historical if isinstance(row, dict) and text(row.get('id'))}
    for source, rows in (('workspace', current), ('legacy', historical)):
        for index, raw in enumerate(rows):
            if not isinstance(raw, dict):
                source_issues.append(f'{source} orders row {index + 1} is not a record; it needs review.')
                continue
            record_id = text(raw.get('id'))
            key = text(raw.get('legacy_saddleback_key'))
            if source == 'legacy':
                key = spending.legacy_key('orders', raw)
            elif not key and text(raw.get('legacy_saddleback_id')):
                key = 'orders:' + text(raw['legacy_saddleback_id'])
            elif not key and record_id in legacy_ids:
                key = 'orders:' + record_id
            bad_key = bool(key and not key.startswith('orders:'))
            identity = ('legacy:' + key) if key and not bad_key else ('workspace:' + (record_id or 'row-' + str(index)))
            item = order_row(raw, source, index, identity)
            if bad_key:
                add_issue(item, 'invalid_provenance', 'Legacy provenance points to another collection; no cross-collection merge was made.')
            groups[identity].append(item)
    result, suppressed = [], 0
    for identity, copies in groups.items():
        current_copies = [row for row in copies if row['source'] == 'workspace']
        history = [row for row in copies if row['source'] == 'legacy']
        preferred = current_copies or copies
        chosen = dict(sorted(preferred, key=lambda row: (row['source_record_id'], row['_source_index']))[0])
        chosen['issues'], chosen['issue_codes'] = list(chosen['issues']), list(chosen['issue_codes'])
        signature = lambda row: tuple(row.get(key) for key in ('date', 'total', 'refund_amount', 'category', 'channel', 'status')) + tuple(
            text(row['_raw'].get(key)) for key in (
                'payment_received', 'paid', 'paid_amount', 'payment_date', 'paid_date',
                'date_paid', 'received_date', 'payment_status', 'refund_date', 'refunded_date',
                'source_estimate_id', *ORDER_REFS))
        ambiguous_history = len(history) > 1 and (len({signature(row) for row in history}) > 1 or any(not row['source_record_id'] for row in history))
        conflict = ambiguous_history or len({signature(row) for row in preferred}) > 1
        suppressed += len(copies) - 1
        chosen['source_copies'] = [financial_copy(row) for row in copies]
        chosen['_ids'] = set()
        chosen['_refs'] = set()
        for row in copies:
            chosen['_ids'].update(value for value in (row['record_id'], row['source_record_id'], text(row['_raw'].get('legacy_saddleback_id'))) if value)
            chosen['_refs'].update(norm(row['_raw'].get(key)) for key in ORDER_REFS if norm(row['_raw'].get(key)))
        if conflict:
            chosen.update(conflict=True, total=None, refund_amount=None, net_sales=None)
            add_issue(chosen, 'conflict', 'Competing copies of one order identity disagree or lack unique provenance; excluded from financial totals.')
        elif len(copies) > 1:
            chosen['deduplicated_copies'] = len(copies) - 1
        result.append(chosen)
    return result, source_issues, suppressed


def index_add(index, key, value):
    if text(key):
        index[norm(key)].add(value)


def resolve_candidates(record, index, keys, *, explicit=False):
    values = [norm(record.get(key)) for key in keys if norm(record.get(key))]
    matches = [index.get(value, set()) for value in values]
    candidates = set().union(*matches) if matches else set()
    if len(candidates) == 1 and all(len(match) == 1 for match in matches):
        return next(iter(candidates)), ''
    if values and (explicit or candidates):
        return None, 'ambiguous_reference' if candidates else 'unmatched_reference'
    return None, ''


def document_row(raw, collection, index):
    total, key, original = amount_field(raw, ('total', 'amount', 'invoice_total'))
    when, original_date, date_key = dated(raw, ('invoice_date', 'date'))
    identifier = text(raw.get('id')) or 'row-' + str(index)
    result = {'id': collection + ':' + identifier, 'record_id': text(raw.get('id')), 'source': 'workspace',
              'source_collection': collection, 'source_record_id': text(raw.get('id')),
              'number': text(raw.get('document_number') or raw.get('invoice_number')),
              'date': when, 'original_date': original_date, 'date_field': date_key,
              'total': money_text(total) if total is not None else None,
              'original_amount': text(original, 100), 'amount_field': key,
              'customer': text(raw.get('customer') or raw.get('customer_name'), 300),
              'status': text(raw.get('status'), 100), 'issues': [], 'issue_codes': [],
              'conflict': False, '_raw': raw}
    if total is None:
        add_issue(result, 'invalid_amount', 'Invoice/receivable total is missing or invalid; its balance cannot be totaled.')
    if not when:
        add_issue(result, 'undated', 'Document date is missing or invalid; no creation date is substituted.')
    if not text(raw.get('id')):
        add_issue(result, 'missing_id', 'Document has no stable record ID; its source location is retained.')
    return result


def canonical_documents(raw_invoices, raw_receivables, order_ids, order_refs, estimate_ids):
    documents, issues, groups = [], [], defaultdict(list)
    for collection, rows in (('estimates_invoices', raw_invoices), ('receivables', raw_receivables)):
        for index, raw in enumerate(rows):
            if not isinstance(raw, dict):
                issues.append(f'{collection} row {index + 1} is not a record; it needs review.')
                continue
            if collection == 'estimates_invoices' and norm(raw.get('document_type')) != 'invoice':
                continue
            row = document_row(raw, collection, index)
            groups[row['id']].append(row)
    for copies in groups.values():
        row = dict(copies[0])
        row['source_copies'] = [financial_copy(item) for item in copies]
        if len(copies) > 1 and not all(item['_raw'] == copies[0]['_raw'] for item in copies):
            row.update(total=None, conflict=True)
            add_issue(row, 'conflict', 'The document ID has competing source records; its totals require review.')
        raw = row['_raw']
        order_id, error = resolve_candidates(raw, order_ids, ('source_order_id', 'order_id'), explicit=True)
        has_explicit_order = any(text(raw.get(key)) for key in ('source_order_id', 'order_id'))
        if not has_explicit_order:
            order_id, error = resolve_candidates(raw, estimate_ids, ('source_estimate_id',))
            if not order_id and not error:
                order_id, error = resolve_candidates(raw, order_refs, ('order_number', 'job_number', 'work_order_number'))
        row['_entity'] = order_id or row['id']
        row['_order_id'] = order_id
        row['_anchor'] = row['id']
        if error:
            add_issue(row, error, 'The explicit order reference is missing or ambiguous; no customer-name match was made.')
            if error == 'ambiguous_reference':
                row['conflict'] = True
        documents.append(row)
    invoice_ids, invoice_refs = defaultdict(set), defaultdict(set)
    invoice_by_id = {}
    for row in documents:
        if row['source_collection'] == 'estimates_invoices':
            invoice_by_id[row['id']] = row
            index_add(invoice_ids, row['record_id'], row['id'])
            index_add(invoice_refs, row['number'], row['id'])
    for owners in invoice_refs.values():
        if len(owners) > 1:
            for identifier in owners:
                row = invoice_by_id[identifier]
                row.update(conflict=True, total=None)
                add_issue(row, 'conflict', 'This invoice number belongs to multiple document IDs; no duplicate invoice amount is assumed.')
    for row in documents:
        if row['source_collection'] != 'receivables':
            continue
        raw = row['_raw']
        linked, error = resolve_candidates(raw, invoice_ids, ('source_invoice_id', 'invoice_id'), explicit=True)
        if not any(text(raw.get(key)) for key in ('source_invoice_id', 'invoice_id')):
            linked, error = resolve_candidates(raw, invoice_refs, ('invoice_number', 'document_number'))
        if linked:
            invoice = invoice_by_id[linked]
            if row['_order_id'] and row['_order_id'] != invoice['_order_id']:
                add_issue(row, 'ambiguous_reference', 'Invoice and order links disagree; the receivable is excluded until reviewed.')
                row['conflict'] = True
            else:
                row['_entity'], row['_order_id'], row['_anchor'] = invoice['_entity'], invoice['_order_id'], linked
        elif error:
            add_issue(row, error, 'The invoice link is missing or ambiguous; no name/amount match was made.')
            row['conflict'] = True
    # Two standalone AR records sharing a number are not independently proven
    # obligations. Preserve both, but do not total the same possible invoice twice.
    receivable_numbers = defaultdict(list)
    for row in documents:
        if row['source_collection'] == 'receivables' and row['number'] and row['_anchor'] == row['id']:
            receivable_numbers[norm(row['number'])].append(row)
    for copies in receivable_numbers.values():
        if len(copies) > 1:
            for row in copies:
                row['conflict'] = True
                add_issue(row, 'conflict', 'Multiple receivable IDs share an invoice number without a unique invoice record; their balances and paid summaries require review.')
    return documents, issues


def payment_row(raw, source, collection, identifier, *, amount=None, amount_present=False, entity=None, anchor=None, direction=None, kind=None, summary=False):
    if not amount_present:
        amount, _, original_amount = amount_field(raw, ('amount',))
    else:
        original_amount = amount
        amount = money(amount)
    names = ('payment_date', 'paid_date', 'date_paid', 'received_date') if summary else ('payment_date', 'date')
    when, original_date, date_key = dated(raw, names)
    row = {'id': identifier, 'source': source, 'source_collection': collection,
           'source_record_id': text(raw.get('id')), 'date': when, 'original_date': original_date,
           'date_field': date_key, 'direction': direction or text(raw.get('direction')),
           'amount': money_text(amount) if amount is not None else None,
           'original_amount': text(original_amount, 100),
           'kind': kind or ('customer_receipt' if raw.get('direction') == 'received' else 'outgoing_payment'),
           'reference_id': text(raw.get('reference_id') or raw.get('invoice_number') or raw.get('document_number') or raw.get('order_number') or raw.get('ref')),
           'source_order_id': text(raw.get('source_order_id')),
           'source_invoice_id': text(raw.get('source_invoice_id') or raw.get('invoice_id')),
           'source_estimate_id': text(raw.get('source_estimate_id')),
           'party': text(raw.get('party') or raw.get('customer') or raw.get('customer_name'), 300),
           'method': text(raw.get('method') or raw.get('payment_method'), 100),
           'verification': 'Recorded summary; not bank-verified' if summary else 'Manual entry; not bank-verified',
           'included_in_cash_flow': False, 'exclusion_reason': '', 'issues': [], 'issue_codes': [],
           '_raw': raw, '_entity': entity, '_anchor': anchor, '_summary': summary, '_selected': True,
           '_conflict': False, '_transfer': transfer(raw)}
    if amount is None or amount < ZERO:
        row['amount'] = None
        add_issue(row, 'invalid_amount', 'Payment amount is missing, negative or invalid; excluded from cash totals.')
    if not when and (amount is None or amount != ZERO):
        add_issue(row, 'undated', 'Payment date is missing or invalid; excluded from dated receipts and cash flow, including All time.')
    if row['direction'] not in ('received', 'sent'):
        add_issue(row, 'invalid_direction', 'Payment direction is missing or invalid; excluded from cash totals.')
    if row['_transfer']:
        row['kind'] = 'transfer'
        row['exclusion_reason'] = 'Transfer or credit-card repayment; not an additional expense or operating receipt.'
    return row


def ledger_rows(raw_payments, order_ids, order_refs, documents):
    groups, issues = defaultdict(list), []
    invoice_ids, references = defaultdict(set), defaultdict(set)
    for key, entities in order_refs.items():
        references[key].update(entities)
    for row in documents:
        index_add(invoice_ids, row['record_id'], row['_entity'])
        index_add(references, row['number'], row['_entity'])
    for index, raw in enumerate(raw_payments):
        if not isinstance(raw, dict):
            issues.append(f'Payment ledger row {index + 1} is not a record; it needs review.')
            continue
        entity, error = resolve_candidates(raw, order_ids, ('source_order_id', 'order_id'), explicit=True)
        explicit = any(text(raw.get(key)) for key in ('source_order_id', 'order_id'))
        invoice_entity, invoice_error = resolve_candidates(raw, invoice_ids, ('source_invoice_id', 'invoice_id'), explicit=True)
        explicit_invoice = any(text(raw.get(key)) for key in ('source_invoice_id', 'invoice_id'))
        if explicit and explicit_invoice and (error or invoice_error or entity != invoice_entity):
            entity, error = None, 'ambiguous_reference'
        elif not explicit and explicit_invoice:
            entity, error = invoice_entity, invoice_error
        explicit = explicit or explicit_invoice
        if not explicit:
            entity, error = resolve_candidates(raw, references, ('reference_id',))
        identifier = 'ledger:' + (text(raw.get('id')) or 'row-' + str(index))
        row = payment_row(raw, 'ledger', 'payments', identifier, entity=entity)
        if row['direction'] == 'sent' and refund(raw):
            row['kind'] = 'customer_refund'
        if row['_transfer']:
            row['kind'] = 'transfer'
        if entity and entity.startswith(('workspace:', 'legacy:')):
            row['canonical_order_id'] = entity
        if error:
            add_issue(row, error, 'Payment reference is missing or ambiguous; no customer-name allocation was made.')
            if error == 'ambiguous_reference':
                row['_conflict'] = True
        if not text(raw.get('id')):
            add_issue(row, 'missing_id', 'Payment has no stable ledger ID; it remains a separate source row.')
        if not entity and not explicit:
            add_issue(row, 'unallocated_payment', 'Payment has no unique order/invoice link; it is reported without allocating a balance.')
        groups[identifier].append(row)
    result = []
    for copies in groups.values():
        row = dict(copies[0])
        row['source_copies'] = [financial_copy(item) for item in copies]
        signature = lambda item: tuple(item.get(key) for key in ('date', 'direction', 'amount', 'reference_id', 'kind', '_entity'))
        if len({signature(item) for item in copies}) > 1:
            row.update(amount=None, _conflict=True)
            add_issue(row, 'conflict', 'Competing records share one payment ID; excluded from totals.')
        result.append(row)
    return result, issues


def paid_summary(source_row):
    raw = source_row['_raw']
    amount, key, original = amount_field(raw, ('payment_received', 'paid_amount', 'paid'))
    paid_status = norm(raw.get('payment_status')) == 'paid' or norm(raw.get('status')) == 'paid'
    if not key and not paid_status:
        return None
    if amount == ZERO:
        return None
    row = payment_row(raw, source_row['source'], source_row['source_collection'], 'paid:' + source_row['id'],
                      amount=original, amount_present=True, entity=source_row.get('_entity', source_row['id']),
                      anchor=source_row.get('_anchor', source_row['id']), direction='received', kind='customer_receipt', summary=True)
    row['paid_field'] = key
    row['reported_status'] = text(raw.get('payment_status') or raw.get('status'))
    row['reported_order_or_invoice_total'] = source_row['total']
    if not key:
        add_issue(row, 'paid_status_only', 'Paid status has no numeric payment amount; the order/invoice total is not substituted for a receipt.')
    if source_row.get('conflict'):
        row['_conflict'] = True
        add_issue(row, 'conflict', 'The source identity has competing records; this paid summary is excluded.')
    return row


def order_refund_summary(order):
    amount = money(order.get('refund_amount'))
    if amount is None or amount <= ZERO:
        return None
    raw = dict(order['_raw'])
    refund_date, refund_date_key = field(raw, ('refund_date', 'refunded_date'))
    # A receipt date is not evidence of when a refund was sent. Remove every
    # receipt-date alias before passing this separate cash movement to the
    # common payment normalizer, including when the refund date is malformed.
    for key in ('paid_date', 'date_paid', 'received_date'):
        raw.pop(key, None)
    raw['payment_date'] = refund_date
    row = payment_row(raw, order['source'], 'orders', 'refund:' + order['id'], amount=amount, amount_present=True,
                      entity=order['id'], anchor=order['id'], direction='sent', kind='customer_refund', summary=True)
    row['method'] = text(raw.get('refund_method') or raw.get('payment_method'))
    row['date_field'] = refund_date_key
    row['_conflict'] = order['conflict']
    return row


def reconcile_payment_summaries(payments):
    """Prefer explicit ledger movements to aggregate paid summaries, never add both."""
    groups = defaultdict(list)
    for row in payments:
        if row['_entity'] and not row['_transfer'] and row['kind'] in ('customer_receipt', 'customer_refund'):
            groups[(row['_entity'], row['direction'])].append(row)
    for copies in groups.values():
        ledger = [row for row in copies if not row['_summary']]
        summaries = [row for row in copies if row['_summary']]
        if not summaries:
            continue
        if ledger:
            selected = ledger
        else:
            documents = [row for row in summaries if row['source_collection'] != 'orders']
            candidates = documents or summaries
            anchors = defaultdict(list)
            for row in candidates:
                anchors[row['_anchor']].append(row)
            selected = []
            for variants in anchors.values():
                variants.sort(key=lambda row: (row['source_collection'] != 'estimates_invoices', row['id']))
                chosen = variants[0]
                if len(variants) > 1 and len({(row['amount'], row['date']) for row in variants}) > 1:
                    chosen['_conflict'] = True
                    add_issue(chosen, 'conflict', 'Linked invoice and receivable paid summaries disagree; excluded until reviewed.')
                selected.append(chosen)
        for row in summaries:
            if row not in selected:
                row['_selected'] = False
                row['superseded_by'] = [item['id'] for item in selected]
                row['exclusion_reason'] = 'Aggregate paid/refund summary represented by the preferred linked payment evidence.'
        valid = [money(row['amount']) for row in selected if row['amount'] is not None and not row['_conflict']]
        selected_total = sum(valid, ZERO) if len(valid) == len(selected) else None
        # Order summaries cover the whole order; invoice copies cover only their
        # own invoice. Compare whole-order values or a single underlying summary.
        for row in summaries:
            if row in selected or row['amount'] is None or selected_total is None:
                continue
            if (row['source_collection'] == 'orders' or len(summaries) == 1) and money(row['amount']) != selected_total:
                add_issue(row, 'summary_disagrees', 'The paid summary differs from preferred linked payment records. No residual payment or date was invented.')
        if ledger:
            # Invoice/AR copies of one invoice share an anchor. Comparing one
            # representative of each anchor reveals incomplete ledger coverage
            # without assuming which dates or amounts a residual would have.
            anchors = defaultdict(list)
            for row in summaries:
                if row['source_collection'] != 'orders':
                    anchors[row['_anchor']].append(row)
            known = [rows[0] for rows in anchors.values() if all(row['amount'] is not None for row in rows)
                     and len({row['amount'] for row in rows}) == 1]
            if anchors and (len(known) != len(anchors) or selected_total is None
                            or sum((money(row['amount']) for row in known), ZERO) != selected_total):
                for row in summaries:
                    if row['source_collection'] != 'orders':
                        add_issue(row, 'summary_disagrees', 'Linked invoice paid summaries do not reconcile to preferred ledger payments. They remain excluded; no residual receipt is invented.')


def public(row):
    return {key: value for key, value in row.items() if not key.startswith('_')}


def money_sum(rows, key):
    return sum((money(row[key]) for row in rows if row.get(key) is not None), ZERO)


def sales_breakdown(rows, key):
    groups = {}
    for row in rows:
        label = row[key]
        item = groups.setdefault(label, {'id': label, 'name': label, 'gross': ZERO, 'refunds': ZERO, 'net': ZERO, 'count': 0, 'review_count': 0})
        item['count'] += 1
        item['review_count'] += bool(row['issues'])
        if row['included_in_sales']:
            item['gross'] += max(money(row['total']), ZERO)
            if row['refund_amount'] is None:
                item['net'] = None
            else:
                item['refunds'] += money(row['refund_amount'])
                if item['net'] is not None:
                    item['net'] += money(row['net_sales'])
    for item in groups.values():
        for amount in ('gross', 'refunds', 'net'):
            item[amount] = money_text(item[amount]) if item[amount] is not None else None
    return sorted(groups.values(), key=lambda row: row['name'].casefold())


def atlas_card_links(expenses,ledger,links,documents):
    """A supplier payment and its unique Amex statement charge are one cash movement."""
    from app.services.statement_review import card
    def identity(row,party):
        method=norm(row.get('payment_method'))
        last=card(method)
        if not last or not method.startswith(('american express ','amex ')) or not party or not row.get('date'):
            return
        amount=money(row.get('amount'))
        if amount and amount>ZERO:
            return (norm(party),last,row['date'],amount)
    paid=defaultdict(list)
    charges=defaultdict(list)
    for payment in ledger:
        key=identity(payment['_raw'],payment['party'])
        if key and payment['direction']=='sent':
            paid[key].append(payment)
    if not paid:
        return
    evidence=defaultdict(set)
    for doc in documents:
        if not isinstance(doc,dict) or doc.get('document_type')!='statement' or doc.get('library_scope','accounting')!='accounting':
            continue
        for index,line in enumerate((doc.get('extracted') or {}).get('transactions') or []):
            if not isinstance(line,dict) or line.get('issuer')!='American Express':
                continue
            key=(norm(line.get('vendor')),card(line.get('card_last4')),line.get('date'),money(line.get('amount')))
            if key in paid:
                evidence[(doc['id'],str(line.get('line_id') or index+1))].add((key,norm(line.get('receipt_number'))))
    for row in expenses:
        if not any(link.get('document_type')=='statement' and link.get('document_line_id') for link in row['document_links']):
            continue
        key=identity(row,row.get('vendor'))
        if key in paid:
            charges[key].append(row)
    claimed={ident for values in links.values() for ident in values}
    for key,rows in charges.items():
        for payment in paid[key]:
            raw=payment['_raw']
            if (raw.get('created_by_id')!='atlas' or not raw.get('mail_ticket') or not raw.get('payment_reference')
                    or not payment['reference_id'] or payment['_conflict'] or payment['_transfer'] or payment['_entity']
                    or links.get(payment['id']) or not payment['_selected']):
                continue
            if len(rows)!=1 or len(paid[key])!=1:
                add_issue(payment,'ambiguous_reference','Multiple possible card payments or charges. Review the statement.')
                continue
            row=rows[0]
            sources=[evidence[(link['document_id'],link['document_line_id'])] for link in row['document_links']
                     if link.get('document_type')=='statement' and link.get('document_line_id')]
            if not all(len(source)==1 and next(iter(source)) in ((key,''),(key,norm(raw['payment_reference']))) for source in sources):
                add_issue(payment,'ambiguous_reference','Check the receipt number and card statement before matching.')
                continue
            if (row['id'] in claimed or not row['included_in_cash_flow'] or row.get('atlas_ticket_id')
                    or not row['record_id'].startswith('amex-')
                    or row.get('reference') and norm(row['reference'])!=norm(raw['payment_reference'])):
                continue
            links[payment['id']].add(row['id'])
            payment['verification']='Atlas payment matched to one card statement charge'


def expense_projection(spending_result, raw_current, raw_legacy, ledger, start, end, period, documents=()):
    expenses = [dict(row, issues=list(row['issues']), issue_codes=list(row['issue_codes'])) for row in spending_result['items']]
    raw_by_id, proven_ids = {}, defaultdict(set)
    for index, row in enumerate(raw_current):
        if isinstance(row, dict):
            identity = 'workspace:' + (text(row.get('id')) or 'row-' + str(index))
            raw_by_id[identity] = row
            key = text(row.get('legacy_saddleback_key'))
            if key:
                identity = 'legacy:' + key
                raw_by_id[identity] = row
                if text(row.get('legacy_saddleback_id')):
                    proven_ids[identity].add(text(row['legacy_saddleback_id']))
            if text(row.get('id')):
                proven_ids[identity].add(text(row['id']))
    for kind in ('expenses', 'purchases'):
        for row in raw_legacy.get(kind, []):
            if isinstance(row, dict):
                identity = 'legacy:' + spending.legacy_key(kind, row)
                raw_by_id.setdefault(identity, row)
                if text(row.get('id')):
                    proven_ids[identity].add(text(row['id']))
    aliases, ledger_ids = defaultdict(set), defaultdict(set)
    by_id = {row['id']: row for row in expenses}
    for row in expenses:
        raw = raw_by_id.get(row['id'], {})
        row['_raw'] = raw
        row['_transfer'] = transfer(raw) or transfer(row)
        row['included_in_total'] = row['included_in_total'] and bool(row['date'] or period == 'all')
        row['included_in_expenses'] = row['included_in_total'] and not row['_transfer']
        row['included_in_cash_flow'] = bool(row['included_in_expenses'] and row['date'])
        row['exclusion_reason'] = 'Transfer or credit-card repayment; excluded from expenses.' if row['_transfer'] else ''
        row['linked_payment_ids'] = []
        for alias in (row['id'], row['record_id'], row['source_record_id'], row['legacy_key'], *proven_ids[row['id']]):
            index_add(aliases, alias, row['id'])
    for row in ledger:
        index_add(ledger_ids, row['source_record_id'], row['id'])
    links = defaultdict(set)
    for payment in ledger:
        expense_id, error = resolve_candidates(payment['_raw'], aliases, ('source_expense_id', 'expense_id'), explicit=True)
        if expense_id:
            links[payment['id']].add(expense_id)
        elif error:
            add_issue(payment, error, 'Expense allocation is missing or ambiguous; no name/amount match was made.')
            if error == 'ambiguous_reference':
                payment['_conflict'] = True
    for expense in expenses:
        payment_id, error = resolve_candidates(expense['_raw'], ledger_ids, ('ledger_payment_id', 'payment_id', 'source_payment_id'), explicit=True)
        if payment_id:
            links[payment_id].add(expense['id'])
        elif error:
            add_issue(expense, error, 'Explicit payment link cannot be resolved; cash-flow reconciliation needs review.')
            expense['included_in_cash_flow'] = False
    atlas_card_links(expenses,ledger,links,documents)
    for payment in ledger:
        linked = links[payment['id']]
        if not linked:
            continue
        payment['linked_expense_ids'] = sorted(linked)
        if not payment['_transfer']:
            payment['kind'] = 'expense_refund' if payment['direction'] == 'received' else 'expense_payment'
        for expense_id in linked:
            expense = by_id[expense_id]
            expense['included_in_cash_flow'] = False
            expense['linked_payment_ids'].append(payment['id'])
            expense['exclusion_reason'] = 'Cash movement represented by a linked payment ledger row. Retained in expense totals.'
    return [row for row in expenses if in_period(row['date'], start, end, undated=True)]


def balances(orders, documents, payments, start, end, period):
    evidence = defaultdict(list)
    for row in [*orders, *documents]:
        evidence[row.get('_entity', row['id'])].append(row)
    selected = defaultdict(list)
    for row in payments:
        if row['_entity'] and row['_selected'] and not row['_transfer']:
            selected[row['_entity']].append(row)
    output = []
    for entity, copies in evidence.items():
        copies.sort(key=lambda row: (row['source_collection'] != 'orders', row['source_collection'] != 'estimates_invoices', row['id']))
        owner = copies[0]
        if not in_period(owner['date'], start, end, undated=True):
            continue
        total = money(owner['net_sales']) if owner['source_collection'] == 'orders' else money(owner['total'])
        related = [row for row in selected[entity] if row['kind'] in ('customer_receipt', 'customer_refund')]
        valid = all(row['amount'] is not None and not row['_conflict'] for row in related)
        paid = None
        if related and valid:
            paid = sum((money(row['amount']) * (1 if row['direction'] == 'received' else -1) for row in related), ZERO)
        elif not related:
            zero_evidence = [amount_field(row['_raw'], ('payment_received', 'paid_amount', 'paid'))[0] for row in copies]
            if ZERO in zero_evidence and not any(value not in (None, ZERO) for value in zero_evidence):
                paid = ZERO
        cancelled = norm(owner['status']) in CANCELLED
        balance = total - paid if total is not None and paid is not None and not owner.get('conflict') else None
        row = {'id': 'balance:' + entity, 'source': owner['source'], 'source_collection': owner['source_collection'],
               'source_record_id': owner['source_record_id'], 'record_id': owner['record_id'],
               'order_number': owner.get('order_number', ''), 'invoice_number': owner.get('number', ''),
               'date': owner['date'], 'customer': owner['customer'], 'status': owner['status'],
               'total': money_text(total) if total is not None else None,
               'paid': money_text(paid) if paid is not None else None,
               'balance': money_text(balance) if balance is not None else None,
               'included_in_balance': bool(balance is not None and not cancelled and (owner['date'] or period == 'all')),
               'issues': list(owner['issues']), 'issue_codes': list(owner['issue_codes']),
               'source_ids': [item['id'] for item in copies],
               'source_copies': [financial_copy(item) for item in copies],
               'payment_ids': [item['id'] for item in related],
               'balance_basis': 'Current recorded balance for the selected order/document date; not an historical as-of balance.'}
        if paid is None and not cancelled:
            add_issue(row, 'unknown_paid_balance', 'Paid amount is missing or conflicted; no zero payment or outstanding balance is assumed.')
        if balance is not None and balance < ZERO:
            add_issue(row, 'credit_balance', 'Recorded payments exceed the recorded net obligation; retain as a credit for review.')
        owner['paid_amount'], owner['balance'] = row['paid'], row['balance']
        output.append(row)
    return output


def overview(request, *, period='month', month='', year='', from_date='', to_date=''):
    spending.guard(request)
    start, end, month, year = spending.period_bounds(period, month, year, from_date, to_date)
    from app.routers import accounting_ledger, document_vault, workspaces
    root = Path(request.app.state.data_dir)
    # Do not call workspaces.location(), ledger.path(), or SaddlebackStore.get_all:
    # those helpers can create directories or rewrite stores during a read.
    with workspaces._lock, document_vault._lock, accounting_ledger.LOCK:
        # Reconcile expense/payment identities across all dates before selecting
        # the requested period; an expense and its payment can be in different months.
        spend = spending.overview(request, period='all')
        current_expenses, legacy, expense_documents = spending.read_sources(request)
        if not isinstance(legacy.get('orders', []), list):
            raise HTTPException(409, 'Historical SDC orders have an invalid structure; no records were changed')
        base = root / 'business_workspaces/sdc'
        raw_orders = read_list(base / 'orders.json', 'SDC orders')
        raw_invoices = read_list(base / 'estimates_invoices.json', 'SDC invoices')
        raw_receivables = read_list(base / 'receivables.json', 'SDC receivables')
        raw_payments = read_list(root / 'accounting_ledger/sdc/payments.json', 'SDC payment ledger')
    orders, issues, deduplicated = canonical_orders(raw_orders, legacy.get('orders', []))
    order_ids, order_refs, estimate_ids = defaultdict(set), defaultdict(set), defaultdict(set)
    for row in orders:
        for value in row['_ids']:
            index_add(order_ids, value, row['id'])
        for value in row['_refs']:
            index_add(order_refs, value, row['id'])
        index_add(estimate_ids, row['source_estimate_id'], row['id'])
    documents, document_issues = canonical_documents(raw_invoices, raw_receivables, order_ids, order_refs, estimate_ids)
    issues.extend(document_issues)
    ledger, ledger_issues = ledger_rows(raw_payments, order_ids, order_refs, documents)
    issues.extend(ledger_issues)
    expenses = expense_projection(spend, current_expenses, legacy, ledger, start, end, period, expense_documents)
    payments = list(ledger)
    for source in [*orders, *documents]:
        summary = paid_summary(source)
        if summary:
            payments.append(summary)
    for order in orders:
        summary = order_refund_summary(order)
        if summary:
            payments.append(summary)
    reconcile_payment_summaries(payments)
    receivables = balances(orders, documents, payments, start, end, period)
    visible_orders = [row for row in orders if in_period(row['date'], start, end, undated=True)]
    for row in visible_orders:
        row['included_in_sales'] = bool(row['total'] is not None and not row['conflict'] and not row['cancelled'] and (row['date'] or period == 'all'))
    visible_payments = [row for row in payments if in_period(row['date'], start, end, undated=True)]
    for row in visible_payments:
        row['included_in_cash_flow'] = bool(row['_selected'] and not row['_conflict'] and not row['_transfer'] and row['amount'] is not None and row['direction'] in ('received', 'sent') and row['date'])
        if not row['included_in_cash_flow'] and not row['exclusion_reason']:
            row['exclusion_reason'] = 'Missing/invalid date, amount, direction or conflicting evidence; excluded from cash-flow totals.'
    undated = [dict(public(row), scope='all_time_history',
                    included_in_undated_summary=bool(row['amount'] is not None and not row['_conflict'])) for row in payments
               if row['_summary'] and row['direction'] == 'received' and row['_selected'] and not row['_transfer'] and not row['date']]
    history_amount = sum((money(row['amount']) for row in undated if row['included_in_undated_summary']), ZERO)
    included_orders = [row for row in visible_orders if row['included_in_sales']]
    gross = sum((max(money(row['total']), ZERO) for row in included_orders), ZERO)
    order_refunds = money_sum(included_orders, 'refund_amount')
    net_sales = None if any(row['refund_amount'] is None for row in included_orders) else gross - order_refunds
    cash_payments = [row for row in visible_payments if row['included_in_cash_flow']]
    receipts = money_sum([row for row in cash_payments if row['direction'] == 'received' and row['kind'] != 'expense_refund'], 'amount')
    customer_refunds = money_sum([row for row in cash_payments if row['kind'] == 'customer_refund'], 'amount')
    expense_cash = [row for row in expenses if row['included_in_cash_flow']]
    expense_cash_out = sum((money(row['amount']) for row in expense_cash if money(row['amount']) >= ZERO), ZERO)
    expense_cash_refund = -sum((money(row['amount']) for row in expense_cash if money(row['amount']) < ZERO), ZERO)
    expense_cash_refund += money_sum([row for row in cash_payments if row['kind'] == 'expense_refund'], 'amount')
    cash_out = expense_cash_out + money_sum([row for row in cash_payments if row['direction'] == 'sent'], 'amount')
    included_expenses = [row for row in expenses if row['included_in_expenses']]
    expense_out = sum((money(row['amount']) for row in included_expenses if money(row['amount']) >= ZERO), ZERO)
    expense_refunds = -sum((money(row['amount']) for row in included_expenses if money(row['amount']) < ZERO), ZERO)
    by_use = {scope: money_sum([row for row in included_expenses if row['expense_scope'] == scope], 'amount')
              for scope in spending.SCOPES}
    expense_groups = {}
    for row in expenses:
        name = row['category']
        group = expense_groups.setdefault(name, {'id': name, 'name': name, 'outflows': ZERO, 'refunds': ZERO, 'net': ZERO, 'count': 0, 'review_count': 0})
        group['count'] += 1
        group['review_count'] += bool(row['issues'])
        if row['included_in_expenses']:
            amount = money(row['amount'])
            group['net'] += amount
            group['outflows' if amount >= ZERO else 'refunds'] += abs(amount)
    for group in expense_groups.values():
        for key in ('outflows', 'refunds', 'net'):
            group[key] = money_text(group[key])
    issues.extend(spend['issues'])
    review_rows = [*visible_orders, *visible_payments, *expenses, *receivables]
    financial_issues = {'invalid_amount', 'invalid_refund', 'invalid_direction', 'undated', 'conflict', 'ambiguous_reference',
                        'unmatched_reference', 'summary_disagrees', 'unknown_paid_balance', 'paid_status_only', 'invalid_provenance'}
    # Individual source entries are bounded by spending.money(). A computed
    # balance can legitimately exceed that per-entry bound after many payments;
    # it is already finite Decimal arithmetic and must not be reparsed as input.
    known_balances = [Decimal(row['balance']) for row in receivables if row['included_in_balance']]
    summary = {
        'order_count': len(visible_orders), 'included_order_count': len(included_orders),
        'gross_order_sales': money_text(gross), 'order_refunds': money_text(order_refunds),
        'net_order_sales': money_text(net_sales) if net_sales is not None else None,
        'business_expenses': money_text(by_use['business']),
        'personal_expenses': money_text(by_use['personal']),
        'unclassified_expenses': money_text(by_use['unclassified']),
        'other_uncategorized_expenses': money_text(money_sum(
            [row for row in included_expenses if norm(row['category']) in ('other','uncategorized')], 'amount')),
        'order_sales_less_business_expenses': money_text(net_sales - by_use['business']) if net_sales is not None else None,
        'cancelled_order_count': sum(row['cancelled'] for row in visible_orders),
        'recorded_receipts': money_text(receipts), 'recorded_customer_refunds': money_text(customer_refunds),
        'net_recorded_receipts': money_text(receipts - customer_refunds),
        'expense_outflows': money_text(expense_out), 'expense_refunds': money_text(expense_refunds),
        'net_expenses': money_text(expense_out - expense_refunds), 'recorded_expense_refunds': money_text(expense_cash_refund),
        'recorded_cash_outflows': money_text(cash_out), 'net_recorded_cash_flow': money_text(receipts + expense_cash_refund - cash_out),
        'outstanding_balance': money_text(sum((balance for balance in known_balances if balance > ZERO), ZERO)),
        'outstanding_record_count': sum(balance > ZERO for balance in known_balances),
        'recorded_credit_balance': money_text(-sum((balance for balance in known_balances if balance < ZERO), ZERO)),
        'undated_paid_summary': money_text(history_amount), 'undated_paid_summary_count': len(undated),
        'review_count': sum(bool(row['issues']) for row in review_rows) + len(issues),
        'partial': bool(issues) or any(financial_issues.intersection(row['issue_codes']) for row in review_rows),
        'deduplicated_order_count': deduplicated,
        'excluded_transfer_count': sum(row['_transfer'] for row in visible_payments) + sum(row['_transfer'] for row in expenses),
        'unallocated_payment_count': sum('unallocated_payment' in row['issue_codes'] for row in visible_payments),
    }
    basis = [
        'Sales use recorded order totals on order dates. Linked invoices and receivable copies are not additional sales. Cancelled/voided orders are excluded.',
        'Recorded money received uses an explicit numeric payment amount and payment date. Paid or Delivered status, order dates and creation/upload dates never become a payment date. Records are not bank-verified.',
        'Linked payment-ledger records take precedence over paid summaries. Distinct invoice summaries may be combined only through explicit source IDs or unique reference numbers; customer names and equal amounts never establish a link.',
        'Undated paid summaries are shown separately across all history and excluded from dated receipts/cash flow, even in All time. Unknown amounts remain blank.',
        'Expense categories reuse the Spending projection. Explicit transfers/card repayments are excluded. Order tax, shipping, fees and cost-of-goods fields are not automatically added as expenses.',
        'Recorded cash flow combines dated receipts, expenses and outgoing payments. Explicit expense links and unique Atlas supplier payments matching the Amex card ending, date, supplier and amount count once. Unallocated payments remain visible for reconciliation.',
        'Outstanding balances are current known balances on obligations selected by order/document date, not historical as-of balances. Missing paid amounts remain unknown.',
        'All-time expense totals can contain undated spending; cash-flow totals always require dates. These are record-based subtotals for review/export, not tax deductions, complete net profit or a bank reconciliation.',
    ]
    return {'ok': True, 'workspace': 'sdc', 'currency': 'USD',
            'filters': {'period': period, 'month': month, 'year': year, 'from_date': start, 'to_date': end},
            'summary': summary,
            'breakdowns': {'sales_by_category': sales_breakdown(visible_orders, 'category'),
                           'sales_by_channel': sales_breakdown(visible_orders, 'channel'),
                           'expenses_by_category': sorted(expense_groups.values(), key=lambda row: row['name'].casefold())},
            'orders': [public(row) for row in sorted(visible_orders, key=lambda row: (row['date'], row['id']), reverse=True)],
            'payments': [public(row) for row in sorted(visible_payments, key=lambda row: (row['date'], row['id']), reverse=True)],
            'expenses': [public(row) for row in expenses], 'receivables': receivables,
            'undated_paid_summaries': undated, 'issues': issues, 'basis': basis}
