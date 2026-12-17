"""Match a customer's written approval to an issued PDS estimate and its job."""
import hashlib
import json
import re
from datetime import datetime, timezone
from email.utils import parseaddr
from pathlib import Path

from fastapi import HTTPException

from app.services import moses_pds_document_email as mail
from app.services.file_transaction import file_transaction
from app.services.pds_visit_slot import open_work_bucket


def scheduling_request(answer):
    return re.search(
        r"(?:^|[.!?]\s+|\n)\s*(?:(?:can|could) (?:we|you) |please )?"
        r"(?:get (?:this|it) on the schedule|schedule (?:this|it|the work)|"
        r"(?:come|stop) (?:by|out)|put (?:us|this|it) on the schedule|book (?:us|it|this)) (?:for |on )?"
        r"((?:next |this )?(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday))"
        r"(?: please)?[.?!\s]*$",answer,re.I)


BILLING_PO = re.compile(
    r'\b(?:please\s+)?invoice\s+(?:against|under|using)\s+(?:purchase\s+order\s*#?\s*)?'
    r'((?:PO\s*[-#]?\s*)?\d[\w-]*)\b', re.I,
)


def latest_response(body):
    """Read approval, billing and scheduling instructions from the same unquoted text."""
    return re.split(
        r'(?im)^\s*(?:>|from:|sent:|on .{3,250} wrote:|begin forwarded message:|[- ]*(?:original message|forwarded message)[- ]*)',
        body, maxsplit=1,
    )[0]


def requested_billing_po(body):
    numbers = {re.sub(r'[\s#]', '', m.upper()) for m in BILLING_PO.findall(latest_response(body))}
    return next(iter(numbers)) if len(numbers)==1 else ''


def reference(subject, body):
    # A quoted approval invitation is never a customer's answer.
    newest = latest_response(body)
    numbers = {n.upper() for n in re.findall(r'\bRE\d{5,}\b', subject + '\n' + newest, re.I)}
    if len(numbers) != 1:
        return '', False
    number = numbers.pop()
    billing = requested_billing_po(newest)
    if BILLING_PO.search(newest) and not billing:
        return number, False
    # Handle a greeting before looking for sign-offs. A thank-you opener after
    # "Hi Moses," would otherwise truncate the customer's actual decision.
    newest = re.sub(r'\blet\s+me\s+know\s+if\s+you\s+need\s+anything\s+else\s+from\s+me\s+to\s+get\s+started[.!]?', '',newest,flags=re.I)
    decision = re.sub(r"^\s*(?:hi|hello|good morning|good afternoon)(?:[ \t]+[\w'’-]+){0,3}[,!.]?[ \t]*\r?\n\s*", '',newest,count=1,flags=re.I)
    decision = re.sub(r'^\s*thank\s+you\s+for\s+(?:the|your)\s+update[.!]\s*','',decision,count=1,flags=re.I)
    answer = re.split(
        r'(?im)^\s*(?:thank(?:s| you)\b|regards\b|best regards\b|--\s*$|sent from my|get outlook for)',
        decision, maxsplit=1,
    )[0].strip()
    # A signed approval may omit a sign-off. Only strip a recognizable contact
    # block after an explicit numbered approval; a follow-up instruction stays.
    lines = [line.strip() for line in answer.splitlines() if line.strip()]
    if len(lines) >= 3 and re.fullmatch(r'approved\s+' + number + r'[.!]?',lines[0],re.I):
        name = r"[A-ZÀ-ÖØ-Þ][\w'’.-]+(?:\s+[A-ZÀ-ÖØ-Þ][\w'’.-]+){1,3}"
        title = r'(?:(?:senior|assistant|property|facilities|operations|project|service|building|regional)\s+)*(?:manager|director|engineer|supervisor|coordinator|officer|administrator)'
        contact = r'(?:(?:e-?mail|e)\s*:\s*)?[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:(?:office|mobile|cell|phone|tel|[ocm])\s*[:.]?\s*)?[+\d(][\d ().-]{8,24}'
        if (re.fullmatch(name,lines[1]) and any('@' in line for line in lines[2:])
                and all(re.fullmatch(title+'|'+contact,line,re.I) for line in lines[2:])):
            answer = lines[0]
    # A separate scheduling request can accompany explicit, unconditional approval.
    scheduling = scheduling_request(answer)
    if scheduling:
        answer=answer[:scheduling.start()].strip()
    # Accept explicit billing instructions alongside an approval. Never use a PO
    # found only in a signature, or discard unrecognized conditions on the work.
    if billing:
        if requested_billing_po(answer) != billing:
            return number, False
        answer = ' '.join(BILLING_PO.sub('',answer).split())
        answer = re.sub(r'\binclude the po number on the invoice(?: so it processes without delay)?[.!]?', '',answer,flags=re.I)
        answer = ' '.join(answer.split())
    affirmative = re.fullmatch(
        r'(?:approved|i approve|we approve|please proceed|you have (?:our|my) approval|(?:please )?move forward as proposed)'
        + r'(?:[ ,:-]+(?:estimate\s*#?\s*)?' + number + r')?(?:[,.! ]+please proceed)?[.!\s]*',
        answer, re.I,
    )
    conditions = re.search(r"\b(?:if|unless|pending|except|only|but|not|don't|hold|subject to|provided that|conditional)\b", newest, re.I)
    return number, bool(affirmative and not conditions)


