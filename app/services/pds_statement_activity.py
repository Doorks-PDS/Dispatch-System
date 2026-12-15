"""Prepare PDS statement lines for office review from the original attachment."""
from collections import defaultdict
from pathlib import Path
import re
from fastapi import HTTPException

from app.services import statement_review as review
from app.services.statement_categories import category_key, charge_category


def roster_names(request):
    """Only names explicitly present in PDS may expand a shortened card imprint."""
    from app.services.sdc_spending import read_json
    names = set()
    for key in ('employees_store', 'users_store'):
        path = getattr(getattr(request.app.state, key, None), 'path', None)
        if path:
            for row in read_json(Path(path), {}, 'PDS staff').get('items', []):
                if isinstance(row, dict) and row.get('name'):
                    names.add(' '.join(row['name'].split()))
    return names


def printed_name(value, names):
    raw = ' '.join(str(value or '').split())
    parts = raw.casefold().split()
    if len(parts) < 2:
        return raw
    def matches(name):
        words = name.casefold().split()
        return len(words) >= 2 and (words[0] == parts[0] and
            (words[-1] == parts[-1] or len(parts[-1]) >= 5 and words[-1][:-1] == parts[-1]))
    exact = [n for n in names if n.casefold() == raw.casefold()]
    candidates = exact or sorted(n for n in names if matches(n))
    return candidates[0] if len(candidates) == 1 else raw


def prepare(request, rows):
    from app.routers import accounting
    if not rows or any(not row.get('date') or not row.get('vendor') or review.cents(row.get('amount')) is None or
                       row.get('direction_unknown') or row.get('currency') not in (None, '', 'USD') for row in rows):
        raise HTTPException(422, 'Review the statement dates, amounts, currency and debit or credit direction.')
    names = roster_names(request)
    history = defaultdict(list)
    for record in accounting.read(accounting.paths(request), 'statements'):
        if not record.get('deleted_at'):
            for line in record.get('transactions', []):
                if line.get('category_reviewed_at') or line.get('scope_reviewed_at'):
                    history[category_key(line.get('vendor'))].append(line)
    result = []
    for source in rows:
        row = dict(source)
        holder = row.get('cardholder') or row.get('employee', '')
        row['employee'] = printed_name(holder, names)
        category_history = [item for item in history[category_key(row['vendor'])] if item['date'] <= row['date']]
        row['category'] = charge_category(row, [line for line in category_history if line.get('category_reviewed_at')])
        reason = review.excluded(row)
        row['exclude_from_expenses'] = bool(reason and not (reason == 'Credit or deposit' and (row.get('refund') or re.search(r'\brefund\b',row['vendor'],re.I))))
        known_scope = {item['expense_scope'] for item in category_history if item.get('scope_reviewed_at') and item.get('expense_scope') in ('business','personal')
                       and row.get('card_last4') and item.get('card_last4') == row['card_last4']}
        default_business = (re.match(r'^openai(?:\W|$)',row['vendor'],re.I) or
                            str(source.get('category','')).casefold() == 'business services-advertising services')
        row['expense_scope'] = (next(iter(known_scope)) if len(known_scope) == 1 else
                                'business' if not known_scope and default_business else 'unclassified')
        result.append(row)
    dates = [line['date'] for line in result]
    issuers = {line['issuer'] for line in result if line.get('issuer')}
    return accounting.sanitize('statements', dict(document_type='Financial statement', period_start=min(dates),
        period_end=max(dates), issuer=issuers.pop() if len(issuers) == 1 else '', transactions=result))
