"""Private multi-tool tabs. Chat can describe and refine an editor draft, never publish it."""
import re
from copy import deepcopy

from app.services import workspace_revisions as revisions

GROUP = "Workspace tabs"
EMPTY = "Which tools should go here?"
MODULES = {
    "pds": ["Moses Center", "All Jobs", "Customers", "Suppliers", "Parts List",
            "Estimates", "Invoices", "Purchase Orders", "Draft Board", "Email batch",
            "Inventory & Receiving", "Accounts Payable", "Accounts Receivable",
            "Receipts & Statements", "Business Settings", "Scheduling rules", "Reply preferences"],
    "sdc": ["Atlas Center", "Products", "Orders & Production", "Customers", "Suppliers",
            "Estimates", "Invoices", "Purchase Orders", "Document Library", "Accounting Hub",
            "Sales & Inquiry Report", "Software inquiries", "Atlas Storefront", "SDC Storefront",
            "Atlas Learning", "Learning settings", "Business Settings", "Reply preferences"],
}
PRESETS = {
    "pds": {
        "Purchasing": ["Purchase Orders", "Suppliers", "Parts List", "Inventory & Receiving", "Accounts Payable"],
        "Dispatch desk": ["Moses Center", "All Jobs", "Customers", "Scheduling rules"],
        "Billing": ["Draft Board", "Email batch", "Invoices", "Accounts Receivable"],
    },
    "sdc": {
        "Learning studio": ["Atlas Learning", "Learning settings", "Atlas Storefront", "Software inquiries"],
        "Storefronts": ["Atlas Storefront", "SDC Storefront", "Atlas Learning", "Products", "Sales & Inquiry Report"],
        "Sales desk": ["Atlas Center", "Software inquiries", "Customers", "Estimates", "Invoices"],
    },
}
SYNONYMS = {
    "Moses Center": "moses|inbox|moses inbox",
    "Atlas Center": "atlas|inbox|atlas inbox",
    "Suppliers": "vendors|vendor list|supplier list",
    "Products": "product catalog",
    "Parts List": "parts|parts catalog",
    "Purchase Orders": "pos|purchase order|po",
    "Customers": "contacts|customer list|customers and contacts",
    "Estimates": "quotes|estimate",
    "Invoices": "invoice",
    "All Jobs": "jobs|job tickets",
    "Orders & Production": "orders|production|orders and production",
    "Inventory & Receiving": "inventory|receiving|inventory and receiving",
    "Accounts Payable": "ap|payables",
    "Accounts Receivable": "ar|receivables",
    "Receipts & Statements": "receipts|statements|receipts and statements",
    "Sales & Inquiry Report": "sales report|sales and inquiry report",
    "Software inquiries": "inquiries|software leads",
    "Atlas Learning": "courses|course catalog|learning modules|learning|learning storefront",
    "Learning settings": "learning setup|course setup|course settings|module import|learning admin",
    "Accounting Hub": "accounting",
    "Atlas Storefront": "software storefront|atlas website",
    "SDC Storefront": "door storefront|doors storefront",
    "Business Settings": "settings",
    "Reply preferences": "reply settings|email preferences",
}
NAME = r'[^\n<>"“”|]{1,60}?'
TAB = r'(?:workspace |internal |private |sidebar )?tab'
CREATE = re.compile(r'(?:add|create|draft|build|set up|make|give me)(?: me)? (?:an? |the )?(?:new )?'
                    r'(?:'+TAB+r'|(?:internal|workspace|sidebar) page)(?: (?:called|named|for|titled))?'
                    r'(?: (?!with |using |containing |including )["“]?('+NAME+r')["”]?)?(?: (?:with|using|containing|that has|including) (.+))?', re.I)


def normalize(text):
    return " ".join(text.strip(" .!?“”\"").casefold().split())


