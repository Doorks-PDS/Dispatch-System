"""Read statement transactions and compare office evidence without booking a charge."""
import csv
from collections import Counter, defaultdict
from datetime import date, datetime
import json
from decimal import Decimal, InvalidOperation
from email.utils import parseaddr
from io import BytesIO, StringIO
from pathlib import Path
import re

from app.services import sdc_paid_receipts

PORTALS = {
    'americanexpress.com': ('American Express','https://www.americanexpress.com/'),
    'chase.com': ('Chase','https://www.chase.com/'),
    'citi.com': ('Citi','https://www.citi.com/'),
    'bankofamerica.com': ('Bank of America','https://www.bankofamerica.com/'),
    'wellsfargo.com': ('Wells Fargo','https://www.wellsfargo.com/'),
    'capitalone.com': ('Capital One','https://www.capitalone.com/'),
    'usbank.com': ('U.S. Bank','https://www.usbank.com/'),
    'aexp.com': ('American Express','https://www.americanexpress.com/'),
}


def portal(sender, subject, body):
    subject=str(subject or '')
    body=str(body or '')
    phrase=r'\b(?:(?:monthly|bank|checking|account|card|billing|electronic) statements?|statements? (?:is |are |now )?(?:ready|available|enclosed|attached)|(?:download|view|access) your statement)\b'
    if not re.search(phrase,subject+' '+body[:1900],re.I):
        return {}
    domain=parseaddr(sender or '')[1].lower().partition('@')[2]
    for suffix,(name,url) in PORTALS.items():
        if domain==suffix or domain.endswith('.'+suffix):
            return dict(name=name,url=url)
    return {}


def cents(value):
    s=str(value if value is not None else '').strip().replace(',','').replace('$','')
    if s.startswith('(') and s.endswith(')'):s='-'+s[1:-1]
    try:
        n=Decimal(s)
        return int(n*100) if n.is_finite() and abs(n)<=100000000 and n==n.quantize(Decimal('.01')) else None
    except (InvalidOperation,ValueError):
        return None


def day(value):
    raw = str(value or '').strip()
    normalized = sdc_paid_receipts.iso_date(raw)
    if normalized:
        return normalized
    try:
        return datetime.strptime(raw, '%m/%d/%y').date().isoformat()
    except ValueError:
        return ''


def merchant(name):
    s=re.sub(r'^(?:SQ\s*\*|TST\s*\*|SP\s*\*|PAYPAL\s*\*)','',str(name or ''),flags=re.I)
    return sdc_paid_receipts.merchant_key(s)


def card(value):
    s=str(value or '').strip()
    if re.fullmatch(r'-?\d{4,5}',s):return s[-4:]
    hit=re.search(r'(?:ending(?: in)?|last four|last 4|[x*•]{2,}|\[(?:Visa|American Express|Mastercard)\]\s*-)\s*[:*x• -]*(\d{4,5})(?!\d)',s,re.I)
    return hit[1][-4:] if hit else ''


def transaction_keys(activity):
    """Only use a printed transaction ID with all three corroborating fields."""
    for tx in activity:
        ref = str(tx.get('transaction_ref') or '').strip()
        when, last, amount = day(tx.get('date')), card(tx.get('card_last4')), cents(tx.get('amount'))
        if ref and when and last and amount is not None:
            yield ref, when, amount, last


def unique_transactions(activity):
    from fastapi import HTTPException
    keys = list(transaction_keys(activity))
    unique = set(keys)
    if len(unique) != len(keys):
        raise HTTPException(409, 'A transaction appears twice in this statement. Check the original before filing.')
    return unique


def expense_receipt(row):
    """Carry the card brand and reference through both Atlas matching passes."""
    method = str(row.get('payment_method') or '')
    brand = re.search(r'\b(cash|visa|master ?card|discover|amex|american express)\b', method, re.I)
    return dict(row, card_last4=card(method), receipt_number=row.get('reference'),
                card_brand=brand[0].lower().replace(' ', '') if brand else '')


