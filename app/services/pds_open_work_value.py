"""Office planner ranking using estimates linked to a specific ticket."""
from collections import Counter, defaultdict
from functools import lru_cache
from math import isfinite
from pathlib import Path
from urllib.parse import quote
import logging
import re

from app.routers import document_vault
from app.services.documents_store import document_amounts
from app.services.pds_external_estimate import number


def native_total(doc):
    try:
        items = doc['items']
        if not items:
            return None
        lines = [dict(total=float(i['qty']) * float(i['rate']), taxable=bool(i.get('taxable', True))) for i in items]
        total = document_amounts(lines, float(doc['tax_rate']))[-1]
        return round(total, 2) if isfinite(total) and total >= 0 else None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


@lru_cache(maxsize=512)
def printed_total(path, modified, size):
    from pypdf import PdfReader
    if size > 12 * 1024 * 1024:
        return None
    try:
        pages = PdfReader(path).pages
        if len(pages) > 40 or not len(pages):
            return None
        text = pages[-1].extract_text(extraction_mode='layout') or ''
        amounts = set(re.findall(r'^\s*(?:grand\s+total|estimate\s+total|total)\s*:?\s*\$?\s*(\d[\d,]*\.\d{2})[ \t]*$', text, re.I | re.M))
        if len(amounts) == 1:
            return number(amounts.pop())
    except Exception:
        logging.getLogger(__name__).debug('Could not read linked estimate total', exc_info=True)
    return None


def enrich(request, jobs, rows):
    store = getattr(request.app.state, 'documents_store', None)
    if not store:
        return
    by_id = {r['id']: r for r in rows if r['kind'] != 'task'}
    counts = Counter(str(j.get('job_number') or '').strip().casefold() for j in jobs)
    by_number = {n: r for r in by_id.values() if (n := str(r['number'] or '').strip().casefold()) and counts[n] == 1}
    candidates = defaultdict(list)
    for doc in store.list_indexed_documents():
        if doc.get('type') != 'estimate':
            continue
        row = by_id.get(doc['job_id']) if doc.get('job_id') else by_number.get(str(doc.get('job_number') or '').strip().casefold())
        if row:
            identifier = str(doc.get('number') or '')
            filename = str(doc.get('filename') or '')
            url = '/documents/download/' + quote(filename,safe='') + '?inline=1' if filename == identifier + '.pdf' and Path(filename).name == filename else ''
            candidates[row['id']].append((identifier.casefold(), native_total(doc), url, identifier))
    folder, index = document_vault.paths(request, 'pds')
    for doc in document_vault.read(index):
        row = by_number.get(str(doc.get('job_number') or '').strip().casefold())
        if not row or (doc.get('library_scope'),doc.get('source'),doc.get('document_type')) != ('business','external','estimate'):
            continue
        fields = doc.get('extracted') or {}
        value = number(fields.get('grand_total')) if isinstance(fields, dict) else None
        path = folder/'attachments'/Path(doc.get('attachment') or '').name
        if value is None and path.suffix.lower() == '.pdf':
            try:
                stat = path.stat()
                value = printed_total(path, stat.st_mtime_ns, stat.st_size)
            except OSError:
                pass
        identifier = str(doc.get('document_number') or '')
        url = '/document-vault/pds/' + quote(str(doc['id']),safe='') + '/file?inline=true' if doc.get('id') and doc.get('attachment') else ''
        candidates[row['id']].append((identifier.casefold(), float(value) if value is not None else None, url, identifier))
    for key, options in candidates.items():
        row = by_id[key]
        preferred = str(row.get('sent_estimate') or row.get('estimate') or '').casefold()
        selected = [option for option in options if preferred and option[0] == preferred] or options
        if len({(ref, amount) for ref, amount, _, _ in selected}) == 1 and selected[0][1] is not None:
            row['estimate_total'] = selected[0][1]
            row['estimate_sources'] = [dict(number=ref, url=url) for url,ref in dict.fromkeys((r[2], r[3]) for r in selected)]


def rank(row):
    bucket = row['bucket']
    amount = row.get('estimate_total') if bucket in ('dispatch','parts_on_order') else None
    return (('dispatch','sales_lead','parts_on_order','task').index(bucket), amount is None,
            -(amount or 0), row.get('created_at') or row.get('previous') or '9999', row['id'])
