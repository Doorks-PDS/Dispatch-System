"""Addressable practice fixtures. Only the selected page is expanded."""
from functools import lru_cache
from math import prod

from app.services import assistant_knowledge as graph

# Different situations exercise how the rule applies across an entire job or project.
OPERATIONS = (
    "A new intake has only the caller's description.", "The site has two openings with similar labels.",
    "A second technician has joined the visit.", "The office is handing the job to another estimator.",
    "A return visit has its own completion form.", "One line on a multi-item order is outstanding.",
    "The customer revised one detail after the draft was prepared.", "The job reopened after an earlier closeout.",
)
RESEARCH = (
    "The source is a university publication.", "The source is a company's release announcement.",
    "An independent practitioner documented a single case.", "Two projects use different versions.",
    "A newer revision describes a different evaluation.", "A pilot covered only one team.",
    "The measured effect varies by task.", "A local reproduction has just finished.",
)
EVIDENCE = (
    ("Only a verbal report is available.", "Attribute the report and flag the missing record."),
    ("Two records disagree.", "Compare identity, date and revision before choosing a value."),
    ("One record is older.", "Keep the dates visible and use the applicable revision."),
    ("A supporting attachment is absent.", "Identify which decision depends on the missing attachment."),
    ("The saved record confirms one part.", "Use the verified portion and mark the remaining uncertainty."),
    ("There is a complete dated receipt.", "Link the receipt to the exact claim it supports."),
)
TRIALS = ("Use the current version as a baseline.","Test on previously unseen examples.","Record the time to a usable answer.",
          "Check the cost per completed task.","Inspect the result for a missing source.","Replay an interrupted session.",
          "Repeat on a small screen.","Evaluate a conflicting input.","Check a second independent example.","Repeat after a revision.")


def dimensions(path):
    research=not graph.permitted(path,"pds")
    book=graph.books()["Dialogue"]
    return (RESEARCH if research else OPERATIONS,EVIDENCE,book["context"],book["intent"],TRIALS if research else ("",))


@lru_cache(maxsize=512)
def size(path):
    return prod(map(len,dimensions(path)))


def case(path,card,number):
    values=[]
    index=number
    for axis in reversed(dimensions(path)):
        index,choice=divmod(index,len(axis))
        values.append(axis[choice])
    setting,(state,check),(_,condition,resolve),(_,intent,action),trial=reversed(values)
    return dict(bin=path,index=number,record_id=f"{prefix(path)}-{number+1}",kind="Generated practice",situation=" ".join(filter(None,(
                card["question"],setting,state,condition,intent,trial))),
                guidance=" ".join((card["guidance"],check,resolve,action,"Verify "+card["evidence"]+".")))


@lru_cache(maxsize=512)
def prefix(path):
    import hashlib
    return "K1-"+hashlib.sha256(path.encode()).hexdigest()[:12].upper()


def resolve(scope,query):
    import re
    from app.services.assistant_links import library
    match=re.fullmatch(r"(K1-[A-F0-9]{12})-([1-9][0-9]{0,6})",query.strip().upper())
    if not match:return None
    for path,card in library()["cards"].items():
        if prefix(path)==match[1] and graph.permitted(path,scope) and int(match[2])<=size(path):
            return case(path,card,int(match[2])-1)
    return None
