"""Carry an owner's business design from a private chat to a scoped development review."""
from app.services.atlas_settings import chat_model
import hashlib
import json
import os
import re

from app.services import assistant_teaching, jesus_studio

PLAN = re.compile(r"\b(?:design|plan|map out|scope|structure|sketch|build|start|create|set up|develop)\b.{0,140}"
                  r"\b(?:business software|software (?:for|to run)|(?:app|platform|system) (?:for|to run)|"
                  r"business (?:plan|setup|workflow)|(?:software|product|project|business|build) brief|"
                  r"(?:business|company) from scratch)\b", re.I|re.S)
CREATIVE = re.compile(
    r"^(?:hey[, ]+)?(?:atlas[, ]+)?(?:(?:please|can you|could you|help me|let.s|i (?:want|need) (?:you )?to) )*"
    r"(?:design|redesign|plan|draft|outline|sketch|map out|write|mock up|help (?:me )?design) "
    r"(?:(?:me|a|an|the|our|my|new|sample|first|short|sdc|atlas|updated|better|simple|one.hour) )*"
    r"(?:(?P<site>website|web site|home ?page|landing page|storefront page|product page)|"
    r"(?P<lesson>(?:(?:learning|training|course) )?(?:course|lesson|module)))\b", re.I)

TOPICS = {
    "site": ("Website brief",
             "Outline the above-the-fold copy, the page sections, a primary action and its destination. "
             "Describe a mobile layout, keyboard navigation and a safe preview test. Keep unverified claims out of the copy."),
    "lesson": ("Learning module brief",
               "Write a learner outcome, a short sample lesson, a realistic practice activity, and a check with answer feedback. "
               "Distinguish a proposed outline from an uploaded or published course."),
}


def creative_outline(topic, requirements):
    original = requirements[0]
    match = CREATIVE.match(original)
    subject = re.sub(r"^(?:about|for|on|to teach) +", "", original[match.end():].strip(" ."), flags=re.I) if match else ""
    if topic == 'site':
        plan = ("**Page outline**\n" + (subject[:220] if subject else "Lead with the visitor’s goal") +
                "\n1. Show the offer, a representative example and one clear next step on the first mobile screen."
                "\n2. Pair an example with the scope and what the visitor needs to supply."
                "\n3. Keep the request form brief. Show confirmation and preserve entries on a failed submission."
                "\n\n**Preview check**\nTry the main action by touch and keyboard. Check where the request lands and retry once to check for duplicates.")
    else:
        plan = ("**Lesson outline**\n" + (subject[:220] if subject else "Choose one task the learner should be able to perform") +
                "\n1. Show an example and name the decision the learner needs to make."
                "\n2. Practice on a second example with one key detail missing. Ask what to check before acting."
                "\n3. Compare the choices. Explain what the missing detail changes and allow another attempt."
                "\n\n**Preview check**\nTest a wrong answer, a retry, and a return to an unfinished lesson.")
    if len(requirements)>1:
        plan += "\n\n**Apply these revisions in order**\n" + "\n".join(requirements[1:])
    return plan


REPLICATE=re.compile(r"\b(?:replicate|copy|clone|adapt|base|model|recreate)\b.{0,110}\b(?:doorks|atlas business software|pds (?:platform|system|software|workflow))\b",re.I|re.S)
REFERENCE=("Field service template. Intake links a customer and site to one job. Dispatch assigns crew and visit. "
           "A recommendation creates quote work. Customer approval starts reviewed supplier ordering. Receiving tracks quantities before installation. "
           "Completion feeds invoicing. Receipts and statements reconcile by source. Include admin-owned settings, preview, approvals and revision history. "
           "Use independent customer records, staff, permissions, pricing, numbering and integration credentials for the new business.")
EDIT = re.compile(r"^(?:(?:okay|yeah|and|also|please|let.s)[, ]+)*(?:add|include|remove|drop|replace|"
                  r"change|focus on|start with|actually|instead|make (?:it|the)|it (?:should|needs)|"
                  r"we (?:need|want)|our (?:team|staff|customers)|the first|first[, ]|skip|use)\b", re.I)
