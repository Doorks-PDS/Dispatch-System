"""Read a saved estimate for an editable invoice. Reading never issues a document."""
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re

from fastapi import HTTPException


def source(request, identifier, job_id):
    from app.routers import document_vault as vault
    vault.allowed_reference(request, 'pds', 'business', 'estimate')
    folder, index = vault.paths(request, 'pds')
    row = next((r for r in vault.read(index) if r['id'] == identifier), None)
    job = request.app.state.calendar_store.get_job(job_id)
    if not row or not job or row.get('source') != 'external' or row.get('document_type') != 'estimate' or row.get('library_scope') != 'business':
        raise HTTPException(404, 'Linked estimate not found')
    number = str(row.get('job_number') or '').strip().casefold()
    if not number or number != str(job.get('job_number') or '').strip().casefold():
        raise HTTPException(409, 'This estimate is linked to another job')
    return row, folder/'attachments'/Path(row.get('attachment') or '').name


def number(value):
    try:
        text = str(value).strip().removeprefix('$').replace(',', '')
        if not re.fullmatch(r'\d+(?:\.\d{1,4})?', text):
            return None
        value = Decimal(text)
        return str(value) if value < 1_000_000_000 else None
    except (ValueError, InvalidOperation):
        return None


def fields(row):
    def first(*keys):
        return next((row[k] for k in keys if row.get(k) not in (None,'')), '')
    return dict(description=str(first('description','name','item'))[:800], code=str(first('code','sku','part_number'))[:80],
                qty=number(first('qty','quantity')),rate=number(first('rate','unit_price','unit_cost','price')),
                taxable=row['taxable'] if isinstance(row.get('taxable'),bool) else None)


def pdf_lines(text):
    """Use the printed column headings. Keep continuation descriptions with their priced row."""
    rows=[]
    columns=[]
    pending=[]
    for line in text.splitlines():
        cells=[(m.start(),m.group().strip()) for m in re.finditer(r'\S+(?:[^\S\n]\S+)*',line.rstrip())]
        headings=[(offset,{'quantity':'qty','unit price':'rate','price':'rate','item':'code','item code':'code','item description':'description'}.get(label.casefold(), label.casefold())) for offset,label in cells]
        if {'description','qty','rate'} <= {label for _,label in headings}:
            columns=headings;pending=[];continue
        if not columns:continue
        if re.match(r'^\s*(?:subtotal|sales tax|total|balance due)\b',line,re.I):
            columns=[];pending=[];continue
        if not cells:continue
        parsed={}
        for offset,value in cells:
            # Right-aligned numbers may start a few spaces before their heading.
            key=min(columns,key=lambda column:abs(column[0]-offset))[1]
            if key in parsed:parsed[key]+=' '+value
            else:parsed[key]=value
        if set(parsed)=={'description'}:
            if rows:rows[-1]['description']=(rows[-1]['description']+' '+parsed['description'])[:800]
            else:pending.append(parsed['description'])
        elif parsed.get('description') or parsed.get('code'):
            if pending:parsed['description']=' '.join(pending+[parsed.get('description','')]);pending=[]
            rows.append(fields(parsed))
    return rows


def printed_tax_rates(text):
    # Accept only an explicitly labeled percentage. A dollar total cannot establish a rate.
    pattern = r"^\s*(?:sales\s+tax(?:\s+rate)?|tax\s+rate)\s*[:(\-]?\s*(\d{1,2}(?:\.\d{1,4})?)\s*%"
    return {Decimal(value) for value in re.findall(pattern, text, re.I | re.M)}


def preview(request, identifier, job_id):
    row,path=source(request,identifier,job_id)
    extracted=row.get('extracted') or {}
    items=extracted.get('items') or extracted.get('line_items') or []
    lines=[fields(line) for line in items[:200] if isinstance(line,dict)] if isinstance(items,list) else []
    raw_rate = str(extracted.get('tax_rate') if extracted.get('tax_rate') is not None else '').strip()
    rates = {Decimal(raw_rate.rstrip('%').strip())} if re.fullmatch(r'\d{1,2}(?:\.\d{1,4})?\s*%?',raw_rate) else set()
    read_lines = not lines
    if path.suffix.lower()=='.pdf' and path.is_file():
        from pypdf import PdfReader
        try:
            pages=PdfReader(path).pages
            if len(pages)<=40:
                for page in pages:
                    text = page.extract_text(extraction_mode='layout') or ''
                    if read_lines:
                        lines.extend(pdf_lines(text))
                    rates.update(printed_tax_rates(text))
        except Exception:
            # Older or scanned originals remain available for manual transcription.
            if read_lines:
                lines=[]
            rates.clear()
    return dict(tax_rate=float(next(iter(rates))) if len(rates)==1 else None, id=row['id'],number=row.get('document_number') or '',job_id=job_id,
                items=lines[:200],notes=row.get('notes') or '',has_file=bool(row.get('attachment')))
