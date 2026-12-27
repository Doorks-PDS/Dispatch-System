"""Field questions answered from reviewed manufacturer manuals in either workspace."""
import re

# PDF viewer pages, including covers, in the Technical Library manufacturer editions.
STANLEY = {
    ("legacy", "sliding"): ("MC521 Dura-Glide manual", 6, "https://www.addisonautomatics.com/wp-content/uploads/manuals/Stanley/Stanley%20MC521%20SLIDE.pdf"),
    ("legacy", "swing"): ("MC521 swing and bifold guide", 13, "https://www.addisonautomatics.com/wp-content/uploads/manuals/Stanley/Stanley%20MC521%20Swing%20Manual%20204027C.pdf"),
    ("pro", "sliding"): ("MC521 PRO sliding manual, Rev F", 5, "https://d3eu1jnerk19h.cloudfront.net/documents/MC-521-Pro-Slide-Door-Installation-and-Operations-Manual-Rev-F-12-2016.pdf"),
    ("pro", "swing"): ("MC521 PRO swing and bifold manual, Rev B2", 10, "https://d3eu1jnerk19h.cloudfront.net/documents/MC521-Pro-Installation-and-Operations-Manual-Rev.-B2-10-21-15.pdf"),
}
RTS = "https://my.dormakaba.com/medias/933830-Headers-RTS88-INS-0317.pdf?context=bWFzdGVyfHJvb3R8MjU1ODY4fGFwcGxpY2F0aW9uL3BkZnxoM2UvaGVmLzg4NDY5NDUwNTg4NDYucGRmfGVlZWE1NjEzMjExN2JjZWNiOWE0YTAxNjU3YTM3NmY3MTljODVjMzgyYTAxNGYzNzYwMTg4NTNiZTBjYjc0MjY#page=5"
FIS = re.compile(r"\bf[. -]?i[. -]?s\b|\b(?:first|initial)\s+install(?:ation)?\b|\b(?:relearn|re-learn|learn cycle|teach[- ]in|tun[e-]+in|commission\w*|initial setup)\b", re.I)
MODEL = re.compile(r"\bmc[ -]?(?:521|five[ -]+twenty[ -]+one)\b", re.I)
CLOSER = re.compile(r"\b(?:closer|rts[ -]?88)\b", re.I)
SPEED = re.compile(r"\b(?:latch(?:ing)?|sweep|slam\w*|slow\w*|speed|last few|last (?:few )?degrees|closing too fast)\b", re.I)
PART = re.compile(r"\b(?:replace(?:ment)?|swap|compatible|fits?|part(?:s)? (?:do|would|should|will|fit)|parts breakdown)\b", re.I)
MALFUNCTION = re.compile(r"\b(?:stuck|stall(?:s|ing)?|won.t (?:open|close|latch)|keeps? (?:opening|cycling|reopening)|revers(?:es|ing)|dragg?ing|rubbing|not (?:closing|opening|latching)|leaking oil)\b", re.I)
BUSINESS = re.compile(r"\b(?:invoice|billing|estimate|purchase order|quote|order this|order a|email|dispatch|schedule|catalog this|add to (?:the )?catalog)\b", re.I)
ASK_FIS = "Which MC521 generation and door motion are on site?"
ASK_CLOSER = "What manufacturer and model are stamped on the closer body?"
ASK_SYMPTOM = "What type of door is it, and what do you see during one cycle?"
ASK_PART = "What manufacturer and full part or assembly number are on the installed label?"


