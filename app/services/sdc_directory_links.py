"""Resolve SDC directory relationships by saved ID or a unique legacy label."""
from fastapi import HTTPException
from app.routers import workspaces as ws


def links(request,kind,record_id):
    if kind not in {"customers","vendors","products"}:
        raise HTTPException(404,"Unknown SDC directory")
    ws.guard(request,"sdc",kind)
    with ws._lock:
        profiles=ws.load(ws.location(request,"sdc",kind))
        profile=next((r for r in profiles if r.get("id")==record_id),None)
        if profile is None:
            raise HTTPException(404,"Record unavailable")
        name_fields={"customers":("name","company","customer"),"vendors":("name","company","vendor"),"products":("name","sku")}[kind]
        ids={"customers":("customer_id",),"vendors":("vendor_id","supplier_id"),"products":("product_id",)}[kind]
        labels={"customers":("customer","customer_name"),"vendors":("vendor","supplier"),"products":("item","sku","part_number")}[kind]
        collections={"customers":("orders","estimates_invoices","receivables"),"vendors":("purchase_orders","expenses"),"products":("orders","inventory")}[kind]
        def keys(row,fields):
            return {str(row[f]).strip().casefold() for f in fields if row.get(f) and str(row[f]).strip()}
        other_names=set().union(*(keys(p,name_fields) for p in profiles if p.get("id")!=record_id))
        unique_names=keys(profile,name_fields)-other_names
        result=[]
        for collection in collections:
            for row in ws.load(ws.location(request,"sdc",collection)):
                refs={str(row[f]) for f in ids if row.get(f)}
                if not row.get("id") or (refs!={record_id} if refs else not unique_names.intersection(keys(row,labels))):
                    continue
                label=next((str(row[f]) for f in ("document_number","po_number","ref","item","invoice_number","part_number","description","vendor","customer") if row.get(f)),str(row["id"])[:8])
                result.append(dict(collection=collection,id=row["id"],label=label,status=row.get("status") or "",
                                   type=row.get("document_type") or "",order_id=row.get("source_order_id") or ""))
        return {"items":result}
