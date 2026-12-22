"""Build revision-bound, editable admin proposals. Chat requests never publish."""
import re
from app.routers.platform_layout import PAGES
from app.services import workspace_revisions as versions, pds_operations_settings as operations

RULES={
 "buffer_minutes":("scheduling","Travel and overrun",r"travel|drive|buffer|overrun"),
 "short_stops":("scheduling","Short-stop limit",r"short stops?|minor jobs?"),
 "regular_stops":("scheduling","Regular-stop limit",r"regular (?:stops?|jobs?)|jobs? per day"),
 "flex_count":("scheduling","Flexible stops",r"flex(?:ible)? stops?|emergency (?:slots?|stops?)"),
 "group_locations":("scheduling","Group nearby stops",r"group (?:nearby|locations?|stops)|grouping by (?:location|city)|location grouping"),
 "large_first":("scheduling","Larger jobs first",r"(?:large|big|bigger|larger) jobs? first"),
 "release_received_jobs":("accounting","Return received jobs to Dispatch",r"dispatch after receiving|release received jobs"),
 "link_slip_tracking":("receipts","Match packing slips by tracking number",r"packing slips?.{1,30}tracking"),
 "link_receipt_po":("accounting","Link receipts to purchase orders",r"(?:link|match) (?:receipts?|paperwork) to (?:purchase orders?|pos?)"),
 "offer_po_send":("accounting","Offer PO delivery on approval",r"(?:purchase order|po) (?:delivery|send\w*) (?:on|with) approval"),
}


def answer(platform, nav, title, rows):
    return dict(workspace=platform,read_only=True,answer=title,navigation=[nav],editor_preview=rows[:30])


def settings_search(platform, message):
    """Open the local settings index. Searching never changes saved values."""
    words = " ".join(message.split()).strip(" .?!")
    match = re.fullmatch(
        r"(?:please )?(?:(?:find|search|look up|show)(?: me)?(?: the)? settings?(?: for| about| matching)?"
        r"|(?:where|how) (?:do|can) I (?:find|change|edit|adjust)(?: the)? (.{1,80}?) settings?)"
        r"(?: (.{1,80}))?", words, re.I)
    if not match:
        return
    query = (match[1] or match[2] or "").strip(' "“”')
    query = re.sub(r'^(?:the|my|our)\s+', '', query, flags=re.I)
    return answer(platform, dict(target="settings_search", label="Find a setting", query=query),
                  "Search this workspace’s settings. Open a result to review it before saving.",
                  [query] if query else ["Try morning, greeting, or layout."])


