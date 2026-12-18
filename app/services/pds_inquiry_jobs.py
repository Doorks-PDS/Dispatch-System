"""Find candidate PDS tickets for an inquiry without changing either record."""
from collections import Counter
from hashlib import sha256
import json
import re
from email.utils import parseaddr
from datetime import date, datetime
from zoneinfo import ZoneInfo
from app.services.pds_visit_slot import scheduled_visits


def norm(value):
    return ' '.join(str(value or '').casefold().split())


def eligible(job):
    return (isinstance(job,dict) and (job.get('platform') or 'pds')=='pds' and job.get('id') and job.get('job_number') and
            not any(job.get(k) for k in ('deleted_at','archived_at','deleted','archived')) and
            norm(job.get('status')) not in {'archived','deleted','trash'})


def unique_jobs(calendar):
    jobs=[j for j in calendar.list_jobs() if eligible(j)]
    ids=Counter(j['id'] for j in jobs)
    return [j for j in jobs if ids[j['id']]==1]


def next_visit(job,today):
    try:
        return min((date.fromisoformat(v['date']).isoformat() for v in scheduled_visits([job],calendar_only=True)
                    if (v.get('date') or '')>=today and not v.get('assignment_tentative') and
                    (v.get('visit_id')!='primary' or norm(v.get('status')) in {'scheduled','in progress'}
                     or v.get('published_visit_time') or v.get('published_stop_order'))),default='')
    except (TypeError,KeyError,ValueError,AttributeError):
        # Incomplete legacy crew or date fields must never become a promised visit.
        return ''


def ticket_details(job, today=None):
    """The same office-only preview for inquiry matching and manual ticket search."""
    today=today or datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat()
    item={k:job.get(k) or '' for k in ('id','job_number','customer','address','status','estimate_number',
                                        'sent_quote_number','po_number','invoice_number','created_at')}
    item['kind']='sales_lead' if norm(job.get('kind') or job.get('status')) in {'sales_lead','sales lead'} else 'dispatch'
    item['contact']=job.get('site_contact_name') or job.get('contact') or ''
    # Older dispatch and sales-lead forms used job_notes for the requested work.
    scope=str(job.get('description') or '').strip() or str(job.get('job_notes') or '')
    scope=' '.join(scope.split())
    item['description']=scope[:219].rstrip()+'…' if len(scope)>220 else scope
    item['scheduled_date']=next_visit(job,today)
    # A case can be unchanged while somebody edits the ticket in another window.
    version=[item,job.get('updated_at'),job.get('customer_id'),scope]
    item['stamp']=sha256(json.dumps(version,sort_keys=True,default=str).encode()).hexdigest()
    return item


def current_choice(choices, ident, stamp):
    hits=[item for item in choices if item['id']==ident]
    return len(hits)==1 and (stamp is None or hits[0]['stamp']==stamp)