def excluded(tx):
    amount=cents(tx.get('amount'))
    if tx.get('currency') and str(tx['currency']).upper() != 'USD':
        return 'Review currency'
    if tx.get('direction_unknown'):
        return 'Review debit or credit'
    if tx.get('exclude_from_expenses') or re.search(r'\b(?:card payment|payment (?:thank you|received)|autopay payment|balance transfer|transfer between accounts)\b',
                                                     str(tx.get('vendor',''))+' '+str(tx.get('category','')),re.I):
        return 'Payment or transfer'
    if amount is not None and amount<0:return 'Credit or deposit'
    if tx.get('po_number'):return 'PO reference · review purchasing record'
    return ''


def csv_rows(text, convention=''):
    try:
        reader=csv.DictReader(StringIO(text.lstrip('\ufeff')))
        names={s.strip().casefold():s for s in reader.fieldnames or []}
        def col(*options):return next((names[k] for k in options if k in names),None)
        when=col('date','transaction date','posting date','posted date','trans date')
        vendor=col('vendor','merchant','description','payee','transaction description')
        amount=col('amount','transaction amount');debit=col('debit','debits','withdrawal','charge','charges')
        credit=col('credit','credits','deposit','deposits')
        if not when or not vendor or not (amount or debit or credit):return []
        is_amex='appears on your statement as' in names or {'card member','account #','category'} <= names.keys()
        ref_col = col('reference', 'transaction id', 'transaction reference') if is_amex else col('transaction id', 'transaction reference')
        result=[]
        for r in reader:
            if not any(str(x or '').strip() for x in r.values()):
                continue
            if len(result) >= 1500:
                from fastapi import HTTPException
                raise HTTPException(422, 'Split statements with more than 1,500 transactions before importing.')
            description = str(r.get(vendor) or '').strip()[:240]
            trx_type = str(r.get(col('type','transaction type','debit/credit')) or '').strip().casefold()
            debit_value, credit_value = cents(r.get(debit)), cents(r.get(credit))
            v = cents(r.get(amount))
            unknown = False
            if debit_value and credit_value:
                unknown = True
            elif debit_value is not None and not credit_value:
                v = abs(debit_value)
            elif credit_value is not None:
                v = -abs(credit_value)
            elif v is not None:
                if trx_type in ('purchase','sale','debit','charge','withdrawal','fee'):
                    v = abs(v)
                elif trx_type in ('credit','deposit','return','refund','payment'):
                    v = -abs(v)
                elif convention == 'negative_purchases':
                    v = -v
                elif convention != 'positive_purchases' and not is_amex:
                    unknown = True
            metadata = dict(issuer='American Express', cardholder=str(r.get(col('card member','cardholder','card member name')) or '').strip()[:120],
                        category=str(r.get(col('category','expense category')) or '').strip()[:160],
                        refund=trx_type in ('refund','return') or bool(re.search(r'\b(?:refund|returned merchandise)\b',description,re.I))) if is_amex else {}
            if ref_col:
                metadata['transaction_ref'] = str(r.get(ref_col) or '').strip().lstrip("'")[:100]
            result.append(dict(**metadata,date=day(r.get(when)),vendor=description,amount=None if v is None else format(Decimal(v)/100,'.2f'),
                               direction_unknown=unknown, currency=str(r.get(col('currency','currency code')) or '').strip().upper()[:6],
                               exclude_from_expenses=trx_type in ('payment','transfer'),
                               receipt_number=str(r.get(col('receipt number','receipt #') if is_amex else col('receipt number','receipt #','receipt')) or '')[:100],
                               card_last4=card(r.get(col('card last4','card last 4','card last four','last 4','card','account #','card ending','account ending'))),
                               po_number=str(r.get(col('purchase order','po','po number')) or '')[:100]))
        return result
    except (csv.Error,ValueError,TypeError):
        return []