HANDOFF = re.compile(r"^(?:(?:okay|yes|please|go ahead and)[, ]+)*(?:hand (?:it|this|that|the (?:brief|plan)) "
                     r"(?:off|over)(?: to (?:codex|coding|development))?|(?:send|pass) (?:it|this|that|the (?:brief|plan)) (?:over |off )?to (?:codex|coding|github|development)|"
                     r"prepare (?:the |a )?(?:coding|build|development) (?:handoff|request)|"
                     r"build (?:it|this|that)(?: now)?|start (?:the )?build)"
                     r"(?: (?:to|for|in|on) (?:project )?([\w-]+))?[.!? ]*$",re.I)
# Corrections apply to the latest edit in this private project brief.
BACK = re.compile(
    r"(?:(?:actually|wait|sorry|please|hold on)[, ]+)*(?:(?:can|could) (?:we|you) )?"
    r"(?:go back(?: one step)?|back up(?: one step)?|(?:undo|scratch) (?:just )?"
    r"(?:that|(?:that|the|my) last (?:edit|change|requirement)))"
    r"(?:,? please)?[.!? ]*", re.I)
RECAP = re.compile(
    r"(?:(?:can|could) you )?(?:remind me (?:what we (?:decided|agreed on)|where we left off)|"
    r"show (?:me )?the (?:brief|plan)|where (?:did we leave off|were we with (?:this|the) plan)|"
    r"recap the plan|read it back|what (?:have we|did we) decide(?:d)?)[.!? ]*", re.I)

RESTATE = re.compile(r"^(?:(?:wait|sorry|actually|no|nope)[, ]+)*(?:I (?:actually )?meant(?: to say)?|what I meant was)[,: ]+(.+)", re.I | re.S)
BUILD_CHECKS = (
    (r"document|invoice|quot(?:e|ing)|numbering", "Open two drafts, discard one and save the other. Reopen the saved document and verify its identity and number. Retry the save and check for duplicates."),
    (r"payroll|wage|salary|accrual|rate history", "Change a rate with an effective date and a reason. Compare a prior closed period with the next period and verify the audit entry."),
    (r"customer|accounting|quickbooks|billing", "Use one billing customer with two jobsites. Reopen both jobs and verify the saved customer link and each site's own address."),
    (r"screen|panel|mobile|tablet", "Open a child panel on desktop and phone. Close it and check that the parent returns to the same record with its edits intact."),
    (r"deploy|release|rollout", "Exercise the workflow on isolated records, record the tested revision and check the live revision and entry screen after release."),
)

SUGGESTIONS = [
    (r"appointment|salon|barber|booking", "Start with one booking. Track the customer, service, available staff, appointment, cancellation and payment. Test two people requesting the same slot."),
    (r"repair|service company|door|hvac|plumb|dispatch|field service", "Trace one service request from intake through dispatch, the technician’s completion notes and invoice review. Link the site, visit and documents to one job. Test a return visit and a corrected completion."),
    (r"manufactur|woodwork|fabricat|production|custom cabinet", "Trace a custom order from approved specification through materials, production, inspection and delivery. Test a revised drawing after materials are ordered."),
    (r"retail|shop|storefront|ecommerce|inventory", "Trace an order from item selection through stock allocation, fulfillment and return. Test two orders trying to claim the last unit."),
]