def issued_versions(req, filename, recipient):
    for record in mail._load(mail._file(req)):
        if record.get('state') != 'sent' or not record.get('provider_message_id'):
            continue
        snapshot = record.get('snapshot', {})
        addresses = snapshot.get('to_recipients') or [snapshot.get('to', '')]
        if (snapshot.get('kind') == 'estimate' and snapshot.get('number') == filename[:-4]
                and recipient in {addr.casefold() for addr in addresses}):
            yield snapshot.get('pdf_sha256')
    # Moses Center can also issue estimates as attachments to a reviewed reply.
    drafts = Path(req.app.state.data_dir) / 'pds_business_mail'
    for path in drafts.glob('*/*.json'):
        draft = json.loads(path.read_text())
        if (draft.get('status') == 'submitted' and draft.get('provider_id') and draft.get('case_id')
                and draft.get('estimate_file') == filename
                and recipient in {addr.casefold() for addr in draft['to']}):
            yield from (part.get('sha256') for part in draft['attachments'] if part['filename'] == filename)


def match(req, row):
    number, approved = reference(row['subject'], row['body'])
    if not approved:
        raise HTTPException(409, 'Review the customer’s wording before recording an approval.')
    sender = parseaddr(row['sender'])[1].casefold()
    docs = req.app.state.documents_store
    filename = number + '.pdf'
    doc = docs.get_document(filename)
    if not doc or doc.get('type') != 'estimate' or doc.get('platform', 'pds') != 'pds':
        raise HTTPException(409, 'Review the estimate number against a saved PDS estimate.')
    path = docs.dir / filename
    if not path.is_file():
        raise HTTPException(409, 'The estimate PDF is unavailable.')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if set(issued_versions(req, filename, sender)) != {digest}:
        raise HTTPException(409, 'Verify the original recipient and estimate revision. The reply could not be matched to one issued version.')
    return doc, digest


def approved_scope(doc):
    text = str(doc.get('work') or '').strip()
    # Keep opening labels and qualifications in the proposal. Strip the standard PDS footer.
    text = re.sub(r'(?im)^[ \t]*Please allow 1[-–]3 weeks for material delivery and scheduling\.?[ \t]*$', '', text).strip()
    text = re.sub(r'(?im)^\s*\*+EXCLUDES: HIDDEN CONDITIONS OR SPECIAL SCHEDULING ARRANGEMENTS\*+\s*$', '', text).strip()
    text = re.sub(r'(?i)^Proposal Includes\s*[-–:]\s*(?:Proposed work\s*\n+)?', '', text).strip()
    return text