DATE_FIELD = r'(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2}(?:\d{2})?)?)'
FULL_DATE = r'(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2}(?:\d{2})?|[A-Za-z]{3,9} \d{1,2},? \d{4})'
PRINTED_ROW = re.compile(r'^\s*('+DATE_FIELD+r')\s+(?:('+DATE_FIELD+r')\s+)?(.{2,200}?)\s{2,}(\(?-?\$?[\d,]+\.\d{2}\)?)(?:\s+(CR|DR))?\s*$',re.I)


def printed_rows(text):
    """Use printed section headings and statement dates to interpret PDF columns."""
    period=re.search(r'(?im)(?:statement period|billing period|opening/closing date)\s*[: ]*('+FULL_DATE+r')\s*(?:-|–|to|through)\s*('+FULL_DATE+r')',text)
    span=[day(x) for x in period.groups()] if period else []
    credit_card=bool(re.search(r'\b(?:credit card statement|credit limit|minimum payment due)\b',text,re.I))
    is_amex=bool(re.search(r'\bamerican express\b',text,re.I) and credit_card)
    holder=last=''
    pending_header=''
    direction=''
    rows=[]
    for line in text.splitlines():
        normalized=' '.join(line.casefold().split()).strip(':')
        if normalized in ('payments and credits','deposits and credits','deposits','credits','payments received','payments'):
            direction='credit'
        elif normalized in ('purchases','new charges','withdrawals','withdrawals and debits','electronic withdrawals','debits','fees charged'):
            direction='debit'
        elif normalized in ('account activity','transaction details','transactions','transaction activity'):
            direction=''
        if is_amex:
            member=re.match(r'^\s*(?:card member|cardholder)\s*:\s*([^\d|:]{2,80}?)(?:\s{2,}|$)',line,re.I)
            account=re.search(r'\b(?:account|card) ending(?: in)?\s*[:*x -]*(\d{4,5})\b',line,re.I)
            if member and account:
                holder,last,pending_header=member[1].strip(),account[1][-4:],''
            elif member:
                holder=member[1].strip()
                if pending_header!='account':
                    last=''
                pending_header='member'
            elif account:
                if pending_header!='member' and last!=account[1][-4:]:
                    holder=''
                last=account[1][-4:]
                pending_header='account'
            elif normalized:
                pending_header=''
        match=PRINTED_ROW.fullmatch(line)
        if not match:
            continue
        raw_date, _, vendor, printed_amount, marker=match.groups()
        vendor=vendor.strip()
        if re.search(r'\b(?:opening|closing|previous|ending|beginning|available) balance\b|^total\b',vendor,re.I):
            continue
        amount=cents(printed_amount)
        if amount is None:
            continue
        when=day(raw_date)
        if not when and len(span)==2 and all(span) and raw_date.count('/')==1:
            years={span[0][:4],span[1][:4]}
            eligible=[d for year in years if (d:=day(raw_date+'/'+year)) and span[0]<=d<=span[1]]
            when=eligible[0] if len(eligible)==1 else ''
        if marker:
            amount=abs(amount) if marker.upper()=='DR' else -abs(amount)
        elif direction:
            amount=abs(amount) if direction=='debit' else -abs(amount)
        po=re.search(r'\b(?:PO|purchase order)\s*#?[: -]*([A-Z0-9-]*\d[A-Z0-9-]*)\b',vendor,re.I)
        amex=dict(issuer='American Express',cardholder=holder,card_last4=last,
                  refund=bool(re.search(r'\b(?:refund|returned merchandise)\b',vendor,re.I))) if is_amex else {}
        rows.append(dict(**amex,date=when,vendor=vendor,amount=format(Decimal(amount)/100,'.2f'),
                         direction_unknown=not (direction or marker or credit_card),po_number=po[1] if po else ''))
        if len(rows)>1500:
            from fastapi import HTTPException
            raise HTTPException(422,'Split statements with more than 1,500 transactions before importing.')
    return rows


TABLE_FILES = {'.xlsx','.ods','.tsv','.csv'}
STATEMENT_FILES = TABLE_FILES | {'.pdf','.txt','.docx','.odt'}


