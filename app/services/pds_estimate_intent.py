"""Recognize short field requests without turning a quoted estimate into fresh work."""
import re

_PRICE = re.compile(
    r"\b(?:(?:can|could|would) (?:we|i) (?:get|have)|(?:can|could|would) you (?:give|send|provide|put together)(?: us| me)?|"
    r"(?:i|we)(?:['’]d like| need| would like)|please (?:send|provide)|looking for|need)"
    r"\s+(?:an? |your )?(?:(?:rough|budgetary|quick|ballpark) )?(?:ballpark(?: (?:cost|price|figure))?|bid|price|proposal|pricing)\b"
    r"|\b(?:can you|could you|please|and) (?:price|bid) (?:out |up )?(?:a |an |the |this |these |that |our |replacing |installing )",
    re.I)
_HARDWARE = re.compile(r"\b(?:doors?|storefronts?|gates?|entr(?:y|ance)|locks?|closers?|exit devices?|hinges?|pivots?|operators?|weatherstripping|thresholds?|panic bars?|latches?|hardware)\b", re.I)
_STOP = re.compile(
    r"\b(?:(?:do not|don['’]t|no need to|please stop|stop|hold off on) (?:please )?(?:send(?:ing)?(?! (?:an? |the |us )?(?:technician|tech|crew|someone|anyone|repairman|person)\b)|email(?:ing)?|prepar(?:e|ing)|provid(?:e|ing)|issu(?:e|ing)|quot(?:e|ing))"
    r"|(?:no longer (?:need|want)|cancel|decline|reject|disregard|ignore) (?:an? |the |this |our |my |your )?(?:quote|estimate|proposal|request)"
    r"|(?:quote|estimate|proposal) (?:is )?(?:not approved|declined|cancelled|canceled|no longer needed)"
    r"|(?:already (?:have|received|got)|received) (?:the |your |that )?(?:estimate|proposal|quote))\b", re.I)
_EXISTING = re.compile(
    r"\b(?:revis(?:e|ed|ing|ion)|updat(?:e|ed|ing)|amend(?:ed)?|adjust|correct(?:ed)?|resend|change|copy|replace the quantities|reprice)\b", re.I)


def refine(kind, subject, current):
    if kind not in ("Question", "Estimate request"):
        return kind
    if re.search(r"\b(?:price|quote|bid|estimate) (?:on|for) (?:an? |our |the )?(?:ad|ads|advertising|ad campaign|advertisement)\b",current,re.I):
        return "Question"
    if kind=="Estimate request":
        if _STOP.search(current) or (_EXISTING.search(current) and re.search(r"\bRE\d{4,}\b",subject+' '+current,re.I)):
            return "Estimate correspondence"
        return kind
    if (_PRICE.search(current) and _HARDWARE.search(current+' '+subject)
            and not _STOP.search(current)
            and not re.search(r"\b(?:hold|cancel\w*|declin\w*|do not|don['’]t|payment|invoice|paid|tracking|order status|already|unsubscribe|RE\d{4,})\b",current+' '+subject,re.I)):
        return "Estimate request"
    return kind