def answer(request, platform, payload):
    message = payload.message.strip()
    if platform not in ("pds","sdc") or BUSINESS.search(message) or getattr(payload.task_context, "attachment_id", ""):
        return
    if platform == "pds" and any(signal.search(message) for signal in (FIS, SPEED, PART, MALFUNCTION)):
        from app.services.moses_document_request import awaiting_document_details
        if awaiting_document_details(request, payload):
            return
    history = payload.history or []
    # Carry the topic only across our clarification and a short equipment answer.
    context = message
    if len(history) >= 2 and history[-1].get("role") == "assistant" and len(message.split()) <= 16:
        prior = history[-1].get("content","")
        if any(q in prior for q in (ASK_FIS,ASK_CLOSER,ASK_PART,ASK_SYMPTOM)) and history[-2].get("role") == "user":
            details = [message]
            for turn in range(len(history)-1, 0, -2):
                assistant, user = history[turn], history[turn-1]
                if assistant.get("role") != "assistant" or user.get("role") != "user" or not any(
                        prompt in assistant.get("content","") for prompt in (ASK_FIS, ASK_CLOSER, ASK_PART, ASK_SYMPTOM)):
                    break
                details.append(user.get("content",""))
            context = " ".join(reversed(details))
            if ASK_FIS in prior:
                context += " FIS"
                if not MODEL.search(context) and re.search(r"\b(pro|legacy|original|non-pro)\b", message, re.I):
                    context += " MC521"
            if ASK_CLOSER in prior:
                context += " closer latch speed"
    if FIS.search(context) and (MODEL.search(context) or re.search(r"\bstanley\b",context,re.I)):
        motion = "sliding" if re.search(r"\b(slid\w*|dura[- ]?glide)\b",context,re.I) else "swing" if re.search(r"\b(swing\w*|bi[- ]?fold)\b",context,re.I) else ""
        if re.search(r"\biq\b|\bmc[ -]?521(?:[-.](?!pro\b)[a-z0-9]+|[a-z0-9]+)\b",context,re.I):
            return "Send the complete controller label and operator model. I need the matching edition before suggesting a setup sequence."
        legacy = re.search(r"\b(legacy|original|standard|non[- ]?pro|not (?:a |the )?pro|no pro|plain|mc[ -]?521 only|just (?:an? )?mc[ -]?521)\b",context,re.I)
        generation = "legacy" if legacy else "pro" if re.search(r"\bpro\b",context,re.I) else ""
        if not motion or not generation:
            return ASK_FIS + " Tell me whether the label says MC521 only or MC521 PRO, and whether the door slides, swings, or folds. FIS is the controller’s First Install Sequence."
        title,page,url = STANLEY[generation,motion]
        return (f"For the {title}, start at [PDF page {page}]({url}#page={page}). Clear and control the opening before tune-in because the door can move. "
                "In the matching handheld Toolbox, choose Restart FIS. Confirm the installed operator, motor and handing against the manual’s diagram before beginning the sequence. "
                "Follow the remaining prompts for that door and complete the manual’s safety and operation checks before returning it to service.")
    if CLOSER.search(context) and SPEED.search(context):
        if not re.search(r"\brts[ -]?88\b",context,re.I):
            return ("Watch where the speed changes: during the main swing, or as the door reaches the latch. Check for binding, latch interference or oil leakage. "
                    + ASK_CLOSER + " The valve markings and adjustment range depend on the model.")
        return ("On a dormakaba RTS88, valve B controls latch speed and valve A controls sweep. For the final approach, use B: clockwise slows it, counterclockwise speeds it up. "
                "Make one small adjustment, then cycle the door and check that it latches. Keep the valve seated. If oil is leaking, stop adjusting and inspect the closer. "
                f"[RTS88 header instructions, PDF page 5]({RTS})")
    if PART.search(context) and re.search(r"\b(?:closer|controller|motor|operator|hinge|pivot|sensor|door|header|MC[ -]?521)\b",context,re.I):
        lead = ("Check the operator and controller labels, door motion, handing, and connector or mounting pattern against the manufacturer’s parts breakdown. "
                if not CLOSER.search(context) else
                "Match the closer body, spindle and arm, mounting pattern, and spring size to the manufacturer’s parts breakdown. ")
        if MODEL.search(context):
            return lead + ASK_PART + " MC521 is a controller family; the suffix and operator matter for compatibility."
        if platform == "pds" and re.search(r"\b(?=[\w-]*\d)[a-z][\w-]+\b",context,re.I):
            from app.services.pds_technical_library import reference_reply
            source = reference_reply(request,"parts breakdown "+context)
            if source:
                return lead + "\n\n" + source
        return lead + ASK_PART

    if MALFUNCTION.search(context) and re.search(r"\b(?:door|operator|controller|closer|sensor|slider|swinger|MC[ -]?521)\b", context, re.I):
        if re.search(r"\b(?:automatic|powered|controller|operator|sensor|MC[ -]?521)\b",context,re.I):
            return ("Keep people clear of the moving door. Note where it stops or reverses, whether it happens every cycle, "
                    "and any controller display code or sensor indicator. Keep safety devices active. "
                    "Send the operator and controller labels, door motion and exact display reading so I can match the manufacturer's troubleshooting table.")
        if re.search(r"\b(?:manual|closer|hinge|pivot|latch)\b",context,re.I):
            return ("Look for frame or threshold contact and check whether the latch lines up with the strike. Note whether resistance appears through the whole swing or only near closed. "
                    "Record any oil at the closer and the model stamped on the body before choosing an adjustment or replacement.")
        return ASK_SYMPTOM + " Include whether it is powered or manual, where the movement changes, and the model label."