def table_activity(records, convention=''):
    """Find transaction tables below a cover heading, excluding summary sheets."""
    rows=[]
    buf=StringIO()
    writer=csv.writer(buf)
    in_table=False
    for record in records:
        values=[x.date().isoformat() if isinstance(x,datetime) else x.isoformat() if isinstance(x,date) else str(x or '') if x!=0 else '0' for x in record]
        names={s.strip().casefold() for s in values}
        header=bool(names & {'date','transaction date','posted date','posting date','trans date'} and names & {'merchant','vendor','description','payee','transaction description'} and names & {'amount','transaction amount','debits','debit','charges','charge','withdrawal','credit','credits'})
        if header:
            if in_table:
                rows.extend(csv_rows(buf.getvalue(),convention))
                buf=StringIO();writer=csv.writer(buf)
            in_table=True
        if in_table and any(x.strip() for x in values):
            writer.writerow(values)
    if in_table:rows.extend(csv_rows(buf.getvalue(),convention))
    return rows


def workbook_rows(raw, convention):
    from fastapi import HTTPException
    from openpyxl import load_workbook
    from zipfile import ZipFile, BadZipFile
    try:
        with ZipFile(BytesIO(raw)) as zipped:
            if sum(x.file_size for x in zipped.infolist())>24*1024*1024:
                raise HTTPException(413,'This workbook is too large to read.')
        book=load_workbook(BytesIO(raw),read_only=True,data_only=True,keep_links=False)
        try:
            rows=[]
            summary=None
            for sheet in book:
                if (sheet.max_row or 0)*(sheet.max_column or 0)>240000:
                    raise HTTPException(413,'Split large worksheets before importing.')
                if sheet.title.strip().casefold()=='transaction summary':
                    for record in sheet.values:
                        if len(record)>=4 and str(record[0]).strip().casefold()=='total':
                            summary=(cents(record[1]),cents(record[2]))
                else:
                    rows.extend(table_activity(sheet.values,convention))
                if len(rows)>1500:raise HTTPException(422,'Split statements over 1,500 transactions.')
            if rows and summary and all(t.get('issuer')=='American Express' for t in rows):
                amounts=[cents(t['amount']) for t in rows]
                if None in amounts or (sum(min(0,n) for n in amounts),sum(max(0,n) for n in amounts))!=summary:
                    raise HTTPException(422,'The activity does not balance to the workbook summary. Review the original before filing.')
            return rows
        finally:
            book.close()
    except HTTPException:
        raise
    except (BadZipFile, ValueError, TypeError, OSError, KeyError, IndexError, RuntimeError) as exc:
        raise HTTPException(422,'This workbook could not be read. Check the original file.') from exc


def extract(name,raw,convention=''):
    suffix=Path(name).suffix.lower()
    if suffix=='.xlsx':
        return workbook_rows(raw,convention)
    if suffix in ('.csv','.txt','.tsv','.ods','.docx','.odt'):
        from app.services.dispatch_files import office_text
        text=office_text(raw,suffix)
        separator='\t' if suffix in ('.tsv','.ods') else ','
        rows=table_activity(csv.reader(StringIO(text),delimiter=separator),convention)
        if rows:return rows
    elif suffix=='.pdf':
        from pypdf import PdfReader
        try:
            pages=PdfReader(BytesIO(raw)).pages
            if len(pages)>100:
                from fastapi import HTTPException
                raise HTTPException(422,'Split PDFs over 100 pages or upload the full transaction CSV.')
            text='\n'.join(p.extract_text(extraction_mode='layout') or '' for p in pages)
        except (ValueError, OSError, RuntimeError, KeyError, IndexError, NotImplementedError):
            return []
        except Exception as exc:
            from fastapi import HTTPException
            if isinstance(exc,HTTPException):raise
            return []
    else:return []
    return printed_rows(text)


