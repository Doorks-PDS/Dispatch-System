"""Read-only interpretation for the estimate editor. Staff review actual catalog rows."""
import re
from app.services.moses_office_documents import exact_words, spoken_labor


def revision_request(message):
    if re.search(r'\b(?:create|start|build|make|add) (?:me )?(?:a |an |another |new )+(?:quote|estimate)\b|\b(?:quote|estimate) number\b',message,re.I):
        return False
    return bool(re.search(r'\b(?:estimate|quote|RE\d{3,})\b',message,re.I) and
                re.search(r'\b(?:revise|change|swap|replace|remove|erase|add|update|take off|no longer need)\b',message,re.I))


def plan(message):
    words=exact_words(message,"Extract add_part (the new part or model), remove_part (old part), and quantity (explicit digits for the NEW part only) from this request to revise an existing estimate. Preserve exact wording. A labor change is separate.")
    all_parts=bool(re.search(r'\b(?:all (?:of )?(?:the |those |these |original )*parts|(?:remove|erase|replace|drop) (?:them all|all parts)|don.t need any of (?:them|those parts))\b',message,re.I))
    add=words.get('add_part','')
    remove=words.get('remove_part','')
    swap=re.search(r'\b(?:replace|swap|change)\s+(.+?)\s+(?:with|for|to)\s+(.+?)(?:[.!?]|$)',message,re.I)
    if swap:
        remove=remove or swap[1];add=add or swap[2]
    if not add:
        match=re.search(r'\b(?:add|include|(?:just |also )?need(?:s)?)\s+(?!to\b)(.+?)(?=\s+(?:to (?:this|the|my) (?:estimate|quote)|and (?:add|change|set))\b|[.!?]|$)',message,re.I)
        if match:add=match[1]
    if not remove:
        match=re.search(r'\b(?:remove|drop|erase|take off)\s+(.+?)(?:[.,!;]|\s+and\b|$)',message,re.I)
        if match:remove=match[1]
    last_need=re.search(r'\bjust need\s+(.+?)(?:[.!?]|$)',message,re.I)
    if last_need:add=last_need[1]
    add=re.split(r'\s+and\s+(?:set|adjust|change|remove|add)\s+',add,maxsplit=1,flags=re.I)[0]
    qty=words.get('quantity','')
    match=re.match(r'(\d{1,3})\s*(?:x\s+|\s+)(.+)',add,re.I)
    if match:qty=qty or match[1];add=match[2]
    hours,unclear=spoken_labor(message)
    return dict(add=add.strip()[:160],remove=remove.strip()[:160],all_parts=all_parts,
                quantity=int(qty) if qty.isascii() and qty.isdigit() and 0<int(qty)<=999 else 1,
                hours=None if unclear else hours)
