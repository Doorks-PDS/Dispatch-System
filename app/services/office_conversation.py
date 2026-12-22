"""Resolve an explicit change of ticket against the user's last office search."""
import re

ORDINALS = ('first','second','third','fourth','fifth')
PICK = re.compile(
    r"(?:(?:actually|wait|sorry|no)[, ]+)*(?:(?:please )?(?:open|review|read|show(?: me)?|check|"
    r"go back to|switch to|go to|use|i (?:meant|mean)|make that|what about|how about|let[’']s see|can you show me) (?:the )?|the )"
    r"(first|second|third|fourth|fifth|[1-5]|next|previous|last|other)"
    r"(?: (?:one|inquiry|message|ticket|email|bill|receipt|shipment|order|notice))?(?: instead)?"
    r"(?:[, ]+and (?:please )?(?:show|preview|draft|prepare) (?:me )?(?:a |the )?(?:quick )?(reply|response))?[.!?]*",re.I)


def selection(token, current, count):
    token=token.casefold()
    if token=='other':
        return 1-current if count==2 and current in (0,1) else None
    if token in ('next','previous'):
        return (current if current is not None else (-1 if token=='next' else 0))+(1 if token=='next' else -1)
    if token=='last':
        return count-1
    return int(token)-1 if token.isdigit() else ORDINALS.index(token)
