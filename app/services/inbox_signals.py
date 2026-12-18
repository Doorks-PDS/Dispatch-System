"""Separate informational mail from work and paid documents before routing."""
import re


def signal(subject, body, attachment=''):
    title=re.sub(r'^(?:(?:re|fw|fwd)\s*:\s*)+', '', subject or '', flags=re.I)
    body=re.sub(r'[\u200b-\u200f\ufeff\u00ad]', '', body or '')
    body=re.sub(r'[ \t\xa0]+',' ',body)
    lead=re.split(r'(?im)^\s*(?:on .{2,220} wrote:|from:|>+|--+original message)',body or '',1)[0][:1800]
    if re.search(r'\b(?:need|missing|require|please (?:send|provide|upload))\b.{0,42}\binvoice\b.{0,48}\b(?:signature|sign.off|signed|paperwork)\b',title+' '+lead,re.I):
        return 'paperwork'
    if re.search(r'\b(?:tracking|shipped|invoice|receipt(?! management\b)|payment|order|quote|estimate|service request|statement|schedule|purchase|repair|delivery|renewal|approval|work order|remittance)\b', title,re.I):
        return ''
    if re.search(r'\b(?:tracking|invoice|receipt|PO)\s*#\s*[\w-]*\d|\b(?:could|can|would) you (?:please )?(?:quote|repair|service|schedule|send|confirm)\b',lead,re.I):
        return ''
    if re.search(r'\b(?:amount paid|transaction ID|charged today|balance due|invoice number|tracking number|amount due|total paid|paid in full|work order|dispatch|please (?:send|confirm|schedule|quote)|need service|job site|service request)\b|\btotal\s*[:$]',lead+' '+attachment,re.I):
        return ''
    if attachment.strip():
        return ''
    marketing=re.search(r"\b(?:newsletter|holiday (?:message|greetings)|season.s greetings|limited.time offer|flash sale|shop now|black friday|cyber monday|special offer|\d+ days of christmas)\b|\bsave (?:up to )?\d+%(?!\w)",title,re.I)
    footer=re.search(r'\b(?:unsubscribe|email preferences|opt out|manage subscriptions|view (?:this )?(?:email )?in (?:a |your )?browser)\b',body or '',re.I)
    pitch=re.search(r"\b(?:introducing|meet your|discover|what.s new|try (?:it|now|for free)|watch now|stream now|start your trial|learn more|explore|new feature|sign up|shop now)\b",title+' '+lead,re.I)
    if marketing or (footer and pitch) or (pitch and re.search(r'what.s .{1,48}anyway\?',title,re.I)):
        return 'promotion'
    return ''


def revisit(db):
    import json
    if db.execute("SELECT 1 FROM intake_updates WHERE name='mail-signals-804b'").fetchone():
        return
    for ident, raw in db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.state')='Review'
            AND json_extract(data,'$.kind') IN ('Question','Expense receipt','Supplier bill')""").fetchall():
        row=json.loads(raw)
        if row.get('channel','Email')!='Email' or any(row.get(k) for k in (
                'reply_id','reply_example','job_id','owner','history','inbox_folder','bill_id','expense_id',
                'statement_id','auto_filing','intake_reviewed','order_id','tracking','office_accepted_at')):
            continue
        from app.services import pds_inquiry_reading as reading
        subject,body=row.get('subject',''),row.get('body','')
        _,original,cover=reading.forward(subject,body,row.get('sender',''))
        cover_note=re.sub(r'(?im)^[\s_>\-–—]*$|^begin forwarded message:\s*$','',cover)
        if original and reading.email_request_text(cover_note):
            continue
        reason=signal(subject,reading.email_request_text(original or body),' '.join(f.get('excerpt','') for f in row.get('files',[])))
        if not reason or row.get('auto_intake') in ('waiting','pending'):
            continue
        row.update(kind='Spam' if reason=='promotion' else 'Invoice correspondence',expense_review={},
                   suggested_work='',lane='Reception' if reason=='promotion' else 'Invoices',routing_pending=True,
                   acceptance=False,version=row.get('version',1)+1,mail_signal=reason)
        row.pop('auto_reason',None)
        db.execute('UPDATE cases SET data=? WHERE id=? AND data=?',(json.dumps(row),ident,raw))
    db.execute("INSERT OR IGNORE INTO intake_updates VALUES('mail-signals-804b')")