def compatible(tx, receipt):
    if cents(tx.get('amount')) is None or cents(tx.get('amount'))!=cents(receipt.get('amount')) or cents(tx.get('amount'))<=0:
        return False
    v=merchant(tx.get('vendor'))
    receipt_names={merchant(s) for s in re.split(r'\s+d\.?b\.?a\.?\s+',str(receipt.get('vendor') or ''),flags=re.I)}
    tx_names={merchant(s) for s in re.split(r'\s+d\.?b\.?a\.?\s+',str(tx.get('vendor') or ''),flags=re.I)}
    if not v:return False
    same=bool((tx_names & receipt_names)-{''})
    if not same:
        # Keep merchant() stable for existing statement IDs. Card descriptions
        # such as FACEBK *<reference> need a corroborating card ending.
        from app.services.meta_ad_receipts import ad_merchant
        last = card(tx.get('card_last4'))
        same = bool(last and last == card(receipt.get('card_last4')) and
                    ad_merchant(tx.get('vendor')) and ad_merchant(receipt.get('vendor')))
    if not same and tx.get('issuer')=='American Express':
        # Amex often appends the store location to the receipt's trading name.
        def store_name(name):
            name=re.sub(r'^wal mart\b','walmart',name)
            return re.sub(r'^walmart (?:wm )?supercenter', 'walmart ', name).replace('  ',' ').strip()
        store=store_name(v)
        same=any(len(store_name(name))>=5 and (store==store_name(name) or store.startswith(store_name(name)+' '))
                 for name in receipt_names)
    if not same or receipt.get('split_tender') or str(receipt.get('card_brand') or '').lower()=='cash':return False
    if tx.get('issuer')=='American Express' and str(receipt.get('card_brand') or '').lower() in ('visa','mastercard','discover'):return False
    d1,d2=day(tx.get('date')),day(receipt.get('date'))
    if not d1 or not d2:return False
    a,b=card(tx.get('card_last4')),card(receipt.get('card_last4'))
    n,m=[str(t.get('receipt_number') or '').strip().casefold() for t in (tx,receipt)]
    if a and b and a!=b or n and m and n!=m:return False
    delta=abs((date.fromisoformat(d1)-date.fromisoformat(d2)).days)
    return delta<=5 and bool(a and a==b or n and n==m or delta==0)


