"""Customer-facing PDS document references and opt-in ticket enclosures."""
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import quote

from fastapi import HTTPException

from app.services.pds_mail_signature import signed_text

FILE_LIMIT = 10 * 1024 * 1024
TOTAL_LIMIT = 20 * 1024 * 1024
FILE_COUNT = 10
UNSAFE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]')


def _label(value):
    return ' '.join(str(value or '').split()).upper()


def _same_customer(doc, job):
    if doc.get('customer_id') and job.get('customer_id') and doc['customer_id'] != job['customer_id']:
        return False
    name = _label(job.get('customer') or job.get('customer_name'))
    return not doc.get('customer') or _label(doc['customer']) == name


def _approved_number(request, doc, job, documents):
    """Require approval on the actual source or one unambiguous ticket estimate."""
    from app.services.pds_document_activity import read_approval_items, _boolean
    if not job:
        return ''
    source = _label(doc.get('source_estimate_number') or doc.get('external_estimate_number'))
    linked = {_label(job.get(k)) for k in ('estimate_number', 'sent_quote_number')} - {''}
    if not source and len(linked) != 1:
        return ''
    number = source or next(iter(linked))
    if not re.fullmatch(r'[A-Z0-9][A-Z0-9_. /-]{0,39}', number) or not re.search(r'\d', number):
        return ''
    candidates = [row for row in documents if isinstance(row, dict)
                  and row.get('type') == 'estimate' and _label(row.get('number')) == number]
    if len(candidates) > 1:
        return ''
    if candidates:
        estimate = candidates[0]
        if (estimate.get('_read_only_pdf_fallback') or (estimate.get('platform') or estimate.get('workspace') or 'pds') != 'pds'
                or not _same_customer(estimate, job)
                or estimate.get('job_id') and estimate['job_id'] != job.get('id')
                or estimate.get('job_number') and _label(estimate['job_number']) != _label(job.get('job_number'))):
            return ''
    approval = read_approval_items(request).get('estimate:' + number, {})
    if 'approved' in approval:
        if (_boolean(approval['approved']) is not True or not _same_customer(approval, job)
                or approval.get('estimate_number') and _label(approval['estimate_number']) != number
                or approval.get('filename') and _label(approval['filename']) != number + '.PDF'):
            return ''
        if linked == {number} or candidates and (candidates[0].get('job_id') or candidates[0].get('job_number')):
            return number
        return ''
    return number if linked == {number} and _boolean(job.get('approved')) is True else ''


def invoice_greeting(request, doc, job, documents):
    estimate = _approved_number(request, doc, job, documents)
    refs = ['APPROVED ESTIMATE #' + estimate] if estimate else []
    # The customer's billing PO is distinct from any supplier purchase orders on this ticket.
    po = _label(doc.get('po_number')) or _label(job.get('po_number'))
    po = re.sub(r'^(?:P\.?O\.?\s*#\s*|#\s*)', '', po)
    if po not in {'', 'N/A', 'NONE', 'NA', 'TBD', 'PENDING', '-'} and len(po) <= 100 and not UNSAFE.search(po):
        refs.append('PO #' + po)
    return 'Hello,' + (' (' + ' / '.join(refs) + ')' if refs else '')


def _component(value):
    return (isinstance(value, str) and value and value not in {'.', '..'}
            and not re.search(r'[/\\\x00-\x1f\x7f]', value) and value.isprintable())


def _candidates(request, job):
    from app.routers.documents import signoff_jobs, signoff_number
    ident = job['id']
    store = request.app.state.documents_store
    docs = getattr(store, 'list_indexed_documents', store.list_documents)()
    job_number = signoff_number(job.get('job_number'))
    unique = None
    for doc in docs:
        if (not isinstance(doc, dict) or doc.get('type') != 'signoff' or doc.get('_read_only_pdf_fallback')
                or (doc.get('platform') or doc.get('workspace') or 'pds') != 'pds' or not _same_customer(doc, job)):
            continue
        name = doc.get('filename')
        if not _component(name) or not name.lower().startswith('signoff') or not name.lower().endswith('.pdf'):
            continue
        if doc.get('job_number') and signoff_number(doc['job_number']) != job_number:
            continue
        if doc.get('job_id'):
            if doc['job_id'] != ident:
                continue
        else:
            if not doc.get('job_number') or not job_number:
                continue
            if unique is None:
                unique = len(signoff_jobs(request, job_number)) == 1
            if not unique:
                continue
        yield store.dir.resolve() / name, 'Sign-off', '/documents/download/', doc.get('id')
    root = getattr(request.app.state.calendar_store, 'upload_root', None)
    if not root:
        return
    folder = Path(root).resolve() / ident
    base = '/calendar/jobs/' + quote(ident, safe='') + '/'
    for owner in [job, *(job.get('completion_forms') or [])]:
        if not isinstance(owner, dict):
            continue
        if owner is job:
            location, title, url = folder / 'job', 'Job attachment', base
        else:
            form = owner.get('id')
            if not _component(form):
                continue
            location = folder / 'completion' / form
            title = 'Completion' + (' · ' + str(owner['date'])[:10] if owner.get('date') else '')
            url = base + 'completion/' + quote(form, safe='') + '/'
        for att in owner.get('attachments') or []:
            if isinstance(att, str):
                att = {'filename': att}
            if isinstance(att, dict) and _component(att.get('filename')):
                yield location / att['filename'], title, url + 'attachments/', att.get('attachment_id')