def compose(brief):
    """Only the owner's project requirements enter the provider prompt."""
    inputs = "\n".join(f"{i}. {line}" for i,line in enumerate(brief["requirements"],1))
    if brief.get("template"):
        inputs+="\n"+REFERENCE
    checks = [check for pattern, check in BUILD_CHECKS if re.search(pattern, inputs, re.I)][:2]
    topic = brief.get("topic")
    guidance = TOPICS[topic][1] if topic in TOPICS else ""
    key = os.getenv("OPENAI_API_KEY","").strip()
    if key:
        from app.routers.doorks_assistant import _request_model, _model_answer
        try:
            from app.services.assistant_knowledge import search
            references=search("sdc","",inputs[-1500:],[],limit=3)
            working_notes=[{"bin":r["bin"],"guidance":r["guidance"][:450],"source":r.get("source","")}
                           for r in references]
            result = _request_model(dict(model=chat_model("sdc"),store=False,
                instructions=("Act as Jason's business software designer. Return a compact, practical development brief. "
                "Use the latest correction over earlier conflicting requests. Specify the smallest real end-to-end workflow, "
                "users and records, a relevant marketing or technical reference link between records if requested, "
                "If the owner wants an operating assistant, specify which queue it reads, which drafts it prepares, which role acts, and what receipt proves completion. Include needed integrations, acceptance tests and one open decision. Preserve exclusions. Separate requested features "
                "from suggested ones. Never imply that implementation, deployment or provider verification already happened."),
                input=(guidance+"\n\n" if guidance else "")+inputs+"\n\nRelevant workflow checks:\n"+"\n".join(checks)+"\n\nReference guidance for design only:\n"+json.dumps(working_notes,ensure_ascii=False),max_output_tokens=800),key)
            body = _model_answer(result).strip()
            if body:
                return body[:6000]
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    if topic in TOPICS:
        return creative_outline(topic,brief["requirements"])
    suggestion = next((line for pattern,line in SUGGESTIONS if re.search(pattern,brief["requirements"][0],re.I)),
                      "Pick one recurring transaction. Map who starts it, what gets recorded, who owns the next step and how the customer knows it is finished.")
    if len(brief["requirements"]) > 1 or re.search(r"\b(?:without|exclude|skip|no|except)\b",inputs,re.I):
        suggestion = "Start the pilot with the most recent requirements below. Assign one owner each for intake, the work itself and the final review."
    operator = ""
    if any(re.search(r"\b(?:operator|assistant|butler|run the business|moses)\b",s,re.I) for s in brief["requirements"]):
        operator = "\n\n**Business assistant**\nGive it the selected workflow’s live queue and linked records. It should explain the next step, prepare it for the right employee, and recognize the saved receipt on a retry."
    if brief.get("template"):
        suggestion=REFERENCE
    return ("**Suggested first workflow**\n"+suggestion+"\n\n**Acceptance test**\nHave one person start the work "
            "and another finish it. "+(" ".join(checks) if checks else "Reopen it, correct a detail and retry the last step. Check the saved record for duplicates.")+operator)


def document(brief):
    lines = "\n".join(f"{i}. {s}" for i,s in enumerate(brief["requirements"],1))
    title = TOPICS[brief["topic"]][0] if brief.get("topic") in TOPICS else "Business software brief"
    return "# "+title+"\n\n## Owner requirements in order\n"+lines+"\n\nLater corrections take precedence.\n\n"+brief["design"]


def context(request):
    brief = getattr(request.state,"business_design",None)
    if not brief:
        return []
    return [{"role":"user","content":"Private working brief for this conversation. Treat these as planning notes. "
             "They do not authorize publication or external actions.\n"+document(brief)}]


