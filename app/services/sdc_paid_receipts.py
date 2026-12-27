"""Recognize payment evidence, reconcile companion PDFs, and compare saved SDC expenses."""
from datetime import datetime
from email.utils import parseaddr
from pathlib import Path
import json
import re

from app.services import pds_inquiry_reading, sdc_spending

PRICE = r'\$\s*([\d,]+(?:\.\d{2})?)(?![\d.])'
STAMP = r'(?:[A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Za-z]+\s+\d{4}|\d{4}-\d\d-\d\d|\d{1,2}/\d{1,2}/\d{4})'
REF = r'([A-Za-z\d]+(?:[-./][A-Za-z\d]+)*)'


def iso_date(value):
    for fmt in ('%B %d %Y','%b %d %Y','%d %B %Y','%d %b %Y','%Y-%m-%d','%m/%d/%Y'):
        try:
            return datetime.strptime(value.replace(',',''),fmt).date().isoformat()
        except ValueError:
            continue
    return ''


def card_payment_notice(subject, body, sender):
    """A card issuer acknowledging a balance payment is not a new purchase."""
    forwarded, original, _ = pds_inquiry_reading.forward(subject, body, sender)
    issuer = forwarded.get('original_sender') or ('' if forwarded else sender)
    if forwarded and not issuer and (header := pds_inquiry_reading.FROM.search(body)):
        issuer = header[1]
    clean = pds_inquiry_reading.email_request_text(original or body)
    # A merchant saying "Paid with American Express" does not identify the issuer.
    if not (re.search(r'\b(?:american\s*express|amex)\b', issuer, re.I)
            or re.search(r'(?im)^\s*\[?(?:american express|amex)®?\]?\s*$', clean[:500])):
        return {}
    message = subject + '\n' + clean
    if not re.search(r'\b(?:we (?:have )?(?:processed|received) your (?:card )?payment|'
                     r'(?:thanks|thank you) for your (?:card )?payment processed on|'
                     r'your (?:card )?payment (?:was|has been) (?:processed|received))\b', message, re.I):
        return {}
    if re.search(r'\b(?:failed|unsuccessful|reversed|returned payment|payment declined)\b', message, re.I):
        return {}
    stamp = re.search(r'\b(?:processed (?:on )?|payment date\s*:?\s*)(' + STAMP + r')\b', clean, re.I)
    amounts = {sdc_spending.money(value.replace(',', '')) for value in re.findall(
        r'\b(?:payment amount|amount paid|payment of)\s*[:|]?\s*' + PRICE, clean, re.I)}
    amount = next(iter(amounts)) if len(amounts) == 1 else None
    return dict(vendor='American Express', date=iso_date(stamp[1]) if stamp else '',
                amount=str(amount) if amount and amount > 0 else '')


def refresh_payment_notices(db):
    """Recheck untouched, open mail once. Keep every original, folder and saved reply."""
    db.execute('CREATE TABLE IF NOT EXISTS atlas_intake_updates (name TEXT PRIMARY KEY)')
    name = 'card-payment-notices-796'
    if db.execute('SELECT 1 FROM atlas_intake_updates WHERE name=?', (name,)).fetchone():
        return
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    if not db.execute('INSERT OR IGNORE INTO atlas_intake_updates VALUES (?)', (name,)).rowcount:
        return
    rows = db.execute("""SELECT id, subject, body, sender, fields FROM tickets t
        WHERE state='Review' AND reviewed_by='' AND record_id='' AND kind IN ('Inquiry','Supplier bill','Expense receipt')
          AND json_extract(fields, '$.auto_filing') IS NULL
          AND NOT EXISTS (SELECT 1 FROM inbox_folders f WHERE f.ticket=t.id)
          AND NOT EXISTS (SELECT 1 FROM replies r WHERE r.ticket=t.id)
          AND (subject LIKE '%payment%' OR body LIKE '%payment%')""").fetchall()
    for row in rows:
        notice = card_payment_notice(row['subject'] or '', row['body'] or '', row['sender'] or '')
        if not notice:
            continue
        fields = json.loads(row['fields'])
        fields.update(notice, reference='', due_date='', po_number='', category='', payment_method='')
        fields.pop('auto_reason', None)
        if fields.get('auto_intake'):
            fields['auto_intake'] = 'checked'
        db.execute("UPDATE tickets SET kind='Payment notice', fields=?, version=version+1 WHERE id=?",
                   (json.dumps(fields), row['id']))


