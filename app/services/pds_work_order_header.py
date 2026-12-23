"""Optional exact work-order header on a *new* Desktop invoice.

Only a verified InvoiceAdd receipt can start this short-lived exchange. There
is no historical scan, retry queue, template edit, or permission to overwrite
a customer field. Failure of this step never changes the invoice receipt.
"""
import re
from xml.etree import ElementTree as ET

from app.services import pds_desktop_directory as directory, pds_desktop_numbers as numbers
from app.services import pds_quickbooks_bridge as qb

STANDARD = "Job number saved in the QuickBooks Other header. If the printed box is blank, show Other as Work Order # on the invoice template."
REVIEW = "Check Work Order # on the QuickBooks invoice. The job reference is also in the description."
CONFLICT = "Work Order # already has a different value in QuickBooks. It was left unchanged."
CONFIRMED = "Work Order # verified in QuickBooks."
LABEL = re.compile(r"work order(?: ?#| no\.?| number)", re.I)


def begin(post, session, row):
    if not post.get("check_work_header") or post["kind"] != "invoice":
        return False
    job = post["values"]["job"]
    if row.findtext("Other") != job:
        post["work_header"] = REVIEW
        return False
    post["work_header"] = STANDARD
    edit = row.findtext("EditSequence")
    if not edit or row.findtext("Memo") != "Doorks " + post["number"]:
        return False
    # Never resume this exchange under another login or for another document.
    session["work_header"] = dict(step="inspect", txn=post["txn"], edit=edit, job=job)
    session.update(stage="post_header_ready", sequence=session["sequence"]+1)
    return True


def _current(request, record, session):
    from app.services.pds_desktop_posting import journal
    data = qb._load(journal(request))
    h = session.get("work_header", {})
    post = data["items"].get(session.get("post_key"), {})
    if (h and post.get("id") == session.get("post_id") and post.get("check_work_header")
            and post.get("kind") == "invoice" and post.get("state") == "created"
            and post.get("scope") == directory.company_scope(record)
            and post.get("txn") == h["txn"] and post["values"]["job"] == h["job"]):
        return data, post, h
    session.pop("work_header", None)
    session["stage"] = "verified"
    return data, None, None


def transmit(request, record, session):
    from app.services.pds_desktop_posting import wrap, add_text, journal
    data, post, h = _current(request, record, session)
    if not post or session["stage"] != "post_header_ready":
        return ""
    seq = str(session["sequence"])
    body = ET.Element("QBXMLMsgsRq", onError="stopOnError")
    if h["step"] == "add":
        if post.get("header_issued") or not LABEL.fullmatch(h.get("name","")):
            session["stage"]="verified"
            session.pop("work_header",None)
            return ""
        # DataExtAdd, never Mod. A concurrent entry must not be replaced.
        rq = ET.SubElement(body,"DataExtAddRq", requestID=seq)
        ext = ET.SubElement(rq, "DataExtAdd")
        for key, value in (("OwnerID","0"), ("DataExtName",h["name"]), ("TxnDataExtType","Invoice"),
                           ("TxnID",h["txn"]), ("DataExtValue",h["job"])):
            add_text(ext,key,value)
        post.update(header_issued=True,work_header=REVIEW)
        qb._save(journal(request),data)
    else:
        rq = ET.SubElement(body,"InvoiceQueryRq",requestID=seq)
        add_text(rq, "TxnID", h["txn"])
        for field in ("TxnID","EditSequence","CustomerRef","TxnDate","RefNumber","Subtotal",
                      "SalesTaxTotal","CurrencyRef","Memo","Other","DataExtRet"):
            add_text(rq,"IncludeRetElement",field)
        add_text(rq,"OwnerID","0")
        if h["step"] == "inspect":
            fields = ET.SubElement(body,"DataExtDefQueryRq",requestID=seq+"-fields")
            add_text(fields,"OwnerID","0")
    session["stage"]="post_header_requested"
    return wrap(body)


def _ok(rs, tag, request_id):
    return (rs.tag==tag+"Rs" and rs.get("requestID")==request_id and rs.get("statusCode")=="0"
            and rs.get("statusSeverity","").lower()=="info")


def _review(body, post, h, seq):
    if h["step"] == "add":
        if len(body) == 1 and _ok(body[0],"DataExtAdd",seq):
            h["step"] = "verify"
            return None
        return REVIEW
    first = h["step"]=="inspect"
    if len(body)!=(2 if first else 1) or not _ok(body[0],"InvoiceQuery",seq) or len(body[0])!=1:
        return REVIEW
    row = body[0][0]
    if (row.tag!="InvoiceRet" or row.findtext("TxnID")!=h["txn"]
            or row.findtext("Memo")!="Doorks "+post["number"] or row.findtext("Other")!=h["job"]
            or not numbers.transaction_matches(row,dict(post["check"],reference=post["reference"]),"Invoice","CustomerRef")
            or (first and row.findtext("EditSequence")!=h["edit"])):
        return REVIEW
    if first:
        fields=body[1]
        if not _ok(fields,"DataExtDefQuery",seq+"-fields"):
            return STANDARD
        candidates=[f for f in fields if f.tag=="DataExtDefRet" and f.findtext("OwnerID")=="0"
                    and LABEL.fullmatch(f.findtext("DataExtName",""))]
        if not candidates:
            return STANDARD
        if len(candidates)!=1:
            return REVIEW
        field=candidates[0]
        targets=set(e.text for e in field.findall("AssignToObject"))
        if (not {"Customer","Invoice"}<=targets or "Item" in targets
                or field.findtext("DataExtType")!="STR255TYPE"
                or field.findtext("IsActive","true").lower()!="true"
                or field.findtext("DataExtFormatString", "").strip().casefold() not in ("", "any text")):
            return REVIEW
        h["name"]=field.findtext("DataExtName")
    seen=[v for v in row.findall("DataExtRet") if LABEL.fullmatch(v.findtext("DataExtName",""))]
    if seen:
        if len(seen)!=1 or seen[0].findtext("DataExtName")!=h["name"] or seen[0].findtext("OwnerID","0")!="0":
            return REVIEW
        value=seen[0].findtext("DataExtValue","")
        if value:
            return CONFIRMED if value==h["job"] else (CONFLICT if first else REVIEW)
    if not first:
        return REVIEW
    h["step"]="add"
    return None


def consume(request,record,session,response,hresult):
    from app.services import pds_qbwc as desktop
    from app.services.pds_desktop_posting import journal
    data,post,h=_current(request,record,session)
    if not post:
        return "100"
    outcome=REVIEW
    try:
        root=desktop._parse_xml(response) if not hresult and response else None
        if root is not None and root.tag=="QBXML" and len(root)==1 and root[0].tag=="QBXMLMsgsRs":
            outcome=_review(root[0],post,h,str(session["sequence"]))
    except (ET.ParseError,ValueError,ArithmeticError):
        outcome=REVIEW
    if outcome is None:
        session.update(stage="post_header_ready",sequence=session["sequence"]+1)
        return "97"
    post["work_header"]=outcome
    qb._save(journal(request),data)
    session.pop("work_header",None)
    session["stage"]="verified"
    return "100"