def sdc_report(req, ident):
    from fastapi import HTTPException
    from app.routers import document_vault as vault
    from app.services import sdc_mail_intake as mail, sdc_spending as spending
    spending.guard(req)
    with vault._lock:
        folder,idx=vault.paths(req,'sdc')
        docs=vault.read(idx)
    statements=[r for r in docs if r.get('document_type')=='statement' and r.get('library_scope','accounting')=='accounting']
    target=next((r for r in statements if r['id']==ident),None)
    if not target:raise HTTPException(404,'Statement unavailable')
    expenses=spending.overview(req,period='all')['items']
    receipts={}
    for doc in docs:
        if doc.get('document_type')!='receipt' or doc.get('library_scope','accounting')!='accounting':continue
        f=doc.get('extracted') or {}
        if f.get('currency') and str(f['currency']).upper()!='USD':
            continue
        receipts['doc:'+doc['id']]=dict(vendor=doc.get('vendor') or f.get('vendor'),date=doc.get('document_date') or f.get('document_date'),
            amount=f.get('amount'),receipt_number=doc.get('document_number'),card_last4=card(f.get('card_last4')),
            card_brand=f.get('card_brand'),split_tender=f.get('split_tender'),target='document' if doc.get('attachment') else 'document_entry',id=doc['id'],label=doc.get('original_filename') or 'Saved receipt')
    receipt_expenses={}
    with mail.database(req) as db:
        mail.sdc_paid_receipts.refresh_pending(req,db)
        for row in db.execute("""SELECT id,subject,body,fields,state,record_id FROM tickets
            WHERE kind='Expense receipt' AND state!='Supporting copy'
              AND NOT EXISTS(SELECT 1 FROM inbox_folders f WHERE f.ticket=tickets.id AND f.folder='Trash')"""):

            f=json.loads(row['fields'])
            key='atlas:'+row['id']
            for exp in expenses:
                if row['record_id'] and row['state'] in ('Linked expense','Filed') and row['record_id'] in (exp['id'],exp['record_id']):
                    doc_id=next((link['document_id'] for link in exp.get('document_links',[]) if 'doc:'+link['document_id'] in receipts),'')
                    key='doc:'+doc_id if doc_id else 'expense:'+exp['id']
                    receipt_expenses[key]=exp
                    break
            receipts[key]=dict(vendor=f.get('vendor'),date=f.get('date'),amount=f.get('amount'),receipt_number=f.get('reference'),
                               card_brand=expense_receipt(f)['card_brand'], card_last4=card(f.get('payment_method')) or card(row['body']),
                               target='atlas',id=row['id'],label=row['subject'])
    saved={};used=set()
    for exp in expenses:
        for link in exp.get('document_links',[]):
            line=link.get('document_line_id')
            if line:
                saved[(link['document_id'],line)]=exp
                used.update('doc:'+x['document_id'] for x in exp['document_links'] if 'doc:'+x['document_id'] in receipts)
                used.add('expense:'+exp['id'])
    by_amount=defaultdict(list)
    for key,r in receipts.items():
        if key not in used:by_amount[cents(r.get('amount'))].append((key,r))
    candidates={};claims=Counter();seen=set();shown=[]
    for st in [target]+[s for s in statements if s['id']!=ident]:
        digest=st.get('statement_digest') or st['id']
        if digest in seen:continue
        seen.add(digest)
        lines=(st.get('extracted') or {}).get('transactions') or []
        if not lines and st.get('attachment') and Path(st['attachment']).name==st['attachment']:
            file=folder/'attachments'/st['attachment']
            if file.exists():lines=extract(st.get('original_filename',''),file.read_bytes())
        for i,tx in enumerate(lines[:1500]):
            if not isinstance(tx,dict):continue
            line_id=str(tx.get('line_id') or i+1)
            key=(st['id'],line_id)
            opts=[] if excluded(tx) else [k for k,r in by_amount[cents(tx.get('amount'))] if compatible(tx,r)]
            candidates[key]=opts;claims.update(set(opts))
            if st['id']==ident:shown.append((key,tx))
    result=[]
    for key,tx in shown:
        opts=candidates[key];match=None
        status=excluded(tx)
        if (status=='Credit or deposit' and tx.get('issuer')=='American Express'
                and re.match(r'^(?:mobile|online|automatic) payment\s*-\s*thank you\b',str(tx.get('vendor','')),re.I)):
            status='Payment or transfer'
        if not status:
            if key in saved:
                exp=saved[key]
                has_receipt = 'expense:'+exp['id'] in receipts or any('doc:'+l['document_id'] in receipts for l in exp.get('document_links',[]))
                status='Receipt matched' if has_receipt else 'Expense recorded · receipt missing'
                match=dict(target='expense',id=exp['id'],label=exp['vendor'])
                if not has_receipt and len(opts)==1 and claims[opts[0]]==1:
                    match=receipts[opts[0]];status='Receipt matched'
                elif not has_receipt and opts:status='Possible receipts · review'
            elif len(opts)==1 and claims[opts[0]]==1:
                match=receipts[opts[0]];status='Receipt matched'
            elif opts:status='Possible receipts · review'
            elif not day(tx.get('date')) or cents(tx.get('amount')) is None or not merchant(tx.get('vendor')):status='Review statement line'
            else:
                known=[e for e in expenses if compatible(tx,expense_receipt(e))]
                status='Expense recorded · receipt missing' if known else 'Missing receipt'
                if len(known)==1:match=dict(target='expense',id=known[0]['id'],label=known[0]['vendor'])
        exp=saved.get(key) or {}
        if not exp and status=='Receipt matched' and len(opts)==1:
            exp=receipt_expenses.get(opts[0],{})
        result.append(dict(cardholder=tx.get('cardholder',''),paid_by=exp.get('person_name',''),card_last4=card(tx.get('card_last4')),category=exp.get('category') or tx.get('category',''),
                           scope=exp.get('expense_scope',''),expense_id=exp.get('id',''),
                           receipt_ids=list(dict.fromkeys([l['document_id'] for l in exp.get('document_links',[]) if l.get('document_type')=='receipt']+
                               ([match['id']] if match and match.get('target') in ('document','document_entry') else []))),line=key[1],date=tx.get('date'),vendor=tx.get('vendor'),amount=tx.get('amount'),status=status,
                           source={k:match[k] for k in ('target','id','label')} if match else None))
    return dict(items=result,counts=dict(Counter(r['status'] for r in result)))