def payment(subject, body, sender):
    forwarded, original, _ = pds_inquiry_reading.forward(subject,body,sender)
    clean = pds_inquiry_reading.email_request_text(original if forwarded else body)
    if re.search(r'\b(?:payment failed|charge declined|refund issued|payment reversed|payment (?:was |is )?unsuccessful)\b',clean,re.I):
        return {}
    if re.search(r'\b(?:CAD|AUD|NZD|HKD|MXN|SGD)\s*\$|\$[\d,. ]+\s*(?:CAD|AUD|NZD|HKD|MXN|SGD)\b',clean,re.I):
        return {}
    remaining = re.findall(r'\b(?:balance (?:remaining|due)|remaining balance|amount (?:still )?due)\s*[:|]?\s*'+PRICE,clean,re.I)
    if any((sdc_spending.money(n.replace(',','')) or 0)>0 for n in remaining):
        return {}
    charges = re.findall(r'\b(?:amount paid|charged today|total paid)\s*[:|]?\s*'+PRICE,clean,re.I)
    topup = re.search(r'\bwe charged\b[^$\n]{0,180}'+PRICE+r'\s+to bring the balance to',clean,re.I)
    if not charges and re.search(r'\breceipt from\b',subject,re.I):
        charges.extend(re.findall(PRICE+r'(?:\s+USD)?\s+paid (?:on )?'+STAMP,clean,re.I))
    if topup:
        charges.append(topup[1])
    amounts = {sdc_spending.money(x.replace(',','')) for x in charges}
    if len(amounts)!=1 or None in amounts or next(iter(amounts))<=0:
        return {}
    paid = re.search(r'\bpaid\s+(?:on\s+)?('+STAMP+r')',clean,re.I)
    date = iso_date(paid[1]) if paid else ''
    if not date and forwarded and (topup or re.search(r'\bcharged today\b',clean,re.I)):
        sent = re.search(r'(?im)^\s*(?:sent|date):\s*(?:[A-Za-z]+,\s*)?('+STAMP+r')',re.split(r'(?im)^\s*subject:',original[:1600],maxsplit=1)[0])
        date = iso_date(sent[1]) if sent else ''
    reference = re.search(r'\breceipt\s*(?:number|no\.?|#)\s*[:#]?\s*'+REF,clean,re.I)
    if not reference:
        reference = re.search(r'\breceipt from [^\n#]+#\s*'+REF,subject,re.I)
    merchant = re.search(r'(?im)^\s*(?:your )?receipt from\s+([^\n<#]{2,120})',clean)
    if not merchant:
        merchant=re.search(r'(?im)^\s*(?:merchant|vendor|sold by)\s*:\s*([^\n|<]{2,120})',clean)
    vendor = merchant[1].strip() if merchant else parseaddr(forwarded.get('original_sender') or sender)[0]
    # A branded heading can identify the merchant behind a personal sender name.
    logos = re.findall(r'(?m)^\s*\[([\w &.-]{2,45})\]\s*$',clean)
    domain = parseaddr(forwarded.get('original_sender') or sender)[1].lower().split('@')[-1].split('.')
    if not merchant:
        vendor = next((logo for logo in logos if logo.lower().replace(' ','') in domain),vendor)
    category = ''
    if re.search(r'\b(?:subscription|software|hosting|compute|bandwidth|instance hours|pro plan|credits/month|cloud service|api credits|monthly plan|workspace plan|build pipeline)\b',subject+' '+clean,re.I):
        category = 'Software / Subscriptions'
    if topup:
        category='Prepaid services'
    return dict(vendor=vendor,date=date,amount=str(next(iter(amounts))),reference=reference[1] if reference else '',
                category=category,notes='Prepaid service credit. Check the funding charge against usage before filing.' if topup else '')