def handle(req,payload):
    platform=req.session.get("active_platform")
    if (platform not in PAGES or getattr(req.state,"auth_role",None)!="office_admin"
            or not getattr(req.state,"auth_user",None) or not getattr(req.app.state,"data_dir",None)):
        return
    msg=payload.message.strip()
    if len(msg)>1800 or getattr(getattr(payload,"task_context",None),"attachment_id",""):
        return
    from app.services import workspace_tabs
    if tabs := workspace_tabs.propose(req,platform,msg,getattr(payload,"history",None)):
        return tabs
    if platform=='sdc' and getattr(payload,'saved_thread',None):
        from app.services.jesus_business_design import CREATIVE
        if CREATIVE.match(msg):
            # Public site concepts are private planning requests, not new workspace pages.
            return
    lower=msg.casefold()
    if result := settings_search(platform, msg):
        return result
    from app.services import office_preferences
    if preview := office_preferences.propose(req,platform,msg,getattr(payload,"history",None)):
        return preview
    if platform=="pds":
        from app.services.pds_profile_chat import propose
        profile=propose(req,msg)
        if profile:return profile
        categories=re.fullmatch(r"(?:please )?(?:add|create) (?:an? |new )?(?:receipt |expense )category (?:named |called )?(.{1,100})[.!]?",msg,re.I)
        if categories:
            name=categories[1].strip(" .!'\"")
            if name:
                return answer(platform,dict(target="expense_categories",label="Review expense category",proposal={"name":name}),
                              "Review the category for future receipts.",[name])
    change=re.search(r"\b(set|change|raise|lower|use|allow|enable|disable|turn|toggle|increase|reduce|make|limit)\b",lower)
    restore=re.search(r"\b(?:restore|revert)\b.{0,75}?\b(?:version|revision)\s*#?(\d+)\b",lower)
    if platform=="pds" and (change or restore):
        billing={"trip":("Trip charge",r"trip (?:charge|fee|rate)"),"fuel":("Fuel surcharge",r"fuel (?:charge|fee|surcharge)"),"crew_labor":("Crew labor",r"crew (?:labor|rate)"),"labor":("Single technician labor",r"single (?:tech(?:nician)? |hourly )?(?:labor|rate)"),"tax":("Sales tax",r"sales tax(?: rate)?")}
        matches=[(k,label) for k,(label,pattern) in billing.items() if re.search(r"\b(?:"+pattern+r")\b",lower)]
        money=re.findall(r"(?<![\w.,-])-?\d+(?:\.\d{1,2})?(?![\w.,-])",lower)
        store=getattr(req.app.state,"pricing_store",None)
        if store and ((restore and re.search(r"\b(?:billing|pricing|freight)\b",lower)) or (len(matches)==1 and len(money)==1)):
            history=store.versions()
            current=history[-1]
            nav=dict(target="billing_settings",label="Review billing settings",proposal={"revision":current["revision"]})
            if restore:
                number=int(restore[1]);prior=next((r for r in history if r["revision"]==number),None)
                if prior:
                    nav["proposal"]["restore"]=number
                    return answer(platform,nav,f"Review billing settings from version {number}.",["Billing rates, terms, sales tax and estimate reminders"])
            elif re.search(r"\b(?:to|at)\s*\$?\d",lower):
                key,label=matches[0];value=float(money[0])
                if 0<=value<=(100 if key=="tax" else 999999):
                    nav["proposal"].update(key=key,value=value)
                    return answer(platform,nav,"Review the proposed billing rate.",[f"{label} · {current['values'][key]:g} → {value:g}"])
    if platform=="pds" and restore and re.search(r"\b(?:settings|rules)\b",lower):
        current=operations.read(req);number=int(restore[1])
        previous=versions.at(req,"operations",number,operations.Rules().model_dump())
        changes=[f"{RULES[k][1]} · {current['rules'][k]} → {v}" for k,v in previous.items() if k in RULES and current["rules"][k]!=v]
        return answer(platform,dict(target="accounting_rules" if "accounting" in lower else "crew_rules",label="Review rule history",proposal={"revision":current["revision"],"restore":number}),
                      f"Review restoring all operating rules to version {number}.",changes or ["Same effective rules"])
    if platform=="pds" and change:
        for key,(kind,label,pattern) in RULES.items():
            if not re.search(r"\b(?:"+pattern+r")\b",lower):
                continue
            current=operations.read(req)
            old=current["rules"][key]
            if type(old) is bool:
                if re.search(r"\b(off|disable|false)\b",lower):new=False
                elif re.search(r"\b(on|enable|true)\b",lower):new=True
                else:continue
            else:
                nums=re.findall(r"(?<![\w.-])-?\d+(?![\w.-])",lower)
                if len(nums)!=1:continue
                new=int(nums[0])
            return answer(platform,dict(target="receipt_rules" if kind=="receipts" else "accounting_rules" if kind=="accounting" else "crew_rules",label="Review scheduling rules" if kind=="scheduling" else "Review accounting rules",
                proposal={"revision":current["revision"],"key":key,"value":new}),"Review the proposed setting.",[f"{label} · {old} → {new}"])
    if re.search(r"\b(?:open|show|edit|change|review|find)\b",lower) and re.search(r"\b(?:business|accounting) settings\b",lower) and not re.search(r"\b(?:layout|platform editor|hide|rename|move)\b",lower):
        area="accounting" if "accounting settings" in lower else "business"
        return answer(platform,dict(target="settings_home",area=area,label="Open "+area+" settings"),"Choose the setting to review.",["Scheduling rules","Document assignments","Platform Editor"] if platform=="pds" and area=="business" else ["Purchasing & receipts","Expense categories","Platform Editor"] if platform=="pds" else ["Accounting Hub","Platform Editor"] if area=="accounting" else ["Assistant settings","Platform Editor","Accounting Hub"])
    layout_word=re.search(r"\b(layout|platform editor|hub|dashboard|workspace page|business page|sidebar|navigation|office flow|field flow|job flow|business development|page|board)\b",lower)
    # Atlas can open the Marketing Hub without proposing a layout change.
    if platform=="sdc" and re.search(r"\bmarketing hub\b",lower) and not re.search(
            r"\b(?:layout|platform editor|rename|reorder|move|hide)\b",lower):
        return
    if re.search(r"\b(?:business software|software for|business brief|development brief)\b",lower):
        return
    if re.search(r"\b(?:draft board|dispatch board|personal board|technical hub|quickbooks hub|billing board)\b",lower) and not re.search(r"\b(?:layout|rename|rearrange|platform editor)\b",lower):
        return
    if re.search(r"^(?:open|show)\b",lower) and not re.search(r"\b(?:layout|platform editor)\b",lower):
        return
    if re.search(r"\b(?:project|new client|repository|codex|not for|for atlas|for doorks)\b",lower) or (platform=="sdc" and "dashboard" in lower and not re.search(r"\b(?:layout|hub|module|called|named|with|using)\b",lower)):
        return
    if not layout_word and re.search(r"\b(?:copy|duplicate|replicate)\b",lower) and re.search(r"\b(?:as|called|named)\b",lower):
        layout_word=True
    if not layout_word or not re.search(r"\b(open|show|edit|preview|add|remove|move|put|hide|show|rename|compact|reorder|rearrange|create|build|copy|duplicate|replicate|restore|revert|reset|design|make)\b",lower):
        return
    pages={k:v for k,v in PAGES[platform].items() if k!=workspace_tabs.GROUP}
    version,layout=versions.current(req,"hub-layout",{})
    explicit=next((g for g in pages if g.casefold() in lower),None)
    if "workspace navigation" not in lower and (group_name:=next((g for g in ("Office Flow","Job Flow","Field Flow","Business Development") if g.casefold() in lower),None)):
        explicit=group_name if group_name in pages else explicit
    if re.search(r"\b(?:office flow|job flow|field flow|business development)\b.*\b(?:before|after|above|below)\b.*\b(?:office flow|job flow|field flow|business development)\b",lower):
        explicit="Workspace navigation"
    def mentions(k):
        return re.search(r"(?<!\w)"+re.escape(k.casefold())+r"(?!\w)",lower)
    def score(g):
        return sum(bool(mentions(k)) for k in pages[g])+sum(2 for b in layout.get(g,{}).get("boards",[]) if mentions(b["name"]))
    group=explicit or max(pages,key=score)
    membership=re.search(r"\b(add|remove)\s+(?:the\s+)?(.{1,100}?)\s+(to|from)\s+(.+)$",lower)
    if membership:
        # Match the destination itself. A shorter page name may occur in the module or another page.
        destination=membership[4].rstrip(" .!?")
        targets=[(section,b["name"]) for section in pages for b in layout.get(section,{}).get("boards",[])
                 if re.fullmatch(r'(?:the |my |our )?["“]?'+re.escape(b["name"].strip().casefold())+
                                 r'["”]?(?: (?:page|board|dashboard))?',destination)]
        if len(targets)==1:
            group=targets[0][0]
    nav=dict(target="platform_editor",label="Review in Platform Editor",group=group)
    if not (explicit or score(group) or platform=="sdc"):
        if re.search(r"\b(?:create|build|copy|duplicate|replicate)\b",lower):group="Estimates, invoices & orders";nav["group"]=group
    saved=layout.get(group,{})
    entries=[dict(c) for c in saved.get("cards",[])]
    entries.extend(dict(key=k,label="",hidden=False) for k in pages[group] if all(c["key"]!=k for c in entries))
    boards=[dict(b) for b in saved.get("boards",[])]
    draft=dict(cards=entries,boards=boards,density=saved.get("density","standard"))
    change_text=""
    restore=re.search(r"\b(?:version|revision)\s*#?(\d+)\b",lower)
    if restore and re.search(r"\b(?:restore|revert)\b",lower):
        target=int(restore[1])
        data=versions.at(req,"hub-layout",target,{})
        nav.update(restore=target,revision=version)
        return answer(platform,nav,f"Review restoring all hub layouts to version {target}.",list(data) or ["Original hub layouts"])
    source=next((b for b in boards if mentions(b["name"])),None)
    def position(card):
        hits=[m.start() for k in (card.get("label"),card["key"]) if k and (m:=mentions(k))]
        return min(hits) if hits else len(msg)+1
    selected=sorted((c for c in entries if position(c)<=len(msg)),key=position)
    create=re.search(r"\b(?:create|build|make|copy|duplicate|replicate|design)\b",lower)
    named=re.search(r"""["“]([^"”]{1,60})["”]|\b(?:called|named|as)\s+(.+?)(?=\s+(?:with|using|from|in the|containing)\b|[.!?]?$)""",msg,re.I)
    if membership:
        adding=membership[1]=="add"
        if len(targets)!=1 or membership[3]!=("to" if adding else "from"):
            return answer(platform,nav,"Choose the page in the Platform Editor.",[b["name"] for b in boards] or [group])
        source=next(b for b in boards if b["name"]==targets[0][1])
        module=re.sub(r"\s+(?:card|module|button)$","",membership[2]).strip(' "“”')
        available=entries if adding else source["cards"]
        matches=[card for card in available if module in (card["key"].casefold(),(card.get("label") or "").casefold())]
        if not module or len(matches)!=1:
            return answer(platform,nav,"Choose the module in the Platform Editor.",[c["key"] for c in available])
        card=matches[0]
        cards=[dict(c) for c in source["cards"]]
        if adding:
            existing=next((c for c in cards if c["key"]==card["key"]),None)
            if existing:existing["hidden"]=False
            else:cards.append({**card,"hidden":False})
        else:
            cards=[c for c in cards if c["key"]!=card["key"]]
        if not any(not c.get("hidden") for c in cards):
            return answer(platform,nav,"Keep one visible module on the page or remove the page in the editor.",[source["name"]])
        source["cards"]=cards
        nav.update(proposal=draft,revision=version,board=source["name"])
        return answer(platform,nav,f"Review modules on {source['name']}.",[c.get("label") or c["key"] for c in cards if not c.get("hidden")])
    if create and (named or source or re.search(r"\b(?:page|dashboard|board)\b",lower)):
        name=next((n.strip() for n in (named.groups() if named else []) if n),None)
        if not name:name=(source["name"]+" copy" if source else "New workspace page")[:60]
        modules=source["cards"] if source else selected or entries
        boards.append(dict(name=name,cards=[{**c,"hidden":False} for c in modules if not c.get("hidden") or c in selected]))
        change_text=f"New page · {name}"
    elif selected:
        card=selected[0]
        if re.search(r"\b(?:move|put)\b",lower) and re.search(r"\b(?:first|top|last|bottom)\b",lower):
            entries.remove(card)
            entries.insert(len(entries) if re.search(r"\b(last|bottom)\b",lower) else 0,card)
            change_text="Change card order"
        elif len(selected)>=2 and re.search(r"\b(?:before|after|above|below)\b",lower) and re.search(r"\b(?:move|put)\b",lower):
            entries.remove(card)
            entries.insert(entries.index(selected[1])+(1 if re.search(r"\b(?:after|below)\b",lower) else 0),card)
            change_text="Change card order"
        elif re.search(r"\b(hide|show)\b",lower):
            for card in selected:card["hidden"]=bool(re.search(r"\bhide\b",lower))
            change_text="Change card visibility"
        elif re.search(r"\brename\b",lower):
            label=re.search(r'\bto\s+(.+?)(?=\s+(?:in|on) (?:the |my |our )?(?:[\w &,-]+ )?(?:hub|layout|dashboard)\b|[.!?]?$)',msg,re.I)
            if label:
                card["label"]=label[1].strip(' "“”')[:60];change_text="Rename card"
    density=re.search(r"\b(compact|standard)\b",lower)
    if density:
        draft["density"]=density[1];change_text=change_text or density[1].title()+" layout"
    if change_text:
        nav.update(proposal=draft,revision=version)
    return answer(platform,nav,change_text or "Review the hub layout.",[group,*[c.get("label") or c["key"] for c in (boards[-1]["cards"] if create and boards and change_text.startswith("New page") else entries) if not c.get("hidden")]])
