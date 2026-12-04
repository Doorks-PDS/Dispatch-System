"""Vendor-facing PDS order layout shared by email, downloads and quick print."""
import io
import json
from decimal import Decimal, InvalidOperation
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


def print_fields(item):
    raw = item.get("line_items") or []
    if isinstance(raw, str):
        raw = json.loads(raw) if raw.strip() else []
    lines = raw or [item]
    return dict(vendor_address=item.get("vendor_address"), prepared_by=item.get("created_by"),
                job=item.get("work_order_number") or item.get("work_order"), customer=item.get("customer"),
                sro=item.get("sro_number"), salesperson=item.get("salesperson"),
                codes=[r.get("item") or r.get("code") or r.get("item_type") for r in lines],
                units=[r.get("unit") or r.get("uom") for r in lines], tax=item.get("tax"), shipping=item.get("shipping"))


def render(snap):
    stream = io.BytesIO()
    doc = SimpleDocTemplate(stream, pagesize=letter, leftMargin=40, rightMargin=40, topMargin=38,
                            bottomMargin=40, title="Purchase Order " + snap["number"])
    dark = colors.HexColor("#213844")
    accent = colors.HexColor("#b5510d")
    pale = colors.HexColor("#eff3f4")
    ink = ParagraphStyle("body", fontName="Helvetica", fontSize=10, leading=14, textColor=dark)
    def text(value, *, bold=False, size=10, color=dark, align=0):
        style = ParagraphStyle("po", parent=ink, fontName="Helvetica-Bold" if bold else "Helvetica",
                               fontSize=size, leading=size+3, textColor=color, alignment=align, splitLongWords=True)
        return Paragraph(escape(str(value if value is not None else "")).replace("\n", "<br/>"), style)
    def number(value):
        try:
            amount = Decimal(str(value))
            return amount if amount.is_finite() else None
        except (TypeError, InvalidOperation):
            return None
    def cash(value):
        amount = number(value)
        return f"${amount:,.2f}" if amount is not None else "—"
    extra = snap.get("print_fields") or {}
    company_address = "836 W. Washington Ave.\nEscondido, CA 92025"
    po_number = snap.get("quickbooks_number") or snap["number"]
    story = [text("Priority Door Systems", bold=True, size=19),
             text(company_address+"\n760-233-5037  ·  www.prioritydoors.com"), Spacer(1,16),
             text("PURCHASE ORDER", bold=True, size=20, color=accent),
             text(("Doorks ref. " if snap.get("desktop_number_pending") else "") + po_number, bold=True, size=14)]
    for title, value in (("Order date",snap.get("date")),("Prepared by",extra.get("prepared_by")),
                         ("Doorks reference",snap["number"] if snap.get("quickbooks_number") and po_number!=snap["number"] else None)):
        if value:
            story.append(text(f"{title}   {value}"))
    ship = snap.get("ship_to") or "Priority Door Systems\n"+company_address
    columns = Table([[text("VENDOR",bold=True),text("SHIP TO",bold=True)],
                     [text("\n".join(filter(None,[snap.get("vendor"),extra.get("vendor_address")]))),text(ship)]],colWidths=[266,266])
    base = [('VALIGN',(0,0),(-1,-1),'TOP'),('LEFTPADDING',(0,0),(-1,-1),8),('BOTTOMPADDING',(0,0),(-1,-1),7)]
    columns.setStyle(TableStyle(base+[('BACKGROUND',(0,0),(-1,-1),pale)]))
    story.extend([Spacer(1,12),columns,Spacer(1,10)])
    refs = [f"{label}  {extra[key]}" for label,key in (("Customer","customer"),("Job","job"),("SRO","sro"),("Salesperson","salesperson")) if extra.get(key)]
    if refs:
        story.extend([text("   ·   ".join(refs)),Spacer(1,8)])
    cells = [[text(label, bold=True,color=colors.white,size=9) for label in ("Item","Description","Qty","U/M","Rate","Amount")]]
    subtotal = Decimal(0)
    for i,(description,quantity,rate) in enumerate(snap["lines"]):
        def field(key):
            values=extra.get(key) or []
            return values[i] if i<len(values) else ""
        qty, price = number(quantity), number(rate)
        amount = qty * price if qty is not None and price is not None else None
        if subtotal is not None:
            subtotal = subtotal + amount if amount is not None else None
        cells.append([text(field("codes"),size=9),text(description),text(quantity,align=2),text(field("units"),size=9),
                      text(cash(rate),align=2),text(cash(amount),align=2)])
    lines=Table(cells,colWidths=[80,219,39,40,70,84],repeatRows=1,splitInRow=1)
    lines.setStyle(TableStyle(base+[('BACKGROUND',(0,0),(-1,0),dark),('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.white,pale])]))
    story.extend([lines,Spacer(1,10)])
    for label,value in (("Subtotal",subtotal),("Tax",extra.get("tax")),("Shipping",extra.get("shipping")),("PO Total",snap["total"])):
        if value not in (None,""):
            story.append(text(f"{label}     {cash(value)}",bold=label=="PO Total",size=14 if label=="PO Total" else 10,align=2))
    def page(canvas, doc):
        canvas.setFont("Helvetica",8)
        canvas.drawRightString(572,22,f"{po_number}    ·    {doc.page}")
    doc.build(story,onFirstPage=page,onLaterPages=page)
    return stream.getvalue()
