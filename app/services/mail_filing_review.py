"""Shared stop instructions for automatic filing, including a one-word forwarding note."""
import re

_STOP = re.compile(
    r"\b(?:hold(?![ -]open[ -](?:arm|closer|bracket|device|magnet|feature|unit|kit)s?\b)|stop (?:payment|processing)|ignore|disregard|void(?:ed)?|duplicate|"
    r"needs? (?:review|approval|checking)|(?:on |awaiting |pending )?further review|"
    r"(?:do not|don['’]t|never|not to) (?:enter|file|record|process|use|post|import|upload|pay|book|charge|apply)|"
    r"(?:this|that|it)(?:['’]s| is) personal|personal (?:expense|purchase|charge|receipt|only)|"
    r"already (?:paid|filed|entered|uploaded|posted|recorded|processed)|"
    r"(?:needs? to be|please) (?:corrected|verified|reviewed|adjusted))\b",
    re.IGNORECASE,
)


def stop_requested(text):
    return bool(_STOP.search(re.sub(r'https?://\S+', '', text, flags=re.IGNORECASE)))