def matches(request, row):
    calendar = getattr(request.app.state, 'calendar_store', None)
    if not calendar:
        return []
    jobs = unique_jobs(calendar)
    reference = norm(row.get('job_reference'))
    numbers = set(re.findall(r'\b(?:re|js)\d{4,}\b', norm(row.get('subject'))))
    if re.fullmatch(r'(?:re|js)\d{4,}',reference):
        numbers.add(reference)
    documents = getattr(request.app.state, 'documents_store', None)
    matched_docs = [doc for doc in documents.list_documents() if (doc.get('platform') or 'pds') == 'pds'
                    and doc.get('type') in ('invoice','estimate') and norm(doc.get('number')) in numbers] if documents and numbers else []
    email = norm(parseaddr(row.get('contact') or row.get('original_sender') or row.get('sender') or '')[1])
    crm=getattr(request.app.state,'crm_store',None)
    customer_ids={c['customer_id'] for c in crm.list_contacts() if email and norm(c.get('email'))==email and c.get('customer_id')} if crm and email else set()
    if (link:=row.get('directory_links',{}).get('customer_id')):
        customer_ids.add(link)
    from app.services.pds_center_intake import number_key
    callback=number_key(row.get('phone')) if row.get('channel')=='Phone' else ''
    company=norm(row.get('customer'))
    company_words=set(re.findall(r'[a-z0-9]+',company))-{'llc','inc','the','company','hotel','resort','properties','management','and','group'}
    terms=set(re.findall(r'[a-z]{4,}',norm(row.get('subject'))+' '+norm(row.get('scope'))))-set(
        'door doors work completed complete been were have they with would their that this about checking confirmed different thread thank please thanks team looking repair repairs status schedule scheduled recently update wanted know could from regards visit service upgrades need priority replace'.split())
    today=datetime.now(ZoneInfo('America/Los_Angeles')).date().isoformat()
    address=norm(row.get('address'))
    street_prefix=re.compile(re.escape(address)+r'(?:,|\s)') if re.fullmatch(r'\d+\s+[\w .-]{4,90}',address) else None
    # Building numbers are often the whole address in facilities email subjects.
    subject_site = re.match(r"^(?:(?:re|fw|fwd):\s*)*(\d{2,6})\s*[-–—,: ]+\s*(?=\d+(?:st|nd|rd|th)\b|(?:patio|lobby|entrance|suite|floor|building|door)\b)", norm(row.get("subject")))
    address_site = re.match(r"^(\d+)\b", address)
    site_number = (subject_site or address_site)
    external=norm(row.get('work_order_reference'))
    work_reference=re.compile(r'\b(?:work order|WO)\s*(?:number|no\.?|#|:)?\s*'+re.escape(external)+r'(?![\w-])',re.I) if external and len(external)>=4 else None
    scored = []
    for job in jobs:
        score = 0
        overlap=[]
        if row.get('job_id') == job['id']:
            score, reason = 6, 'Linked ticket'
        elif reference and reference == norm(job['job_number']):
            score, reason = 5, 'Job number'
        elif numbers.intersection(norm(job.get(k)) for k in ('estimate_number','sent_quote_number','invoice_number')) or any(
                d.get('job_id') == job['id'] or not d.get('job_id') and d.get('job_number') == job['job_number'] for d in matched_docs):
            score, reason = 4, 'Document number'
        elif work_reference and (external in {norm(job.get('work_order_reference')),norm(job.get('work_order_number'))} or
                work_reference.search(' '.join(str(job.get(field) or '') for field in ('description','job_notes','office_notes')))):
            score, reason = 3.5, 'Customer work order'
        elif site_number and not re.match(re.escape(site_number[1]) + r"\b", norm(job.get("address"))):
            continue
        elif row.get('po_number') and norm(row['po_number']) == norm(job.get('po_number')):
            score, reason = 3, 'Purchase order'
        elif address and (address==norm(job.get('address')) or
                street_prefix and street_prefix.match(norm(job.get('address')))):
            score, reason = 2, 'Jobsite address'
        else:
            same_email=email and email in (norm(job.get('site_contact_email')),norm(job.get('email')))
            same_customer=job.get('customer_id') in customer_ids or bool(company_words and company_words.issubset(re.findall(r'[a-z0-9]+',norm(job.get('customer')))))
            same_phone=bool(callback and callback in (number_key(job.get('phone')),number_key(job.get('site_contact_phone'))))
            if same_email or same_phone or same_customer:
                context=set(re.findall(r'[a-z]{4,}',norm(job.get('description'))+' '+norm(job.get('job_notes'))))
                overlap=sorted((terms-company_words)&context)
                score,reason=(1.5 if overlap else 1),('Contact email' if same_email else 'Callback number' if same_phone else 'Customer record')
                if overlap:reason+=' and scope ('+', '.join(overlap[:3])+')'
        if score:
            item=ticket_details(job,today)
            item['specific_match']=score>1
            item['reference_match']=score>=3
            item['completed_reference']=score>=3 and norm(job.get('status')) in {'complete','completed','done','invoiced','to be invoiced'}
            item['reason']=reason
            scored.append((score,len(overlap),str(job.get('updated_at') or item['created_at']),item))
    scored.sort(key=lambda entry:entry[:3],reverse=True)
    return [item for score,_,_,item in scored[:5] if score==scored[0][0]]


def reply(request,row):
    """Include ticket facts only for a reviewed choice or a specific unambiguous match."""
    if row.get('kind')=='Question' and not row.get('reply_job_id'):
        return None
    jobs=matches(request,row)
    chosen=next((j for j in jobs if j['id']==row.get('reply_job_id')),None)
    if not chosen and row.get('reply_job_id') is None and len(jobs)==1 and jobs[0]['specific_match']:
        chosen=jobs[0]
    if not chosen:
        return "Thanks for checking in. I’ll confirm where things stand with dispatch and get back to you."
    status=norm(chosen['status'])
    if status in {'complete','completed','done','invoiced','to be invoiced'}:
        return "Thanks for checking in. Our ticket shows the work is complete. Let me know if there’s anything else you’d like us to check."
    if chosen['scheduled_date']:
        day=date.fromisoformat(chosen['scheduled_date'])
        return "Thanks for checking in. We have a visit on the schedule for "+day.strftime('%A, %B ')+str(day.day)+". We’ll let you know if the schedule changes."
    if status in {'parts on order','waiting for parts'}:
        return "Thanks for checking in. We’re waiting on parts for this job. I’ll check on their arrival and get back to you about the return visit."
    return "Thanks for checking in. The ticket is still open. I’ll check with dispatch on the next visit and get back to you."
