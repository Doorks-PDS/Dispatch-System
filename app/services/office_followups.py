"""Account-scoped, read-only inbox triage and proposed crew plans."""
from datetime import date
import re

from app.services import pds_inquiry_jobs, reply_windows

INTRO = r"(?:(?:hey|hi|moses|atlas|please|could you|can you|would you|go ahead and)[ ,]+)*"
WAITING = re.compile(INTRO + r"(?:(?:which|what|any|what about|show(?: me)?|list|check|pull up|give me|do (?:i|we) have)(?: any| the| our| my| new| customer| unanswered| open| pending| incoming| recent)* "
                     r"(?:e-?mails?|messages?|inquiries|requests?)(?: (?:that )?(?:are |still )*(?:(?:need|needs|waiting (?:on|for)|awaiting) (?:our |my |a |an )?(?:repl(?:y|ies)|answers?|responses?|follow[- ]?up)|(?:do )?(?:we|i) (?:still )?need to (?:answer|respond to|reply to)|(?:we|i) haven['’]?t (?:answered|responded to|replied to)(?: yet)?|unanswered|came in))?"
                     r"|(?:who|what) (?:is |are |['’]s )?(?:still )?(?:waiting (?:on|for) (?:us|me|a reply|a response)|needs? (?:a |an )?(?:reply|response|answer))"
                     r"|who (?:do (?:we|i) (?:still )?need to|should (?:we|i)) (?:get back|respond|reply) to)"
                     r"(?: (?:in|from) (?:the )?(?:inbox|moses center|atlas center))?", re.I)
PAGE = re.compile(INTRO + r"(?:show(?: me)? |let['’]?s see )?(?:the )?(next|previous|more) (?:five |5 )?(?:unanswered |pending )?(?:emails|inquiries|messages|requests|replies)", re.I)
SUGGEST = re.compile(INTRO + r"(?:(?:how|what) (?:would|should|can) (?:you|we|i) (?:answer|reply|respond|say|write back)(?: (?:back|here|to (?:this|that|it)(?: one| email| inquiry| customer)?))?|"
                      r"(?:write|suggest|draft|preview|prepare|show me|help me (?:write|draft)) (?:me )?(?:a |an |the )?(?:quick |short |brief |suggested |possible |email )*(?:response|answer|reply)(?: (?:to|for) (?:that|this|it)(?: email| inquiry| customer| message| one)?)?)", re.I)
PLAN = re.compile(INTRO + r"(?:check (?:the )?(?:schedule|crew availability|weekly plan)|where (?:would|can|could|does) (?:we fit (?:it|this|them|that)(?: in)?|(?:this|that|it)(?: job)? fit)|can we fit (?:it|this|them|that)(?: in)?|who could take (?:that|this)(?: job)?)"
                  r"(?: (?:for )?(this|next) week)?(?: (?:on|for) (?:this|that) (?:inquiry|request|email))?", re.I)


def waiting(text, platform):
    if re.search(r'\b(?:atlas|sdc)\b' if platform=='pds' else r'\b(?:moses|pds)\b',text,re.I):
        return False
    return bool(WAITING.fullmatch(text.strip(" .?!")))


def eligible(row, platform):
    if row['state']!='Review' or row.get('inbox_folder') not in ('','Inbox',None,'Inquiries'):
        return False
    if platform=='sdc':
        return (row['kind']=='Inquiry' and not row.get('reply_status') and not row.get('mail_signal')
                and not row.get('purchase_notice') and not row.get('filed_in'))
    return (not row.get('reply_id') and row.get('channel') != 'Phone' and not row.get('moses_cc')
            and (row.get('suggested_kind') or row['kind']) in {
                'Question','Service request','Service concern','Estimate request','Estimate correspondence',
                'Payment inquiry','Job status inquiry','Schedule inquiry','Document request',
                'Invoice correspondence','Work order correspondence','Customer purchase order','Large-scale bid'})


def review_queue(rows, platform, previous, page):
    """Page by immutable ticket ID. New arrivals never displace a previously shown choice."""
    candidates = {row['id']:row for row in rows if eligible(row,platform)}
    if page:
        ids = previous.get('pending_ids',[])
        offset = max(0, previous.get('pending_offset',0) + (-5 if page[1].lower()=='previous' else 5))
    else:
        def rank(ident):
            triage = candidates[ident].get('triage') or {}
            return 0 if triage.get('level') in ('Immediate review','Priority callback') else 1
        ids = sorted(candidates, key=rank)
        offset = 0
    if offset >= len(ids):
        offset = max(0, (len(ids)-1)//5*5)
    visible = [candidates[k] for k in ids[offset:offset+5] if k in candidates]
    count = sum(k in candidates for k in ids)
    title = f"{count} open customer {'message' if count==1 else 'messages'} with no reply saved in this center."
    if len(ids)>5:
        title += f" Page {offset//5+1} of {(len(ids)+4)//5}."
        if offset+5<len(ids):
            title += ' Say “next emails” for more.'
    return title,visible,dict(pending_ids=ids,pending_offset=offset)


def proposed_visit(req, row, result, week):
    """Compare a single verified existing job to the normal office plan without saving it."""
    from app.routers.pds_scheduling import week_proposal
    matches=pds_inquiry_jobs.matches(req,row)
    lines=[reply_windows.summarize(row,'pds')]
    if len(matches)!=1:
        lines.append('Choose the correct PDS ticket before planning a visit.' if matches else
                     'I couldn’t verify a job. Link the inquiry to a ticket or review a new dispatch first.')
        for job in matches:
            result['navigation'].append(dict(target='job',job_id=job['id'],label=job['job_number']+' · '+job['address']))
    else:
        job=matches[0]
        lines.append(' · '.join(filter(None,[job['job_number'],job['customer'],job['address']])))
        if not any(n.get('job_id')==job['id'] for n in result['navigation']):
            result['navigation'].append(dict(target='job',job_id=job['id'],label='Review job '+job['job_number']))
        if job.get('scheduled_date'):
            lines.append('Already on the calendar · '+job['scheduled_date']+'. Verify any change on the ticket.')
        elif job.get('completed_reference') or job.get('status') in ('Complete','Cancelled','Invoiced'):
            lines.append('Check the prior visit and confirm whether this is new work.')
        else:
            next_week = (week or 'next').lower() == 'next'
            plan=week_proposal(req,next_week)
            pick=next((r for r in plan['rows'] if r['job']==job['id']),None)
            if pick:
                names={p['id']:p['name'] for p in plan['staff']}
                day=date.fromisoformat(pick['day'])
                staff=', '.join(names[ident] for ident in pick['staff'])
                lines.append(f"Proposed {day:%A, %b %d} · stop {pick['stop']} · {staff} · {pick['hours']:g} h")
                lines.append("Compare the proposed stop with the customer’s timing before offering it.")
            else:
                reason=next((r['reason'] for r in plan['unplaced'] if r['job']==job['id']), '')
                if any(r['job']==job['id'] for r in plan['held']):
                    reason="Held for a flexible stop"
                lines.append(reason or "This job isn’t in the unscheduled planning queue.")
            result['navigation'].append(dict(target='crew_proposal',label='Review weekly schedule',next_week=next_week))
    result['answer']='\n'.join(lines+['No changes made to the calendar.'])
