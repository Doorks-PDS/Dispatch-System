"""Read-only PDS period activity. Cash, purchases and earned pay have separate bases."""
from collections import defaultdict
from datetime import date
from fastapi import HTTPException
from app.services import pds_receipt_lines as lines, pds_receipt_register, statement_review as review


def period_activity(start, end, purchases, receipts, statements, payments, linked):
    entries, flags = [], []
    def inside(day):
        try:
            return start <= date.fromisoformat(day) <= end
        except (TypeError, ValueError):
            return False

    def flag(day, name, ref, reason):
        if day and review_date(day) is None:
            day, reason = '', 'Check the transaction date · ' + reason
        if not day or inside(day):
            flags.append(dict(date=day, party=name, reference=ref, reason=reason))

    def add(metric, day, name, ref, amount, category='', employee='', job=''):
        if not inside(day):
            if review_date(day) is None:
                flag('', name, ref, 'Check the transaction date')
            return
        if amount is None:
            flag(day,name,ref,'Check the amount')
            return
        entries.append(dict(metric=metric,date=day,party=name,reference=ref,amount=amount,
                            category=category,employee=employee,job=job))

    def review_date(day):
        try:
            return date.fromisoformat(day)
        except (TypeError,ValueError):
            return None

    # Check overlap across period boundaries, even if only one side is visible.
    known=defaultdict(list)
    def identity(party,amount):
        return review.merchant(party),amount

    def overlap(name, amount, day, po, po_id=None, *, charge=None):
        for original, order, order_id, receipt in known[identity(name,amount)]:
            if charge and receipt and lines.distinct(charge,receipt):
                continue
            if po and order and str(po).strip().casefold() == str(order).strip().casefold():
                return True
            if po_id and order_id:
                if po_id == order_id:
                    return True
                # Only two distinct local IDs establish separate purchases.
                # Printed numbers may be two aliases of the same Desktop PO.
                if not any(str(key).startswith('qbpo-') for key in (po_id, order_id)):
                    continue
            if review_date(day) and review_date(original) and abs((date.fromisoformat(day)-date.fromisoformat(original)).days)<=5:
                return True
        return False

    for item in purchases['review']:
        flag(item.get('bill_date'),item['supplier'],item['bill_number'],item['reason'])
    for b in purchases['items']:
        day,name,ref=b.get('bill_date'),b['supplier'],b['bill_number']
        amount=review.cents(b.get('amount'))
        for linked_po in [b, *(b.get('po_aliases') or [])]:
            known[identity(name,amount)].append((day,linked_po.get('po_number'),linked_po.get('po_id'),None))
        add('purchases',day,name,ref,amount,b.get('category') or 'Supplier bills',job=b.get('job_number',''))

    active=[r for r in receipts if not r.get('deleted_at') and r.get('document_type','Receipt')=='Receipt']
    ids={r['id'] for r in active}
    linked_receipts={r['matched_receipt_id']:r for _,_,r in lines.links(statements)}
    seen=set()
    receipt_dates=defaultdict(list)
    personal=defaultdict(list)
    for statement in statements:
        if not statement.get('deleted_at'):
            for charge in statement.get('transactions',[]):
                if lines.personal(charge):
                    personal[identity(charge.get('vendor'),review.cents(charge.get('amount')))].append(charge)
    for r in active:
        day,name=r.get('date'),r.get('vendor','')
        ref=r.get('receipt_number') or r['id']
        amount=review.cents(r.get('amount'))
        charge=linked_receipts.get(r['id'])
        if lines.personal(r):
            if charge and not lines.personal(charge):
                flag(day,name,ref,'Personal receipt linked to a card charge · check the expense type')
            continue
        if r.get('authorization_status')!='Authorized':
            flag(day,name,ref,'Authorize receipt' + (' · card matched' if charge else ''))
            continue
        if not charge and any(review.compatible(c,r) and (
                c.get('card_last4') and c['card_last4']==r.get('card_last4') or
                c.get('receipt_number') and c['receipt_number']==r.get('receipt_number'))
                for c in personal[identity(name,amount)]):
            flag(day,name,ref,'Check business receipt against a personal card charge')
            continue
        if charge and (charge.get('expense_scope')=='personal' or charge.get('exclude_from_expenses') or not lines.matchable(charge,r)):
            flag(day,name,ref,'Review conflicting card and receipt records')
            continue
        # A photo and a forwarded copy can use purchase vs posting dates.
        # Require the same receipt number, merchant and cents across that short window.
        number = str(r.get('receipt_number') or '').strip().casefold()
        purchase = (identity(name, amount), number)
        key = (purchase, day, number or (('card', r['card_last4']) if r.get('card_last4') else ref))
        when = review_date(day)
        repeated = number and when and any(abs((when - d).days) <= 5 for d in receipt_dates[purchase])
        if repeated or key in seen or overlap(name,amount,day,r.get('po_number'),r.get('po_id')):
            flag(day,name,ref,'Possible duplicate of a purchase already counted')
            continue
        try:
            allocations=list(pds_receipt_register.allocations(r))
        except HTTPException:
            flag(day,name,ref,'Review receipt amounts')
            continue
        business = [(category,value) for _,category,value in allocations if not lines.personal(r,category)]
        if amount is None:
            flag(day,name,ref,'Check the receipt amount')
            continue
        if not 0 <= sum(value for _,value in business) <= amount:
            flag(day,name,ref,'Check discounts split between business and personal items')
            continue
        seen.add(key)
        if when and number:
            receipt_dates[purchase].append(when)
        for category,value in business:
            add('purchases',day,name,ref,value,category,r.get('employee') or (charge or {}).get('employee',''),r.get('job_number',''))
    for r in active:
        known[identity(r.get('vendor',''),review.cents(r.get('amount')))].append((r.get('date'),r.get('po_number'),r.get('po_id'),r))
    charges=set()
    for s in statements:
        if s.get('deleted_at'):
            continue
        for c in s.get('transactions',[]):
            day,name=c.get('date'),c.get('vendor','')
            ref=c.get('transaction_ref') or s.get('issuer') or 'Card'
            amount=review.cents(c.get('amount'))
            if c.get('matched_receipt_id'):
                if c['matched_receipt_id'] not in ids:
                    flag(day,name,ref,'Linked receipt unavailable')
                continue
            reason = review.excluded(c)
            if lines.personal(c) or reason=='Payment or transfer':
                continue
            if reason in ('Review currency', 'Review debit or credit'):
                flag(day, name, ref, reason)
                continue
            if c.get('expense_scope')!='business' or c.get('po_number') or c.get('category')=='Personal / Nonbusiness':
                flag(day,name,ref,'Classify charge or check the purchasing record')
                continue
            key=(identity(name,amount),day,c.get('card_last4'),c.get('transaction_ref'))
            if key in charges or overlap(name,amount,day,None,charge=c):
                flag(day,name,ref,'Possible duplicate · check receipt or supplier bill')
                continue
            charges.add(key)
            add('purchases',day,name,ref,amount,c.get('category') or 'Card purchases',c.get('employee',''))
            if amount and amount>0:
                flag(day,name,ref,'Business charge counted · receipt missing')

    from app.routers.accounting_ledger import payment_reference
    import re

    def invoice_reference(value):
        # Only strip explicit invoice labels from complete reference values.
        raw = str(value or '').strip().casefold()
        match = re.fullmatch(r'(?:(?:qb|quickbooks)\s+)?(?:invoice|inv\.?|qb|quickbooks)(?:\s+(?:no\.?\s*)?#?\s*|#\s*)((?:js)?\d+)', raw)
        return match.group(1) if match else raw

    posted=set()
    for inv in linked:
        for p in inv.get('payments') or []:
            amount=review.cents(p.get('amount'))
            for ref in [inv['number'],inv['qb_number']]:
                if ref:
                    posted.add((invoice_reference(ref),p.get('date'),amount))
            add('received',p.get('date'),inv.get('customer'),inv['number'],amount,'QuickBooks')
    manual=set()
    for p in payments:
        day,name,ref=p.get('date'),p.get('party',''),p.get('reference_id','')
        amount=review.cents(p.get('amount'))
        key=(ref.strip().casefold(),day,amount)
        signature=(key,name.strip().casefold(),p.get('direction'),payment_reference(p))
        matched=(invoice_reference(ref),day,amount) in posted
        if signature in manual or (p.get('direction')=='received' and matched):
            flag(day,name,ref,'Potential duplicate payment excluded · verify registers')
            continue
        manual.add(signature)
        if p.get('direction') in ('received','sent'):
            add(p['direction'],day,name,ref,amount,'Manual register')
    return dict(entries=entries, flags=flags)