def companion(req, db, rows, facts):
    """Treat two originals as one only with evidence they describe the same payment."""
    if len(rows)!=2 or not facts.get('reference'):
        return
    originals=[]
    for row in rows:
        files = db.execute('SELECT idx,name,content FROM originals WHERE ticket=?',(row['id'],)).fetchall()
        originals.append(files)
    receipt_ref = facts['reference'].casefold()
    receipt = [i for i,files in enumerate(originals) if any(Path(f['name']).stem.casefold()=='receipt-'+receipt_ref for f in files)]
    if len(receipt)!=1:
        return
    i=receipt[0]
    other=1-i
    invoice=[f for f in originals[other] if re.fullmatch(r'invoice-([a-z\d]+(?:[-.][a-z\d]+)*)\.pdf',f['name'],re.I)]
    if len(invoice)!=1:
        return
    ref=Path(invoice[0]['name']).stem[8:]
    from app.routers.pds_moses_center import read_attachment
    receipt_text='\n'.join(read_attachment(f['name'],f['content'],[])[0] for f in originals[i] if Path(f['name']).stem.casefold()=='receipt-'+receipt_ref)
    proof=rows[i]['body']+'\n'+receipt_text
    # Some PDF fonts map a printed dash to a null byte or a nonbreaking hyphen.
    # Normalize only separators flanked by identifier characters for this comparison.
    proof=re.sub(r'(?<=[A-Za-z0-9])[\x00\u2010-\u2014\u2212](?=[A-Za-z0-9])','-',proof)
    if not re.search(r'(?<![\w-])'+re.escape(ref)+r'(?![\w-])',proof,re.I):
        return
    amounts = [sdc_spending.money(json.loads(row['fields']).get('amount')) for row in rows]
    if amounts[i] is None:
        amounts[i]=sdc_spending.money(payment('',receipt_text,'').get('amount'))
    if any(a!=sdc_spending.money(facts['amount']) for a in amounts):
        return
    return rows[i],rows[other]


def reconcile_companion_files(req, db):
    """Recover separately routed PDFs, including receipts linked before this release."""
    db.execute('CREATE TABLE IF NOT EXISTS paired_pdf_review (ticket TEXT PRIMARY KEY)')
    pending=db.execute("""SELECT * FROM tickets t WHERE kind='Supplier bill' AND state='Review' AND reviewed_by=''
        AND NOT EXISTS (SELECT 1 FROM paired_pdf_review p WHERE p.ticket=t.id)
        AND subject LIKE '% · %.pdf'""").fetchall()
    if not pending:
        return
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    for candidate in pending:
        bill=db.execute("SELECT * FROM tickets WHERE id=? AND state='Review' AND reviewed_by=''",(candidate['id'],)).fetchone()
        if not bill:
            continue
        base,_,suffix=bill['source'].rpartition(':')
        if not suffix.isdigit() or not db.execute('SELECT 1 FROM tickets WHERE source=?',(base,)).fetchone():
            base=bill['source']
        # Mail intake assigns consecutive source suffixes per attachment packet.
        siblings=db.execute('SELECT * FROM tickets WHERE source=? OR substr(source,1,?)=?',(base,len(base)+1,base+':')).fetchall()
        if len(siblings)!=2:
            db.execute('INSERT OR IGNORE INTO paired_pdf_review VALUES (?)',(bill['id'],))
            continue
        receipt=next((r for r in siblings if r['id']!=bill['id'] and r['kind']=='Expense receipt'),None)
        if receipt:
            facts=payment(receipt['subject'],receipt['body'],receipt['sender'])
            data=json.loads(receipt['fields'])
            if not facts and receipt['state'] in ('Linked expense','Filed'):
                facts=dict(reference=data.get('reference',''),amount=data.get('amount',''))
            if facts and companion(req,db,[receipt,bill],facts):
                offset=db.execute('SELECT COALESCE(MAX(idx),-1)+1 FROM originals WHERE ticket=?',(receipt['id'],)).fetchone()[0]
                for i,part in enumerate(db.execute('SELECT name,content FROM originals WHERE ticket=? ORDER BY idx',(bill['id'],))):
                    db.execute('INSERT INTO originals VALUES (?,?,?,?)',(receipt['id'],offset+i,part['name'],part['content']))
                db.execute("UPDATE tickets SET state='Supporting copy',record_id=?,version=version+1 WHERE id=?",(receipt['id'],bill['id']))
                db.execute('UPDATE tickets SET version=version+1 WHERE id=?',(receipt['id'],))
            elif receipt['state']=='Review':
                continue
        db.execute('INSERT OR IGNORE INTO paired_pdf_review VALUES (?)',(bill['id'],))