def pending_pds_receipts(req, statements):
    """Relate paid Moses intake to an open line while the original awaits filing."""
    from app.services import pds_center_access
    if not pds_center_access.unlocked(req):
        return []
    from app.routers import pds_moses_center as center
    by_amount = defaultdict(list)
    with center.database(req) as db:
        drafts = {}
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='expense_drafts' AND type='table'").fetchone():
            drafts = {ident:json.loads(data) for ident,data in db.execute('SELECT case_id,data FROM expense_drafts')}
        for ident,data in db.execute("""SELECT id,data FROM cases WHERE json_extract(data,'$.kind')='Expense receipt'
                                      AND json_extract(data,'$.state')='Review'"""):
            row=json.loads(data)
            receipt={**(row.get('expense_review') or {}),**drafts.get(ident,{})}
            if receipt.get('payment_evidence')=='Payment shown':
                by_amount[cents(receipt.get('amount'))].append((ident,receipt))
    candidates=[]
    claims=Counter()
    for st in statements:
        if st.get('deleted_at'):
            continue
        for i,tx in enumerate(st.get('transactions') or []):
            if excluded(tx) or tx.get('matched_receipt_id') or tx.get('receipt_link_suppressed'):
                continue
            options=[ident for ident,receipt in by_amount.get(cents(tx.get('amount')),[]) if compatible(tx,receipt)]
            claims.update(options)
            if len(options)==1:
                candidates.append((st['id'],i,options[0]))
    return [dict(statement_id=st,index=i,case_id=ident) for st,i,ident in candidates if claims[ident]==1]


REVIEW_QUESTION=re.compile(
    r"(?:please )?(?:(?:show(?: me)?|review|check|open|reconcile) (?:the |our |my )?(?:latest |last |most recent )?"
    r"(?:(?:bank|card|credit card) )?statement(?: (?:charges|receipts|matches))?|(?:show(?: me)? |which |any |are there (?:any )?)?"
    r"(?:missing receipts|receipts (?:are |am i |are we )?missing)(?: (?:on|from|for) (?:my |our |the )?(?:last |latest )?statement)?)",re.I)


def breakdown_question(message):
    text=message.casefold()
    if not re.search(r'\b(?:statement|amex)\b',text) or not re.search(r'\b(?:how much|break ?down|breakdown|total|spen[dt](?:ing)?|show)\b',text):
        return ''
    if re.search(r'\b(?:person|employee|cardholder|card member|each person|paid by)\b',text):return 'person'
    if re.search(r'\b(?:category|categories|merchant type)\b',text):return 'category'
    if re.search(r'\b(?:business|personal|unclassified|expense type)\b',text):return 'scope'
    return ''


def breakdown_text(rows,group):
    totals=defaultdict(int)
    for label,value in rows:
        amount=cents(value)
        if amount is not None:totals[label or 'Unassigned']+=amount
    if not totals:return 'No itemized spending is available on this statement.'
    def fmt(value):
        return ('-' if value<0 else '')+f'${abs(value)/100:,.2f}'
    ordered=sorted(totals.items(),key=lambda pair:(-abs(pair[1]),pair[0]))
    return 'Statement spending by '+group+'\n'+'\n'.join(f'{name} · {fmt(value)}' for name,value in ordered)