def modules_for(platform, names):
    mapping = {}
    for key in MODULES[platform]:
        for alias in [key, *SYNONYMS.get(key, "").split("|")]:
            if alias:
                mapping[normalize(alias)] = key
    # Longest first keeps "Orders and Production" together.
    keys = []
    rest = normalize(names)
    while rest:
        rest = re.sub(r'^(?:the |my |our )', '', rest)
        found = next((alias for alias in sorted(mapping, key=len, reverse=True)
                      if rest.startswith(alias) and (rest == alias or rest[len(alias)] in " ,&+")), None)
        if not found:
            return None
        if mapping[found] not in keys:
            keys.append(mapping[found])
        rest = rest[len(found):].strip()
        if rest:
            separator = re.match(r'^(?:,\s*(?:and\s+)?|(?:and|&|\+|plus)\s+)(?=\S)', rest)
            if not separator:
                return None
            rest = rest[separator.end():]
    return keys


def propose(req, platform, msg, history):
    words = " ".join(msg.split()).strip(" .!?")
    words = re.sub(r'^(?:(?:hey )?(?:moses|atlas)[, ]+)?(?:(?:please|can you|could you|would you)[, ]+)*', '', words, flags=re.I)
    words = re.sub(r"^(?:i want|i need|i'd like)(?: you)? to ", "", words, flags=re.I)
    previous = history[-1].get("content","") if history and history[-1].get("role") == "assistant" else ""
    # Reconstruct only the previous visible proposal and verify its base revision.
    context = re.fullmatch(platform.upper()+r' tab draft “('+NAME+r')” · layout (\d{1,10}) · (new|tab \d{1,2})\.\n(.+)', previous)
    creation = CREATE.fullmatch(words)
    if not creation:
        # “Make a billing tab with…” is common when dictating.
        titled = re.fullmatch(r"(?:make|create|add|build) (?:a |an )?(?:new )?("+NAME+r") tab(?: with (.+))?",words,re.I)
        if titled:
            creation = CREATE.fullmatch("Create a tab named "+titled[1]+(" with "+titled[2] if titled[2] else ""))
    named = re.fullmatch(r'(?:edit|review|open|show) (?:me )?(?:the |my |our )?["“]?('+NAME+r')["”]? '+TAB, words,re.I)
    edit = re.fullmatch(r'(add|remove) (.+?) (to|from) (?:the |my |our )?["“]?('+NAME+r')["”]? '+TAB,words,re.I)
    follow = context and re.fullmatch(
        r'(?:(?:actually|also|and|then)[, ]+)*(?:(add|remove|include|drop) (.+?)(?: (to|from) (?:it|that|that tab))?|'
        r'(?:rename it to|call it|name it) ["“]?('+NAME+r')["”]?|(?:move|put) (.+?) (first|last|at the top|at the bottom))',
        words,re.I)
    show = re.fullmatch(r'(?:open|show|manage|edit|list)(?: me)? (?:the |my |our )?(?:workspace|sidebar|private|internal) tabs?',words,re.I)
    help_request = re.fullmatch(r"(?:how (?:do|can|would) (?:i|we|you)|can (?:i|we)) "
                                r"(?:create|set up|make|add|manage|edit|change) (?:a |an |my |our )?(?:new |custom )?"
                                r"(?:workspace |sidebar |internal |private )?(?:tabs?|pages?)",words,re.I)
    if not (creation or named or edit or follow or show or help_request):
        return
    version, layout = revisions.current(req, "hub-layout", {})
    group = deepcopy(layout.get(GROUP) or {"boards":[], "cards":[], "density":"standard"})
    boards = group["boards"]
    nav = dict(target="platform_editor",label="Review in Platform Editor",group=GROUP,revision=version)
    def reply(answer, rows=None):
        return dict(workspace=platform,read_only=True,answer=answer,navigation=[nav],
                    editor_preview=rows or [b["name"] for b in boards] or list(PRESETS[platform]))
    def choose():
        return reply("Select tools from this workspace. Nothing has changed.", MODULES[platform])
    if help_request:
        name=next(iter(PRESETS[platform]))
        return reply("Choose Workspace tabs, start from a template, then review the tools and publish. "
                     f"Or say “Create a tab for {name}.”",list(PRESETS[platform]))
    if show:
        return reply("Open Workspace tabs to organize shortcuts for office admins.")
    index = None
    action = change = direction = None
    if creation:
        title = (creation[1] or "New tab").strip()
        preset = next((k for k in PRESETS[platform] if normalize(k)==normalize(title)), None)
        keys = modules_for(platform, creation[2]) if creation[2] else PRESETS[platform].get(preset)
        if not keys and creation[2]:
            return choose()
        keys=keys or []
    elif follow:
        if int(context[2]) != version:
            return reply("The layout changed. Open the current tabs before editing.")
        index = int(context[3][4:])-1 if context[3] != "new" else None
        if index is not None and not 0<=index<len(boards):
            return choose()
        title = context[1]
        keys = [] if context[4]==EMPTY else context[4].split(" · ")
        if not set(keys).issubset(MODULES[platform]) or len(keys)!=len(set(keys)):
            return choose()
        action,change,direction,rename,move,where = follow.groups()
        if rename:
            title = rename.strip()
        if move:
            chosen = modules_for(platform,move)
            if not chosen or len(chosen)!=1 or chosen[0] not in keys:
                return choose()
            keys.remove(chosen[0])
            keys.insert(0 if where.lower() in ("first","at the top") else len(keys),chosen[0])
    else:
        target = edit[4] if edit else named[1]
        matches = [i for i,b in enumerate(boards) if normalize(b["name"])==normalize(target)]
        if len(matches)!=1:
            if named and not re.search(r"(?:private|internal|workspace|sidebar) tab$", words,re.I):
                return
            return reply("Choose a saved workspace tab by name.")
        index = matches[0]
        title=boards[index]["name"]
        keys=[c["key"] for c in boards[index]["cards"] if not c.get("hidden")]
        if named and re.match(r"(?:open|show) ",words,re.I):
            nav.update(label="Open "+title,open_tab=title)
            return reply("Open the saved workspace tab.",keys)
        if edit:
            action,change,direction=edit.groups()[:3]
    if action:
        adding = action.lower() in ("add","include")
        chosen=modules_for(platform,change)
        if not chosen or direction and direction.lower()!=("to" if adding else "from"):
            return choose()
        if adding:
            keys=keys+[k for k in chosen if k not in keys]
        else:
            if not set(chosen).issubset(keys):
                return choose()
            keys=[key for key in keys if key not in chosen]
    if not keys and (index is not None or action):
        return reply("Keep one tool on this tab.")
    if not title or any(i!=index and normalize(b["name"])==normalize(title) for i,b in enumerate(boards)):
        return reply("Choose a unique tab name or edit the existing tab.")
    if index is None and len(boards)>=12:
        return reply("Edit an existing tab. This workspace already has twelve.")
    previous_cards = {c["key"]:c for c in boards[index]["cards"]} if index is not None else {}
    cards = [dict(key=k,label=previous_cards.get(k,{}).get("label",""),hidden=False) for k in keys]
    cards.extend(c for k,c in previous_cards.items() if c.get("hidden") and k not in keys)
    draft = dict(name=title,cards=cards)
    if index is None:
        boards.append(draft)
    else:
        boards[index]=draft
    nav.update(board=title,proposal=group)
    marker="new" if index is None else "tab "+str(index+1)
    summary=" · ".join(keys) if keys else EMPTY
    return reply(f"{platform.upper()} tab draft “{title}” · layout {version} · {marker}.\n"+summary,
                 ["Review before publishing", "Office admins only", "Ask to add a tool, rename the tab or move a tool first."]
                 if keys else MODULES[platform])
