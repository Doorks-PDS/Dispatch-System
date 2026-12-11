"""Find candidate PDS tickets for an inquiry without changing either record."""
import re
from email.utils import parseaddr


def norm(value):
    return ' '.join(str(value or '').casefold().split())


def matches(request, row):
    calendar = getattr(request.app.state, 'calendar_store', None)
    if not calendar:
        return []
    jobs = [j for j in calendar.list_jobs() if (j.get('platform') or 'pds') == 'pds' and j.get('id') and j.get('job_number')]
    reference = norm(row.get('job_reference'))
    numbers = set(re.findall(r'\b(?:re|js)\d{4,}\b', norm(row.get('subject'))))
    if re.fullmatch(r'(?:re|js)\d{4,}',reference):
        numbers.add(reference)
    documents = getattr(request.app.state, 'documents_store', None)
    matched_docs = [doc for doc in documents.list_documents() if (doc.get('platform') or 'pds') == 'pds'
                    and doc.get('type') in ('invoice','estimate') and norm(doc.get('number')) in numbers] if documents and numbers else []
    email = norm(parseaddr(row.get('contact') or row.get('original_sender') or row.get('sender') or '')[1])
    scored = []
    for job in jobs:
        score = 0
        if row.get('job_id') == job['id']:
            score, reason = 6, 'Linked ticket'
        elif reference and reference == norm(job['job_number']):
            score, reason = 5, 'Job number'
        elif numbers.intersection(norm(job.get(k)) for k in ('estimate_number','sent_quote_number','invoice_number')) or any(
                d.get('job_id') == job['id'] or not d.get('job_id') and d.get('job_number') == job['job_number'] for d in matched_docs):
            score, reason = 4, 'Document number'
        elif row.get('po_number') and norm(row['po_number']) == norm(job.get('po_number')):
            score, reason = 3, 'Purchase order'
        elif row.get('address') and norm(row['address']) == norm(job.get('address')):
            score, reason = 2, 'Jobsite address'
        elif email and email in (norm(job.get('site_contact_email')), norm(job.get('email'))):
            score, reason = 1, 'Contact email'
        if score:
            item = {k:job.get(k) or '' for k in ('id','job_number','customer','address','status','scheduled_date')}
            item['scheduled_date']=job.get('scheduled_date') or job.get('date') or ''
            item.update(contact=job.get('site_contact_name') or job.get('contact') or '',reason=reason)
            scored.append((score,item))
    best=max((score for score,_ in scored),default=0)
    return [item for score,item in scored if score==best][:5]