def report(request, start, end, payroll=False):
    from app.routers import accounting as acct, accounting_ledger as ledger, receipts, pds_office_reports
    from app.services import pds_desktop_references, pds_native_supplier_bills, pds_payroll
    ledger.guard(request,'pds')
    if payroll:
        pds_office_reports.require_rollup_pin(request)
    start=date.fromisoformat(start) if start else date.min
    end=date.fromisoformat(end) if end else date.max
    if end<start:
        raise HTTPException(422,'Choose a valid period.')
    payments=ledger.load(ledger.path(request,'pds','payments'))
    bills=ledger.bill_balances(ledger.load(ledger.path(request,'pds','bills')),payments)
    combined=pds_native_supplier_bills.combined(request,pds_desktop_references.profile(request),bills)
    linked=acct.linked_invoices(request)
    result=period_activity(start,end,combined,receipts._load(receipts._paths(request)[1]),
                           acct.read(acct.paths(request),'statements'),payments,linked['items'])
    result.update(connected=linked['connected'],synced=combined.get('synced'))
    if payroll:
        stop=min(end,pds_payroll.office_today())
        if start>stop or (stop-start).days>732:
            raise HTTPException(422,'Choose up to two years ending today or earlier for payroll.')
        pay=pds_payroll.report(request,start,stop)
        totals=pay['totals']
        result['payroll']=dict(through=str(stop),amount=lines.cents(totals['gross']),
            pending=int(totals['pending']),unpriced=int(totals['unpriced']),review=int(totals['review']),
            breakdown=[dict(category=key.replace('_',' ').title(),amount=lines.cents(totals[key]))
                       for key in ('regular_pay','ot_pay','dt_pay','pto_pay','holiday_pay','salary_pay')])
    return result
