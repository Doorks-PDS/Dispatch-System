"""Read-only Data Center tools for the PDS conversation workflow."""
import calendar
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
import re

from fastapi import HTTPException
from app.services.pds_roles import can_view_prices
from app.services import pds_address_tax, pds_document_activity, pds_employee_work, pds_tax_report
from app.services.pds_sick_leave import office_today


def intent(message):
    s = message.lower()
    if not re.search(r"\b(?:how many|who|did .* send)\b",s) and re.search(r"\b(?:send|email|create|save|apply|change|set|edit|make|draft)\b", s):
        return ""
    if re.search(r"\b(?:sales tax|taxable sales|tax (?:on|by|collected|invoiced)|tax did we|tax do we)\b", s):
        amount = re.search(r"\$\s*\d|\b\d[\d,]*(?:\.\d+)?\s+dollars?\b", s)
        rate_question = re.search(r"\b(?:calculate (?:the )?sales tax|(?:the )?sales tax at -?\d+(?:\.\d+)?\s*(?:%|percent|per cent))", s)
        return "tax_calculation" if amount or rate_question else "sales_tax"
    if re.search(r"employee activity|staff activity|employee bonus|who (?:sent|prepared|completed|uploaded)|how many .*(?:estimates|invoices|purchase orders|forms|slips|receipts).*(?:send|sent|prepare|upload|finish|complete|did)|(?:estimates|invoices) .*by employee", s):
        return "employee_activity"
    return ""


def period_for(text):
    text = text.lower()
    today = office_today()
    day_values = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text)
    if day_values:
        if len(day_values) > 2:
            raise ValueError
        period = dict(period="range", start=day_values[0], end=day_values[-1])
        pds_tax_report.bounds(**period)
        return period
    if re.search(r"all[- ]time|all history|ever(ything)?\b", text):
        return dict(period="all")
    if "year to date" in text or "ytd" in text:
        return dict(period="range", start=f"{today.year}-01-01", end=today.isoformat())
    if "last month" in text:
        return dict(period="month", month=(today.replace(day=1)-timedelta(days=1)).strftime("%Y-%m"))
    if m := re.search(r"\b(\d{4}-\d{2})\b", text):
        return dict(period="month", month=m[1])
    if re.search(r"\b(?:from|between|through|quarter|weeks?|yesterday|today)\b", text):
        if text.endswith("today") and not re.search(r"\b(?:from|between|through)\b",text):
            return dict(period="range",start=today.isoformat(),end=today.isoformat())
        raise ValueError
    for index in range(1, 13):
        if m := re.search(r"\b(?:"+calendar.month_name[index].lower()+"|"+calendar.month_abbr[index].lower()+r")\.?\b(?:\s+(\d{4}))?", text):
            return dict(period="month", month=f"{int(m[1] or today.year):04d}-{index:02d}")
    if m := re.search(r"\b(20\d\d)\b", text):
        return dict(period="year", year=m[1])
    if re.search(r"\b(?:this|last|previous|current) year\b", text):
        return dict(period="year", year=str(today.year - bool(re.search(r"last|previous",text))))
    return dict(period="month", month=today.strftime("%Y-%m"))


def calculate(request, text):
    if not request.state.auth_user or request.session.get("active_platform") != "pds" or not can_view_prices(request):
        raise HTTPException(403, "PDS office access required for tax calculations.")
    amount = re.search(r"\$\s*([\d,]+(?:\.\d{1,2})?)\b|\b([\d,]+(?:\.\d{1,2})?)\s+dollars?\b", text, re.I)
    rates = re.findall(r"(?<![\d.])(-?\d+(?:\.\d+)?)\s*(?:%|percent\b|per cent\b)",text,re.I)
    if not amount or len(re.findall(r"\$\s*\d|\bdollars?\b",text,re.I)) != 1:
        return "Give me one taxable subtotal and either the full jobsite address or the rate."
    if len(rates) > 1:
        return "Give me one tax rate for this calculation."
    subtotal = Decimal((amount[1] or amount[2]).replace(",",""))
    if rates:
        percent = Decimal(rates[0])
        if not 0 <= percent <= 15:
            return "Check the tax percentage and try again."
        source = "the rate you supplied"
    else:
        address = re.search(r"\b(?:at|for|near|address(?: is)?|jobsite(?: is)?)\s*[:,]?\s*(\d+\s+[^$%]+?\b(?:California|CA)(?:[ ,]+\d{5}(?:-\d{4})?)?)\b",text,re.I)
        if not address:
            return "Give me the full California jobsite street, city and ZIP, or the tax rate."
        result = pds_address_tax.lookup(address[1])
        if "percent" not in result:
            return result["message"]
        percent = Decimal(str(result["percent"]))
        source = "today’s CDTFA lookup for "+result["address"]
    tax = (subtotal*percent/100).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
    return f"On a taxable subtotal of ${subtotal:,.2f}, {percent:g}% gives ${tax:,.2f} sales tax and ${subtotal+tax:,.2f} including tax. Based on {source}."


