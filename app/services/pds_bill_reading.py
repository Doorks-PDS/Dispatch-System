"""Read separately labeled supplier references from the current message and its originals."""
import re
from datetime import datetime

TOKEN = r'(?=[A-Z\d./-]*\d)[A-Z\d]+(?:[./-][A-Z\d]+)*'
SEP = r'[ \t]*(?:(?:number|num\.?|no\.?|ref(?:erence)?|#)[ \t]*)?[:#]?[ \t]*(?:\n[ \t]*)?'
REFS = {
    'po_number': r'(?:purchase order|P[./]?O\.?)(?![a-z])',
    'vendor_order_number': r'(?:(?:sales|supplier|vendor|confirmation|our)\s+order|order(?!\s+(?:date|total|confirmation\b(?!\s*(?:#|no\.|number)))))',
    'bill_number': r'(?:invoice|bill)(?!\s+(?:date|total|amount|due|PO-))',
}
DATE = r'(\d{4}-\d\d-\d\d|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})'


def date_value(value):
    for fmt in ('%Y-%m-%d', '%m/%d/%Y', '%m/%d/%y', '%m-%d-%Y', '%m.%d.%Y'):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return ''


def label_columns(text):
    # ERP PDFs often have a row of field names above a row of values.
    lines=text.splitlines()
    labeled=[]
    index=0
    while index<len(lines):
        columns=re.split(r'\s{2,}|\t|\s*\|\s*',lines[index].strip())
        if len(columns)>1 and all(re.fullmatch(r"[A-Za-z][A-Za-z .#:/-]{0,45}",name) for name in columns):
            following=index+1
            while following<len(lines) and not lines[following].strip():
                following+=1
            if following<len(lines):
                values=re.split(r'\s{2,}|\t|\s*\|\s*',lines[following].strip())
                if len(columns)==len(values) and all(re.search(r'\d',v) for v in values):
                    labeled.extend(name+': '+value for name,value in zip(columns,values))
                    index=following+1
                    continue
        labeled.append(lines[index])
        index+=1
    return '\n'.join(labeled)


def fields(text):
    # Online bill notices often put the two headings together, then emit each
    # cell on its own line. Read only consecutive invoice/amount pairs.
    header = r'\binvoice\s+(?:number|no\.?|#)\s*\|?\s*(?:invoice\s+)?amount\b'
    pair = re.compile(r'\s*\|?\s*('+TOKEN+r')(?:\s*\|\s*|\s+)(?:USD\s*)?\$?([\d,]+\.\d{2})(?![\w.])',re.I)
    table_rows = []
    for heading in re.finditer(header,text,re.I):
        offset = heading.end()
        while match := pair.match(text,offset):
            table_rows.append((match[1],match[2]))
            offset = match.end()
    if table_rows:
        text += '\n'+'\n'.join('Invoice Number: '+number+'\nInvoice Total: '+amount for number,amount in table_rows)
    text=label_columns(text)
    result = {}
    conflicts = []
    def collect(key, values):
        distinct = {v.casefold(): v for v in values if v}
        if len(distinct) == 1:
            result[key] = next(iter(distinct.values()))
        elif distinct:
            conflicts.append(key)

    for key, label in REFS.items():
        matches = re.finditer(r'\b' + label + SEP + '(' + TOKEN + r')(?![\w/.-])', text, re.I)
        values = []
        for hit in matches:
            if key == 'vendor_order_number' and re.search(r'\b(?:purchase|work|customer)\s*$',text[max(0,hit.start()-16):hit.start()],re.I):
                continue
            values.append(hit[1])
        collect(key, values)
    for key,label in [('bill_date',r'(?:invoice|bill)\s+date'),('due_date',r'(?:payment\s+)?due(?:\s+date)?')]:
        collect(key,[date_value(v) for v in re.findall(r'\b'+label+SEP+DATE,text,re.I)])
    for label in [r'(?:invoice|bill|grand) total|total invoice(?: amount)?',r'total (?:amount )?due|amount due|balance due',r'^[ \t]*total']:
        numbers = re.findall(r'(?:\b(?:'+label+r'))[ \t]*[:=]?[ \t]*(?:USD[ \t]*)?\$?[ \t]*([\d,]+(?:\.\d{2})?)(?![.\d\w])',text,re.I|re.M)
        if numbers:
            collect('amount',[n.replace(',','')+'.00' if '.' not in n else n.replace(',','') for n in numbers if len(n)<18 and n.replace(',','').replace('.','').isdigit()])
            break
    if 'bill_number' in conflicts and table_rows and 'amount' not in conflicts:
        result.pop('amount',None)
        conflicts.append('amount')
    return result, conflicts