def choices(request, job):
    """Build opaque choices from the validated ticket. Ignore any saved absolute paths."""
    if not job or not _component(job.get('id')) or (job.get('platform') or job.get('workspace') or 'pds') != 'pds':
        return {}
    result = {}
    seen = set()
    for path, source, base, entry in _candidates(request, job):
        if (path in seen or len(path.name) > 156
                or path.suffix.lower() not in {'.jpg', '.jpeg', '.png', '.webp', '.pdf'}):
            continue
        try:
            if path.resolve() != path or not path.is_file():
                continue
            stat = path.stat()
        except (OSError, RuntimeError):
            continue
        if not 0 < stat.st_size <= FILE_LIMIT:
            continue
        seen.add(path)
        url = base + quote(path.name, safe='') + '?inline=true'
        identity = [job['id'], url, entry, stat.st_size, stat.st_mtime_ns]
        key = sha256(json.dumps(identity).encode()).hexdigest()
        result[key] = (dict(id=key, filename=path.name, source=source, size=stat.st_size, url=url), path)
    return result


def selected_files(request, snapshot, ids, *, include_bytes=False):
    from app.routers.pds_supplier_quotes import _file_type
    if (not isinstance(ids, list) or len(ids) > FILE_COUNT
            or any(not isinstance(k, str) or not re.fullmatch('[a-f0-9]{64}', k) for k in ids)
            or len(ids) != len(set(ids))):
        raise HTTPException(422, 'Select up to ten distinct ticket attachments.')
    job = request.app.state.calendar_store.get_job(snapshot['job_id']) if snapshot['job_id'] else None
    options = choices(request, job)
    total = snapshot['pdf_size']
    used = {snapshot['filename'].casefold()}
    manifests, attached = [], []
    for key in ids:
        if key not in options:
            raise HTTPException(409, 'An attachment changed or is missing from this job. Review the files.')
        meta, path = options[key]
        total += meta['size']
        if total > TOTAL_LIMIT:
            raise HTTPException(422, 'Choose at most 20 MB total, including the document.')
        try:
            if path.resolve() != path:
                raise HTTPException(409, 'Attachment changed. Review the files.')
            with path.open('rb') as stream:
                data = stream.read(meta['size'] + 1)
        except (OSError, RuntimeError) as exc:
            raise HTTPException(409, 'Attachment unavailable. Review the files.') from exc
        if len(data) != meta['size']:
            raise HTTPException(409, 'Attachment changed. Review the files.')
        name = path.name
        suffix = 1
        while name.casefold() in used:
            suffix += 1
            name = f'{path.stem}-{suffix}{path.suffix}'
        used.add(name.casefold())
        _, mime = _file_type(name, data)
        manifests.append(dict(meta, filename=name, sha256=sha256(data).hexdigest()))
        if include_bytes:
            attached.append((name, mime, data))
    return manifests, attached


def customize(request, snap, selection, base, *, approving=False):
    """Bind edits to the precise default copy, then bind each file to its specific bytes."""
    ids = selection.get('attachment_ids') or []
    text = selection.get('text')
    expected = selection.get('preview_fingerprint')
    if expected or ids or text is not None:
        if not base or expected != base:
            raise HTTPException(409, 'The email preview changed. Review the message and files again.')
    if text is not None:
        if not isinstance(text, str) or not text.strip() or len(text) > 12000 or UNSAFE.search(text):
            raise HTTPException(422, 'Enter a message of 1–12,000 characters.')
        text = signed_text(text.replace('\r\n', '\n').replace('\r', '\n').strip(), snap['kind'])
        if not text or len(text) > 12000:
            raise HTTPException(422, 'Enter a message of 1–12,000 characters including the sign-off.')
        if text != snap['text']:
            snap.update(text=text, preview_fingerprint=base)
    if ids:
        manifests, attached = selected_files(request, snap, ids, include_bytes=approving)
        snap.update(attachments=manifests, preview_fingerprint=base)
        return attached
    return []