def work(req, doc, actor, apply=False, description=None, billing_po='', new_job_email=''):
    store = req.app.state.calendar_store
    number = doc['number']
    with file_transaction(store.path):
        jobs = store.list_jobs()
        if doc.get('job_id'):
            matches = [j for j in jobs if j['id'] == doc['job_id']]
        elif doc.get('job_number'):
            matches = [j for j in jobs if j.get('job_number') == doc['job_number']]
        else:
            matches = [j for j in jobs if number in (j.get('estimate_number'), j.get('sent_quote_number'))]
        if len(matches) > 1 or (not matches and (doc.get('job_id') or doc.get('job_number'))):
            raise HTTPException(409, 'Review the existing job link before approving this estimate.')
        job = next(iter(matches), {})
        if job and ((job.get('platform') or 'pds') != 'pds'
                    or str(job.get('customer', '')).strip().casefold() != str(doc['customer']).strip().casefold()
                    or str(job.get('source', '')).startswith('LEGACY')
                    or job.get('status') in ('Cancelled', 'Canceled', 'Invoiced', 'Done', 'Complete')):
            raise HTTPException(409, 'Review the customer and current job status in the job ticket.')
        if job.get('estimate_number') not in (None, '', number) and job.get('sent_quote_number') != number:
            raise HTTPException(409, 'This job references a different estimate. Review it on the ticket.')

        recorded_po = job.get('po_number') or doc.get('po_number') or ''
        if billing_po and any(str(value).strip().casefold()!=billing_po.casefold() for value in
                              (job.get('po_number'),doc.get('po_number')) if value):
            raise HTTPException(409,'The requested billing PO differs from the saved PO. Review the job and estimate before recording approval.')
        queue = job.get('status') in ('Quote Sent', 'Sales Lead', 'New', 'To Be Quoted', 'Quote')
        replaces_scope = not job or queue or not (job.get('description') or job.get('job_notes'))
        scope = approved_scope(doc) if replaces_scope else (job.get('description') or job.get('job_notes') or '')
        if not apply:
            action = 'Record approval on existing job'
            if not job:
                action = 'Create in Open Work'
            elif queue:
                action = 'Move to Open Work'
            return dict(job_id=job.get('id', ''), job_number=job.get('job_number', ''),
                        status=job.get('status', ''), updated_at=job.get('updated_at', ''), action=action,
                        description=scope, edit_description=replaces_scope, billing_po=billing_po or recorded_po)
        if replaces_scope:
            scope = (description if description is not None else scope).strip()
            if not scope:
                raise HTTPException(422, 'Enter the approved work from the estimate before creating or updating the job.')
        if not job:
            job = store.create_job(dict(
                kind='dispatch', status='Dispatch', pds_register=True, customer=doc['customer'],
                customer_id=doc.get('customer_id', ''), address=doc.get('service_address') or doc.get('address', ''),
                description=scope, job_notes=scope, estimate_number=number,
                po_number=billing_po or recorded_po, email=new_job_email,
                created_by=actor['id'], created_by_name=actor.get('name', ''),
            ), intake_id='approved-estimate-' + number, intake_digest=number)
        office = {'last_modified_by': actor['id'], 'last_modified_by_name': actor.get('name', '')}
        changes = dict(approved=True, approved_at=job.get('approved_at') or datetime.now(timezone.utc).isoformat(), **office)
        if billing_po and not job.get('po_number'):
            changes['po_number'] = billing_po
        if replaces_scope:
            changes['description'] = scope
            if not job.get('description') or not job.get('job_notes') or job['job_notes'].strip() == job['description'].strip():
                changes['job_notes'] = scope
        if queue:
            if job.get('kind') == 'sales_lead':
                changes.update(kind='dispatch', _pds_update=True)
            changes['status'] = 'Dispatch'
        result = store.update_job(job['id'], changes)
        if queue and not open_work_bucket(result):
            result = store.move_to_open_work(result['id'], result.get('date', ''), result['status'], result['updated_at'], office)
        return result