def answer(request, kind, message, task=None):
    if kind != "employee_activity" and not can_view_prices(request):
        raise HTTPException(403, "PDS office access required for tax information.")
    target = "employee_activity" if kind=="employee_activity" else "sales_tax"
    link = {"target":target,"label":"Open "+("Employee Activity" if target=="employee_activity" else "Sales Tax")}
    number = re.search(r"\b(?:JS|RE)\d+\b", message, re.I) if kind == "sales_tax" else None
    if kind == "tax_calculation":
        if task is None:
            return calculate(request,message), []
        fields = task["fields"]
        if task.get("wait") == "tax_rate" and fields.get("tax_question") and not re.search(r"\$|\bdollars?\b",message,re.I):
            message = fields["tax_question"]+" at "+message
        result = calculate(request,message)
        if result.startswith("Give me the full California") or result.startswith(("Check the tax percentage","Give me one tax rate")):
            subtotal = re.search(r"\$\s*[\d,]+(?:\.\d{1,2})?|\b[\d,]+(?:\.\d{1,2})?\s+dollars?\b",message,re.I)
            if subtotal:
                fields["tax_question"]="sales tax on "+subtotal[0]
            task["wait"]="tax_rate"
        else:
            task.pop("wait",None)
        return result, []
    try:
        fields = task["fields"] if task is not None else {}
        followup = kind == "employee_activity" and task and task.get("wait") == "employee"
        period = fields["period"] if followup else period_for(message)
        if number and not re.search(r"\b(?:month|year|from|between|20\d\d)\b",message,re.I):
            period = {"period":"all"}
        pds_tax_report.bounds(**period)
    except (ValueError, HTTPException):
        return "Give me a month, year, all time, or two dates like 2026-11-01 through 2026-12-01.", [link]
    link["period"] = period
    if kind == "employee_activity" and request.state.auth_role in {"tech", "lead", "hybrid"}:
        from app.services.pds_field_activity import report
        if period["period"] != "month":
            return "Which month should I pull for your activity?", [link]
        data = report(request, period["month"])
        return (f"Your activity for {data['month']}: {data['visits']} assigned visits, "
                f"{data['jobs']} jobs entered, {data['forms']} forms recorded and {data['documents']} documents prepared."), [link]
    if kind == "employee_activity":
        if period["period"] != "month":
            return "Employee Activity uses a monthly bonus period. Which month should I pull?", [link]
        data = pds_employee_work.report(request, period["month"])
        employees = defaultdict(Counter)
        for row in data["items"]:
            employees[row["employee"]][row["kind"] if row["sent"] else "saved"] += 1
        for row in data.get("purchase_orders", []):
            employees[row["employee"]]["po"] += 1
        for row in data["supporting"]:
            employees[row["employee"]]["other"] += 1
        staff = pds_document_activity._records(pds_document_activity._configured_path(
            request,"users_store","path","users.json"),"Employee identities","items")
        known = {str(u.get("name") or "").strip() for u in staff} | set(employees)
        names = sorted(n for n in known if n)
        def mentioned(name):
            return re.search(r"\b"+re.escape(name)+r"\b", message, re.I)
        from app.services.moses_visit_tasks import crew_member
        subject = re.search(r"\bdid\s+([\w’' -]+?)\s+(?:send|prepare|complete|upload)\b",message,re.I)
        query = message.strip(" .!?") if followup else (subject[1] if subject else "")
        selected = [n for n in names if mentioned(n)]
        if query and query.casefold() not in {"we", "they", "staff", "everyone"}:
            selected = [p["name"] for p in crew_member(query, [{"name":n} for n in names])]
            if len(selected) != 1:
                if task is not None:
                    fields.setdefault("question",message)
                    fields["period"] = period
                    task["wait"] = "employee"
                return ("Which employee did you mean? "+", ".join(selected)+"." if selected else
                        "Which saved employee should I look up?"), [link]
        elif not selected:
            selected = [n for n in names if mentioned(n.split()[0])]
        question = fields.get("question",message) if followup else message
        if task is not None:
            task.pop("wait",None)
        if re.search(r"\bapproved\b",question,re.I) and re.search(r"\bestimates?\b",question,re.I):
            scope = [r for r in data["items"] if r["kind"]=="estimate" and
                     (not selected or r["employee"] in selected)]
            sent = [r for r in scope if r["sent"]]
            approved = [r for r in sent if r["approved"] is True]
            who = " and ".join(selected) or "PDS"
            nums = ", ".join(row["number"] for row in approved[:12])
            label = date.fromisoformat(period["month"]+"-01").strftime("%B %Y")
            return (f"{who} sent {len(sent)} estimate(s) in {label}. "
                    f"{len(approved)} of those are currently approved." + (" " + nums if nums else "")), [link]
        lines = [period["month"]+" · Employee Activity"]
        for name in sorted(selected or employees, key=lambda n:-(employees[n]["estimate"]+employees[n]["invoice"]))[:12]:
            c = employees[name]
            lines.append(f"{name} · {c['estimate']} estimates sent, {c['invoice']} invoices sent, {c['po']} purchase orders, {c['other']} supporting records")
        return "\n".join(lines if selected or employees else lines+["No recorded activity."]), [link]
    try:
        data = pds_tax_report.report(request, **period)
    except HTTPException as exc:
        if exc.status_code==403 and "pin" in str(exc.detail).lower():
            return "Open Sales Tax and unlock it with the office report PIN to see the figures.", [link]
        raise
    def money(value):
        return f"${Decimal(value):,.2f}"
    if number:
        rows = [r for r in data["rows"] if r["number"] == number[0].upper() and r["kind"] != "Payment"]
        if not rows:
            return f"No matching {number[0].upper()} document in the selected period.", [link]
        row = rows[0]
        value = next((row[k] for k in ("invoice_tax","saved_invoice_tax","estimate_tax") if k in row), None)
        amount = money(value)+" tax at "+row["rate"]+"%" if value is not None else row["status"]
        return f"{row['number']} · {row['kind']} · {row['customer']} · {row['city']} · {amount}.", [link]
    if re.search(r"needs? review|missing|unallocated|unmatched",message,re.I):
        review = [r for r in data["rows"] if r.get("status") or r["city"]=="Jobsite needs review"]
        entries = [f"{r['number'] or 'Payment'} · {r['status'] or r['city']}" for r in review[:8]]
        return "\n".join([f"{len(review)} tax report records to review."]+entries), [link]
    city_clause = re.search(r"\b(?:in|for)\s+([A-Za-z][A-Za-z .'-]*?)(?=\s+(?:this|last|from|between|for|in|during|all)\b|[?!.,]|$)",message,re.I)
    city = city_clause[1].strip() if city_clause else ""
    named = [c for c in data["cities"] if re.search(r"\b"+re.escape(c["city"])+r"\b", message,re.I)]
    if city and not named and not re.search(r"this|last|year|month|all time|the |each city|every city",city,re.I) and not any(m.lower() in city.lower() for m in calendar.month_name if m):
        return f"No matching jobsite city named {city} in this period. Open Sales Tax for the full breakdown.", [link]
    chosen = named or data["cities"]
    total = lambda key: sum((Decimal(row[key]) for row in chosen), Decimal(0))
    label = (data["start"]+" through "+data["end"]) if data["start"] else "All time"
    lines=[label+" · "+(named[0]["city"] if named else "PDS"),"Issued invoice tax "+money(total("invoice_tax"))+" on "+money(total("taxable"))+" of taxable sales."]
    if data["payments_visible"]:
        lines.append("Recorded payments "+money(total("payments"))+" · estimated tax share "+money(total("payment_tax_share"))+".")
    if re.search(r"estimate|forecast",message,re.I):
        lines.append("Estimated tax on quotes "+money(total("estimate_tax"))+".")
    if re.search(r"by city|cities|breakdown|by location",message,re.I):
        lines.extend(c["city"]+" · "+(c["rate"]+"% · " if c["rate"] else "")+money(c["invoice_tax"]) for c in chosen[:10])
    if data["review_count"]:
        lines.append(f"{data['review_count']} records in the full period need review.")
    return "\n".join(lines),[link]
