"""Reconcile receiving against the confirmed PO in the connected Desktop company."""
from decimal import Decimal, InvalidOperation
from uuid import uuid4
from xml.etree import ElementTree as ET

from app.services import pds_desktop_directory as directory
from app.services import pds_desktop_numbers as numbers
from app.services import pds_desktop_posting as posting
from app.services import pds_quickbooks_numbering as numbering
from app.services import pds_quickbooks_purchase_orders as orders


def discover(request, record):
    scope=directory.company_scope(record)
    refs=numbering._references(request)
    table=record.setdefault('po_receipt_tracking',{})
    candidates=[(p,refs.get('supplier_po:'+str(p.get('po_number')),{})) for p in orders._source(request)]
    if not candidates or not directory.database(request).exists():
        return
    with directory.connection(request) as db:
        for po,ref in candidates:
            n=po.get('po_number','')
            if (not orders.PO_RE.fullmatch(n) or ref.get('quickbooks_company_id')!=scope or
                    not ref.get('quickbooks_record_id') or not ref.get('quickbooks_number') or
                    ref.get('source_hash')!=numbers.source_hash('supplier_po',po)):
                continue
            party=directory.link_row(db,scope,'suppliers',po.get('supplier_id') or '')
            if not party:
                continue
            key=scope+':'+n
            identity=dict(scope=scope,number=n,txn=ref['quickbooks_record_id'],reference=ref['quickbooks_number'],party=party)
            row=table.setdefault(key,dict(**identity))
            if any(row.get(k)!=v for k,v in identity.items()):
                row['status']='Review changed PO link'
                continue
            row.update(local='' if po.get('desktop_received') else str(po.get('status') or ''),eligible=True)


def start(request,record,session):
    if not session.get('receipt_discovered'):
        for r in record.get('po_receipt_tracking',{}).values():
            r['eligible']=False
        discover(request,record)
        session['receipt_discovered']=True
    seen=session.setdefault('po_checked',[])
    if len(seen)>=20:
        return False
    for key,r in sorted(record.get('po_receipt_tracking',{}).items(),key=lambda pair:pair[1].get('checked','')):
        if r.get('eligible') and r['scope']==directory.company_scope(record) and key not in seen:
            seen.append(key)
            r['request_id']=uuid4().hex
            session.update(stage='receipt_query_ready',receipt_key=key)
            return True
    return False


def transmit(record,session):
    row=record['po_receipt_tracking'][session['receipt_key']]
    stage=session['stage']
    msgs=ET.Element('QBXMLMsgsRq',onError='stopOnError')
    if stage=='receipt_query_ready':
        q=ET.SubElement(msgs,'PurchaseOrderQueryRq',requestID=row['request_id'])
        posting.add_text(q,'TxnID',row['txn'])
        posting.add_text(q,'IncludeLineItems','true')
        session['stage']='receipt_query_requested'
        row['checked']=directory.now()
    elif stage=='receipt_add_ready' and not row.get('issued'):
        q=ET.SubElement(msgs,'ItemReceiptAddRq',requestID=row['request_id'])
        rec=ET.SubElement(q,'ItemReceiptAdd')
        posting.add_text(ET.SubElement(rec,'VendorRef'),'ListID',row['party'])
        posting.add_text(rec,'LinkToTxnID',row['txn'])
        row.update(issued=True,status='Awaiting item receipt confirmation')
        session['stage']='receipt_add_requested'
    else:
        return ''
    return posting.wrap(msgs)


def consume(request,record,session,xml,error):
    from app.services.pds_qbwc import _parse_xml
    row=record['po_receipt_tracking'][session['receipt_key']]
    adding=session['stage']=='receipt_add_requested'
    try:
        if error:
            raise ValueError('Connector error')
        body=_parse_xml(xml).find('QBXMLMsgsRs')
        typ='ItemReceipt' if adding else 'PurchaseOrder'
        if body is None or len(body)!=1:
            raise ValueError('Missing response')
        rs=body[0]
        if (rs.tag!=typ+('AddRs' if adding else 'QueryRs') or rs.get('requestID')!=row['request_id']
                or rs.get('statusCode')!='0' or rs.get('statusSeverity','').lower()!='info' or len(rs)!=1):
            raise ValueError('Unconfirmed response')
        ret=rs.find(typ+'Ret')
        if ret is None or ret.findtext('VendorRef/ListID')!=row['party'] or not ret.findtext('TxnID'):
            raise ValueError('Unconfirmed vendor')
        if adding:
            row.update(status='Item receipt created',item_receipt_id=ret.findtext('TxnID'))
        else:
            if ret.findtext('TxnID')!=row['txn'] or ret.findtext('RefNumber')!=row['reference']:
                raise ValueError('PO identity changed')
            lines=ret.findall('PurchaseOrderLineRet')
            fully=ret.findtext('IsFullyReceived')=='true'
            closed=ret.findtext('IsManuallyClosed')=='true' or any(l.findtext('IsManuallyClosed')=='true' for l in lines)
            partial=any(Decimal(l.findtext('ReceivedQuantity') or '0')>0 for l in lines)
            row['status']=('Received' if fully else 'Closed in Desktop' if closed else 'Partially received' if partial
                           else 'Check item receipt' if row.get('issued') else 'Open')
            if (not fully and not closed and not row.get('issued') and row.get('local','').casefold()=='received'
                    and record.get('receipt_post_scope')==row['scope'] and lines and not ret.findall('PurchaseOrderLineGroupRet')):
                # Revalidate the local order immediately before proposing a linked receipt.
                ref=numbering._references(request).get('supplier_po:'+row['number'],{})
                po=next((p for p in orders._source(request) if p.get('po_number')==row['number']),{})
                if (po.get('status','').casefold()=='received' and ref.get('source_hash')==numbers.source_hash('supplier_po',po)
                        and ref.get('quickbooks_company_id')==row['scope'] and ref.get('quickbooks_record_id')==row['txn']):
                    session['stage']='receipt_add_ready'
                    return '90'
    except (ValueError,TypeError,ET.ParseError,InvalidOperation):
        row['status']='Check item receipt' if row.get('issued') else 'Review Desktop response'
    session['stage']='verified'
    return '100'
