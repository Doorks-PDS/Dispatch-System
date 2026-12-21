"""Shared stop instructions for automatic filing, including a one-word forwarding note."""
import re

_STOP = re.compile(
    r"\b(?:hold(?![ -]open[ -](?:arm|closer|bracket|device|magnet|feature|unit|kit)s?\b)|stop (?:payment|processing)|ignore|disregard|void(?:ed)?|duplicate|"
    r"(?:is|was|are|were) (?:this|that|these|those|the) (?:charges?|invoices?|amounts?|bills?|totals?|receipts?|payments?) (?:correct|right|valid|ours|accurate|authorized)|"
    r"(?:can|could|would) (?:you|we|someone) (?:please )?(?:verify|confirm|check|explain|review|double[ -]?check|dispute) (?:this|that|the|our|these) (?:charge|invoice|amount|bill|total|receipt|payment)s?|"
    r"(?:rejected|denied|suspended|refused|invalid|expired) (?:our |your |the |this )?(?:order|purchase order|shipment|delivery|payment)|"
    r"(?:order|payment|transaction|shipment|delivery|PO) (?:has been |was |is |has )?(?:denied|declined|refused|failed|suspended|rejected|invalid|no longer valid)|"
    r"(?:failed|declined) (?:payment|transaction)|(?:example|dummy|test|sample) (?:order|purchase order|PO|transaction)|"
    r"(?:cannot|can['’]t|won['’]t|will not) (?:accept|fulfill|process|ship|dispatch|deliver|confirm)|"
    r"(?:not|(?:has|have|is|was|did|were)n['’]t) (?:yet )?(?:been )?(?:sent|received|confirmed|accepted|delivered|processed|shipped|dispatched|approved)|"
    r"contact (?:us|me) to (?:confirm|approve|verify)|"
    r"needs? (?:review|approval|checking)|(?:on |awaiting |pending )?further review|"
    r"(?:do not|don['’]t|never|not to) (?:enter|file|record|process|use|post|import|upload|pay|book|charge|apply)|"
    r"(?:this|that|it)(?:['’]s| is) personal|personal (?:expense|purchase|charge|receipt|only)|"
    r"already (?:paid|filed|entered|uploaded|posted|recorded|processed)|"
    r"(?:needs? to be|please) (?:corrected|verified|reviewed|adjusted))\b",
    re.IGNORECASE,
)


def stop_requested(text):
    return bool(_STOP.search(re.sub(r'https?://\S+', '', text, flags=re.IGNORECASE)))


def layout(value):
    """Rejoin a labeled value split across table cells. Keep the original mail unchanged."""
    text=(value or '').replace('\u00a0',' ').replace('\u202f',' ').replace('\r\n','\n')
    return re.sub(r'(?im)^([ \t]*(?:(?:vendor|supplier|sold by|merchant)[ \t]*:|'
                  r'(?:(?:customer|your|our|supplier|vendor|sales) )?(?:p[./]?o\.?|purchase order|order|'
                  r'tracking|invoice|bill|receipt|transaction|payment)(?: (?:number|num\.?|no\.?|id|date|ref|code|total))?'
                  r'|(?:payment )?due date|(?:amount|balance|total) (?:paid|due))'
                  r'[ \t]*[:#]{0,2})[ \t]*\n(?:[ \t]*\n)?[ \t]*(?=\S)', r'\1 ', text)