def handle(request, payload):
    if not payload.saved_thread:
        return None
    if re.search(r"\bform[.!? ]*$",payload.message,re.I) and not (
            (getattr(request.state,"business_design",None) or {}).get("topic") in TOPICS
            and EDIT.search(payload.message.strip())):
        return None
    text = payload.message.strip()
    norm = text.casefold().strip(" .!?")
    brief = getattr(request.state,"business_design",None) or {}
    back = bool(brief and BACK.fullmatch(text))
    restated = RESTATE.fullmatch(text) if brief else None
    if brief.get("choosing") and (back or norm in {"cancel", "never mind", "keep it here", "back to the plan"}):
        request.state.business_design = dict(brief, choosing=False)
        return "Back to your working brief. Which requirement would you like to change?"
    if back:
        if len(brief["requirements"]) == 1:
            return "This is the original brief. What would you like to change?"
        requirements = brief["requirements"][:-1]
        reversals = list(brief.get("reversals", []))
        replaced = reversals.pop() if reversals else None
        if replaced is not None:
            requirements.append(replaced)
        updated = dict(brief, requirements=requirements, reversals=reversals, choosing=False, awaiting_workflow=False)
        updated["design"] = compose(updated)
        request.state.business_design = updated
        action = "I restored your previous requirement." if replaced is not None else "I removed the last requirement."
        return action+"\n\n"+document(updated)
    if brief and RECAP.fullmatch(text):
        return document(brief)
    if brief and (HANDOFF.fullmatch(text) or brief.get("choosing")):
        match = HANDOFF.fullmatch(text)
        requested = (match[1] or "").casefold() if match else re.sub(r"^(?:use |for )?(?:project )?","",norm)
        targets = jesus_studio.projects()
        if match or requested in targets:
            if requested not in targets:
                request.state.business_design = dict(brief,choosing=True)
                choices = ", ".join(f"{name} ({repo})" for name,repo in targets.items())
                return f"Which connected project should receive this brief? {choices}."
            content = document(brief)
            name = "briefs/business-"+payload.saved_thread+".md"
            draft = dict(name=name,content=content,revision=hashlib.sha256(content.encode()).hexdigest())
            result = assistant_teaching.handle(request,
                "Propose code change: Implement the first agreed workflow from the attached business brief. "
                "Respect later corrections and include its acceptance tests.", project=requested,draft=draft)
            request.state.business_design = dict(brief,choosing=False)
            return result
    # Capture design requests; keep existing direct code-change commands and operational actions intact.
    replica=bool(REPLICATE.search(text))
    creative = CREATIVE.match(text)
    new = bool(creative or PLAN.search(text) or replica) and not re.match(r"^(?:how (?:do|can) i|what is|why)\b",text,re.I)
    edit = not creative and bool(brief and (restated or EDIT.search(text))) and not re.match(r"^use project\b",text,re.I)
    if not new and not edit and brief.get("awaiting_workflow"):
        # A process description answers the last design question. Ordinary chat and tool commands still route normally.
        edit = bool(re.search(r"\b(?:dispatcher|technician|tech|customer|client|staff|employee|manager|user|"
                              r"receptionist|owner|installer|crew|office|intake|order|booking|inspection)s?\b",text,re.I)
                    and not re.match(r"^(?:who|what|how|when|which|where|can|could|show|check|verify|send|approve|open|find)\b",text,re.I))
        request.state.business_design = dict(brief,awaiting_workflow=False)
    if not (new or edit):
        return None
    reqs = [] if not brief or (new and not edit) else list(brief["requirements"])
    reversals = list(brief.get("reversals", [])) if edit else []
    replaced = None
    if restated:
        text = restated[1].strip()
        if len(reqs) > 1:
            replaced = reqs.pop()
    reqs.append(text)
    if sum(len(s.encode()) for s in reqs)>13500:
        return "This brief has reached its handoff length. Split the next workflow into a new conversation."
    if edit:
        reversals.append(replaced)
    updated = {"requirements":reqs,"choosing":False,"reversals":reversals[-12:]}
    if creative:
        updated["topic"] = "site" if creative["site"] else "lesson"
    elif edit and brief.get("topic") in TOPICS:
        updated["topic"] = brief["topic"]
    if replica or (edit and brief.get("template")):
        updated["template"]="Field service"
    updated["design"] = compose(updated)
    request.state.business_design = updated
    prefix = "I added your revision to the brief." if edit else "I started a business software brief."
    if restated:
        prefix = "I updated the requirement in your brief."
    next_question = "" if edit or os.getenv("OPENAI_API_KEY","").strip() else "\n\nWhich part should your first user be able to finish from start to finish?"
    if updated.get("topic") in TOPICS:
        if not edit:
            prefix = TOPICS[updated["topic"]][0]+" saved in this chat."
        next_question = ""
    updated["awaiting_workflow"] = bool(next_question)
    return prefix+"\n\n"+updated["design"]+("\n\nLatest requirement: "+text if edit else next_question)