def pds_breakdown(request, charges, group):
    """Use approved receipt splits for the matched charge, preserving the full card total."""
    from app.routers import receipts
    from app.services import pds_receipt_lines as lines, pds_receipt_register as register
    from fastapi import HTTPException

    records = {}
    if any(c.get('matched_receipt_id') for c in charges):
        records = {r['id']:r for r in receipts._load(receipts._paths(request)[1])
                   if r.get('authorization_status')=='Authorized' and not r.get('deleted_at')}
    for charge in charges:
        if excluded(charge) in ('Payment or transfer','Review currency','Review debit or credit'):
            continue
        receipt = records.get(charge.get('matched_receipt_id'))
        if group == 'person':
            yield charge.get('employee') or (receipt or {}).get('employee'), charge.get('amount')
            continue
        if receipt and lines.matchable(charge,receipt):
            try:
                parts = list(register.allocations(receipt))
                business = sum(v for _,category,v in parts if not lines.personal(receipt,category))
                if 0 <= business <= lines.cents(charge['amount']):
                    for _,category,amount in parts:
                        scope = 'personal' if lines.personal(receipt,category) else 'business'
                        yield (scope if group=='scope' else category), Decimal(amount)/100
                    continue
            except HTTPException:
                pass
            yield 'Check receipt split', charge.get('amount')
            continue
        scope = 'personal' if lines.personal(charge) else charge.get('expense_scope') or 'unclassified'
        yield (scope if group=='scope' else charge.get('category')), charge.get('amount')


def chat_report(req, workspace, group=''):
    if workspace=='sdc':
        from app.routers import document_vault as vault
        docs=vault.listing('sdc',req,'statement','accounting')['items']
        if not docs:
            return dict(workspace='sdc',read_only=True,matches=[],answer='Upload a statement to see which charges have receipts.',navigation=[
                dict(target='sdc_statement_upload',label='Upload statement')])
        st=max(docs,key=lambda d:d.get('created_at') or '')
        report=sdc_report(req,st['id'])
        summary=', '.join(f'{v} {k.lower()}' for k,v in report['counts'].items()) or 'no transaction rows read'
        name=st.get('original_filename') or st.get('vendor') or 'Latest upload'
        answer=f'{name} · {summary}.'
        if group:
            key={'person':'paid_by','category':'category','scope':'scope'}[group]
            answer=breakdown_text(((r.get(key),r['amount']) for r in report['items'] if r.get('expense_id')),group)
        return dict(workspace='sdc',read_only=True,matches=[],answer=answer,navigation=[
            dict(target='sdc_statement',label='Review statement charges',statement_id=st['id'])])
    from app.routers import accounting
    accounting.require_office(req,pin=False)
    target=dict(target='pds_statements',label='Open statements in Accounting')
    answer='Open Accounting to review statement charges and receipt matches.'
    if accounting.access(req)['unlocked']:
        rows=[s for s in accounting.read(accounting.paths(req),'statements') if not s.get('deleted_at')]
        if rows:
            st=max(rows,key=lambda r:r.get('created_at') or '')
            lines=st.get('transactions') or []
            linked=sum(bool(t.get('matched_receipt_id')) for t in lines)
            target['statement_id']=st['id']
            missing=sum(not t.get('matched_receipt_id') and not t.get('exclude_from_expenses') and t.get('expense_scope')!='personal' and
                        (cents(t.get('amount')) or 0)>0 for t in lines)
            answer=f"{st.get('issuer') or 'Latest statement'} · {len(lines)} transactions, {linked} filed receipts linked, {missing} purchases without a linked receipt."
            if group:
                answer=breakdown_text(pds_breakdown(req,lines,group),group)
        else:
            answer='Upload your first statement in Accounting to review its charges against receipts.'
    return dict(workspace='pds',read_only=True,matches=[],answer=answer,navigation=[target])
