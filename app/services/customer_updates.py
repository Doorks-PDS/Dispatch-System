"""Review one proposed change to future customer defaults. No sends or accounting writes."""
from contextlib import ExitStack
from email.utils import getaddresses
from hashlib import sha256
from hmac import compare_digest
import json
import re

from fastapi import HTTPException

from app.services import customer_request_parse, pds_inquiry_reading, pds_billing_replies
from app.services.file_transaction import file_transaction

PUBLIC_MAIL = set("gmail.com googlemail.com yahoo.com outlook.com hotmail.com live.com icloud.com msn.com aol.com me.com proton.me protonmail.com comcast.net sbcglobal.net".split())
LABEL = dict(billing_address="Default bill-to address", invoice_email="Invoice email", payment_terms="Payment terms")


def addresses(value):
    return [email.casefold() for name,email in getaddresses([str(value or "").replace(";", ",")])
            if pds_billing_replies.ADDRESS.fullmatch(email)]


def _review(req, platform, ident, token=None):
    from app.routers import pds_moses_center as center, workspaces
    from app.services import sdc_mail_intake as atlas
    from app.routers.platform_layout import guard
    guard(req,platform,True)
    actor = req.state.auth_user
    if not actor.get("id") or actor.get("role","office_admin") != "office_admin":
        raise HTTPException(403,"Office Admin access required.")
    if platform == "pds":
        center.admin(req)
    else:
        workspaces.guard(req,"sdc","customers")
    with ExitStack() as stack:
        db = stack.enter_context((center if platform=="pds" else atlas).database(req))
        if token is not None:
            db.execute("BEGIN IMMEDIATE")
        if platform=="pds":
            hit=db.execute("SELECT data, source FROM cases WHERE id=?", (ident,)).fetchone()
            if not hit:
                raise HTTPException(404,"Message unavailable.")
            if str(hit[1]).startswith("manual-"):
                return {}
            row=json.loads(hit[0])
            if row.get("moses_cc") or row.get("mail_signal"):
                return {}
            if row.get("kind") not in {"Invoice correspondence","Question","Payment inquiry","Invoice receipt confirmation"} or row.get("channel","Email")!="Email":
                return {}
        else:
            row=atlas.ticket(db,ident)
            if row["kind"]!="Inquiry" or row["fields"].get("reply_example") or row["fields"].get("mail_signal"):
                return {}
        if row.get("state")!="Review" or row.get("inbox_folder") in {"Trash","Spam","Reviewed"}:
            return {}
        if any(change.get("action") not in {"Draft reply","Save review"} for change in row.get("history",[])):
            return {}
        if row.get("reply_owner") and str(row["reply_owner"])!=str(actor["id"]):
            return {}
        if platform=="sdc" and row.get("reply",{}).get("status") in {"Accepted","Sending","Check delivery"}:
            return {}
        if platform=="pds" and row.get("reply_id"):
            from app.services import pds_business_mail
            if pds_business_mail.load(req,row["reply_id"]).get("status")!="draft":
                return {}
        subject,body,sender=(row.get(k) or "" for k in ("subject","body","sender"))
        origin,_,_=pds_inquiry_reading.forward(subject,body,sender)
        if origin or row.get("forwarded_by"):
            trusted = row.get("mail_trust")=="office" if platform=="pds" else row["fields"].get("office_forward") is True
            if not trusted or not origin.get("original_sender"):
                return {}
            intent=customer_request_parse.forwarded(subject,body,sender)
        else:
            intent=customer_request_parse.parse(subject,body)
        if not intent:
            return {}
        field=intent["field"]
        value=intent["value"]
        def hold(reason):
            return dict(reason=reason,label=LABEL[field],value=value)
        mail=addresses(origin.get("original_sender") or sender)
        if len(mail)!=1 or (row.get("original_sender") and addresses(row["original_sender"])!=mail):
            return hold("Verify the original sender with the customer.")
        address=mail[0]
        if value=="sender":
            value=address
        if field=="payment_terms" and int(value.split()[1])>120:
            return hold("Review the requested credit period with the office.")
        if platform=="pds":
            crm=req.app.state.crm_store
            stack.enter_context(file_transaction(crm.customers_path))
            stack.enter_context(file_transaction(crm.contacts_path))
            customers=crm._load_items(crm.customers_path)
            contacts=crm._load_items(crm.contacts_path)
        else:
            path=workspaces.location(req,"sdc","customers")
            stack.enter_context(workspaces._lock)
            stack.enter_context(file_transaction(path))
            customers=workspaces.load(path)
            contacts=[]
        def inactive(record):
            return (record.get("active") is False or record.get("archived") or record.get("inactive")
                    or record.get("deleted_at") or record.get("archived_at")
                    or str(record.get("status","")).lower() in ("inactive","archived","deleted"))
        def matches_email(record,email):
            return any(email in addresses(record.get(k)) for k in ("email","customer_email","contact_email","invoice_email"))
        done=None
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='customer_decisions'").fetchone():
            done=db.execute("SELECT customer, field, new_value FROM customer_decisions WHERE message=?", (ident,)).fetchone()
        linked=[c for c in contacts if address in addresses(c.get("email"))]
        contact_ids={str(c.get("customer_id") or "") for c in linked}
        if done:
            # Changing the AP mailbox can remove the only link to the original sender.
            matches=[c for c in customers if str(c.get("id"))==done[0]]
        else:
            matches=[c for c in customers if str(c.get("id") or "") in contact_ids or matches_email(c,address)]
        if len(matches)!=1 or not matches[0].get("id") or "" in contact_ids:
            return hold("The sender must match one saved customer. Check the directory before making a change.")
        customer=matches[0]
        cid=str(customer["id"])
        if (inactive(customer) or any(inactive(c) for c in linked) or
                sum(str(c.get("id"))==cid for c in customers)!=1 or contact_ids-{cid}):
            return hold("Check the customer and contact records before updating billing.")
        old=str(customer.get(field) or "").strip()
        name=customer.get("company_name") or customer.get("name") or ""
        if not name:
            return hold("Check the customer name in the directory.")
        data=dict(label=LABEL[field],customer=name,current=old,value=value,sender=address,forwarded=bool(origin))
        if done:
            if tuple(done)!=(cid,field,value) or old.casefold()!=value.casefold():
                return hold("This request was previously handled and the record has since changed.")
            return _complete(data,field,platform)
        if field=="invoice_email":
            domain=address.rsplit("@",1)[1]
            prior=addresses(old)
            if (value.rsplit("@",1)[1]!=domain or domain in PUBLIC_MAIL
                    or (old and (len(prior)!=1 or prior[0].rsplit("@",1)[1]!=domain or ";" in old or "," in old))):
                return hold("Verify the billing address independently. Changing domains or replacing a distribution list needs manual review.")
            if (any(str(c.get("id"))!=cid and matches_email(c,value) for c in customers)
                    or any((str(c.get("customer_id"))!=cid or inactive(c)) and value in addresses(c.get("email")) for c in contacts)):
                return hold("This address matches another account or an inactive contact. Check the directory.")
        if old.casefold()==value.casefold():
            return hold("The saved customer already has this value.")
        if intent["previous"] and re.sub(r"[ -]","",old.casefold())!=intent["previous"].replace(" ","").casefold():
            return hold("The old terms in the email differ from the saved customer terms. Check the account.")
        if field=="payment_terms" and platform=="pds":
            pricing=req.app.state.pricing_store
            stack.enter_context(file_transaction(pricing.path))
            terms=pricing.load()["billing_terms"]
            data["add_term"]=value not in terms
        # The browser supplies no editable customer ID, target address, term or old value.
        signature=sha256(json.dumps([platform,actor["id"],ident,row.get("version"),subject,body,sender,cid,data],
                                    sort_keys=True).encode()).hexdigest()
        if token is None:
            return dict(data,token=signature)
        if not compare_digest(signature,token):
            raise HTTPException(409,"The request changed. Reopen the message to review it again.")
        db.execute("""CREATE TABLE IF NOT EXISTS customer_decisions (
            message TEXT PRIMARY KEY, customer TEXT, field TEXT, old_value TEXT, new_value TEXT,
            actor TEXT, approved_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
        db.execute("INSERT INTO customer_decisions(message,customer,field,old_value,new_value,actor) VALUES(?,?,?,?,?,?)",
                   (ident,cid,field,old,value,str(actor["id"])))
        if platform=="pds":
            if data.get("add_term"):
                pricing.save({"billing_terms":[*terms,value]},actor=actor.get("name") or str(actor["id"]))
            if field=="invoice_email":
                crm.confirm_billing_email(cid,old,value)
            else:
                crm.update_customer(cid,{field:value})
        else:
            customer[field]=value
            workspaces.save(path,customers)
        return _complete(data,field,platform)


def _complete(data,field,platform):
    value=data["value"]
    line=(f"We’ve updated your payment terms to {value} for future invoices." if field=="payment_terms" else
          f"We’ve updated the default invoice email on your account to {value}.")
    if field=="billing_address":
        line=f"We’ve updated the default bill-to address on your account to {value}. Your service address hasn’t changed."
    draft="Hello,\n\nThanks for letting us know. "+line
    if platform=="pds":
        from app.services.pds_mail_signature import signed_text
        draft=signed_text(draft+"\n\nMoses\nPriority Door Systems","invoice")
    return dict(data,applied=True,draft=draft)


def preview(req,platform,ident):
    return _review(req,platform,ident)


def approve(req,platform,ident,token):
    if not isinstance(token,str) or not re.fullmatch("[0-9a-f]{64}",token):
        raise HTTPException(422,"Review the current value first.")
    result=_review(req,platform,ident,token)
    if not result.get("applied"):
        raise HTTPException(409,"The request or record changed. Open a fresh review.")
    return result
