"""Share accepted, numbered Moses Center estimates with the document delivery history."""
import hashlib
import json
import logging
import re
from pathlib import Path
from functools import lru_cache

from app.services import moses_pds_document_email as mail
from app.services.file_transaction import atomic_write_text


def receipt(request, draft):
    filename = draft.get('estimate_file') or ''
    if (not draft.get('case_id') or draft.get('status') != 'submitted' or not draft.get('provider_id')
            or not draft.get('to') or not re.fullmatch(r'RE[0-9]+\.pdf', filename)):
        return None
    hashes = [part.get('sha256') for part in draft.get('attachments', []) if part.get('filename') == filename]
    if len(hashes) != 1 or not re.fullmatch('[a-f0-9]{64}', hashes[0] or ''):
        return None
    doc = request.app.state.documents_store.get_document(filename)
    if not doc or doc.get('type') != 'estimate' or (doc.get('platform') or 'pds') != 'pds' or doc.get('number') != filename[:-4]:
        return None
    # Office correspondence stays in its private thread. Only document delivery metadata is shared.
    snapshot = dict(kind='estimate', number=doc['number'], filename=filename, customer=doc.get('customer', ''),
                    subject='Estimate '+doc['number'], workspace='pds', job_id=doc.get('job_id') or '',
                    job_number=doc.get('job_number') or '', to=draft['to'][0], to_recipients=draft['to'],
                    cc_recipients=draft.get('cc', []), pdf_sha256=hashes[0], reply_to=draft.get('reply_to',''))
    if snapshot['job_id']:
        from app.services.pds_document_activity import _linked_job
        job = request.app.state.calendar_store.get_job(snapshot['job_id'])
        linked = _linked_job(doc,[job]) if job else None
        snapshot.update(job_id=linked['id'] if linked else '',job_number=linked['job_number'] if linked else '')
    snapshot['from'] = draft.get('from','')
    return dict(id='center-'+draft['id'], state='sent', provider_message_id=draft['provider_id'],
                delivery_status='accepted_by_provider', source='moses_center', completed_at=draft.get('updated_at'),
                requested_by=draft.get('sent_by'), snapshot=snapshot)


def sync_accepted(request, draft):
    event = receipt(request,draft)
    if not event:
        return
    path = mail._file(request)
    with mail._locked(path):
        history = mail._load(path)
        if any(r.get('provider_message_id') == event['provider_message_id'] for r in history):
            return
        history.append(event)
        mail._save(path,history)
    snap = event['snapshot']
    if snap['job_id']:
        job = request.app.state.calendar_store.get_job(snap['job_id'])
        if job and job.get('status') in ('Sales Lead','New','To Be Quoted','Quote','Complete/Quote','Quote Sent'):
            mail._sync_sent_document_status(request,snap)


def import_previous(request):
    folder = Path(request.app.state.data_dir)/'pds_business_mail'
    marker = folder/'.estimate-receipts-v1'
    if not folder.is_dir() or marker.exists():
        return
    path = mail._file(request)
    with mail._locked(path):
        if marker.exists():
            return
        history = mail._load(path)
        known = {r.get('provider_message_id') for r in history}
        added = []
        for source in folder.glob('*/*.json'):
            try:
                event = receipt(request,json.loads(source.read_text()))
            except (ValueError, FileNotFoundError):
                logging.getLogger(__name__).warning('Skipped unreadable historical business email')
                continue
            if event and event['provider_message_id'] not in known:
                known.add(event['provider_message_id'])
                added.append(event)
        if added:
            history.extend(sorted(added,key=lambda row: row.get('completed_at') or ''))
            history.sort(key=lambda row:row.get('completed_at') or row.get('requested_at') or '')
            mail._save(path,history)
        atomic_write_text(marker,'1')

@lru_cache(maxsize=4096)
def _pdf_hash(path, inode, mtime, size):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def current_receipt(store, doc, events):
    """An issued previous revision cannot mark its replacement as emailed."""
    path = store.dir / doc['filename'] if hasattr(store,'dir') and doc.get('filename') else None
    digest = None
    for event in reversed(events):
        snap = event['snapshot']
        expected = snap.get('source_pdf_sha256') or snap.get('pdf_sha256')
        if not expected:
            return event
        if path is None or not path.is_file():
            continue
        if digest is None:
            info = path.stat()
            digest = _pdf_hash(path,info.st_ino,info.st_mtime_ns,info.st_size)
        if digest == expected:
            return event
    return None