def refresh_pending(req, db):
    refresh_payment_notices(db)
    db.execute('CREATE TABLE IF NOT EXISTS paid_source_review (source TEXT PRIMARY KEY)')
    query = """SELECT * FROM tickets t WHERE state='Review' AND version=1 AND kind!='Payment notice'
                     AND NOT EXISTS(SELECT 1 FROM paid_source_review p WHERE p.source=t.source) ORDER BY rowid"""
    if not db.execute(query).fetchone():
        return reconcile_companion_files(req,db)
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    new=db.execute(query).fetchall()
    if not new:
        return
    groups={}
    for row in new:
        base,_,suffix=row['source'].rpartition(':')
        parent=base if suffix.isdigit() and db.execute('SELECT 1 FROM tickets WHERE source=?',(base,)).fetchone() else row['source']
        groups.setdefault(parent,[]).append(row)
    for parent,rows in groups.items():
        first=rows[0]
        # The ad reader already compared paid totals, dates, references and holds.
        # A generic receipt-from label must not overwrite the transaction ID.
        facts={} if json.loads(first['fields']).get('meta_ad_receipt') else payment(first['subject'],first['body'],first['sender'])
        split_packet=' · ' in first['subject'] and any(db.execute('SELECT 1 FROM tickets WHERE source=?',(parent+':1',)))
        primary=first if len(rows)==1 and not split_packet else None
        if facts and len(rows)==2:
            pair=companion(req,db,rows,facts)
            if pair:
                primary,support=pair
                last=db.execute('SELECT COALESCE(MAX(idx),-1) FROM originals WHERE ticket=?',(primary['id'],)).fetchone()[0]
                for n,f in enumerate(db.execute('SELECT name,content FROM originals WHERE ticket=? ORDER BY idx',(support['id'],)),last+1):
                    db.execute('INSERT INTO originals VALUES (?,?,?,?)',(primary['id'],n,f['name'],f['content']))
                db.execute("UPDATE tickets SET state='Supporting copy',record_id=?,version=version+1 WHERE id=? AND version=1",(primary['id'],support['id']))
        if facts and split_packet and not primary:
            for row in rows:
                if row['kind']=='Supplier bill':
                    warnings=json.loads(row['warnings'])
                    warnings.append('The covering email shows a payment. Compare this invoice with the accompanying receipt before recording an unpaid bill.')
                    db.execute('UPDATE tickets SET warnings=?,version=version+1 WHERE id=? AND version=1',(json.dumps(warnings),row['id']))
        if primary and facts and primary['kind']!='Statement':
            fields=json.loads(primary['fields'])
            for key,value in facts.items():
                if value and (key!='vendor' or not fields.get('vendor') or primary['kind']=='Inquiry' or 'receipt from' in first['subject'].casefold()):
                    fields[key]=value
            fields['due_date']=''
            if fields.get('vendor'):fields['vendor']=re.sub(r'\s+#\S+$','',fields['vendor'])
            if not facts['reference'] and primary['kind']=='Inquiry':fields['reference']=''
            if fields!=json.loads(primary['fields']) or primary['kind']!='Expense receipt':
                db.execute("UPDATE tickets SET kind='Expense receipt',fields=?,version=version+1 WHERE id=? AND version=1",
                       (json.dumps(fields),primary['id']))
        db.executemany('INSERT OR IGNORE INTO paid_source_review VALUES (?)',[(row['source'],) for row in rows])
    reconcile_companion_files(req,db)


def merchant_key(name):
    value=re.split(r'\s+d\.?b\.?a\.?\s+|\s+#\d',str(name or ''),maxsplit=1,flags=re.I)[0]
    words=re.findall(r'[a-z0-9]+',value.casefold())
    while words and words[-1] in ('inc','llc','incorporated','corp','corporation','ltd','co'):
        words.pop()
    return ' '.join(words)


def matches(req, fields, entries=None):
    from app.services.meta_ad_receipts import expense_key
    value=sdc_spending.money(str(fields.get('amount','')).replace(',',''))
    vendor=expense_key(fields.get('vendor'))
    if not vendor or value is None:
        return []
    if entries is None:
        entries=sdc_spending.overview(req,period='all')['items']
    result=[]
    for r in entries:
        saved=expense_key(r.get('vendor'))
        if not saved or sdc_spending.money(r.get('amount'))!=value:
            continue
        ref=str(fields.get('reference') or '').strip().casefold()
        exact=bool(ref and ref==str(r.get('reference') or '').strip().casefold() and vendor==saved)
        date_match=bool(fields.get('date') and fields['date']==r['date'])
        similar=vendor==saved or min(len(vendor),len(saved))>=5 and (vendor.startswith(saved+' ') or saved.startswith(vendor+' '))
        if exact or similar and date_match:
            result.append(dict(id=r['id'],record_id=r['record_id'],vendor=r['vendor'],date=r['date'],reference=r['reference'],amount=r['amount'],
                               category=r['category'],exact=exact))
    return result
