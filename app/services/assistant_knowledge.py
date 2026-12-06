"""Browse compressed practice sets and retrieve short, source-backed working references."""
from collections import Counter
from functools import lru_cache
from pathlib import Path
import gzip
import json
import math
import re

FOLDER = Path(__file__).resolve().parents[1] / "knowledge" / "packs"
PRIVATE = {"Research and design", "Software delivery", "Brand studio", "Research library"}
PRIVATE_KEYS = frozenset(root.casefold() for root in PRIVATE)
SEP = " / "
STOP = set("a an and are as at be by can do for from how i in is it me my of on or our should that the their there this to we what which with you your".split())
ALIASES = {"pricing":"price", "costs":"cost", "quoted":"quote", "estimates":"estimate", "manufacturer":"manufacturer",
           "manufacturers":"manufacturer", "skus":"sku", "book":"schedule", "booking":"schedule", "scheduling":"schedule",
           "billed":"billing", "brand":"branding", "retrieving":"retrieval", "closers":"closer", "4040":"4040xp"}


def words(value):
    return {ALIASES.get(w,w) for w in re.findall(r"[a-z0-9]+",value.casefold()) if w not in STOP and len(w)>1}


@lru_cache(maxsize=1)
def books():
    result = {}
    for path in sorted(FOLDER.glob("*.json.gz")):
        with gzip.open(path,"rt",encoding="utf-8") as stream:
            book = json.load(stream)
        result[book["root"]] = book
    return result


def permitted(path,scope):
    return scope=="sdc" or path.split(SEP)[0].casefold() not in PRIVATE_KEYS


def under(path,parent):
    return not parent or path==parent or path.startswith(parent+SEP)


def practice_count(book,chapter):
    return 1+len(chapter["cases"])+len(book["intent"])*len(book["context"])


def page(book,chapter,offset=0,limit=6):
    result = []
    for index in range(offset,min(offset+limit,practice_count(book,chapter))):
        example, guidance = chapter["example"], chapter["guidance"]
        if index==0:
            kind="Workflow"
        elif index<=len(chapter["cases"]):
            first,second=chapter["cases"][index-1]
            example=first+" — "+second
            kind="Authored case"
        else:
            condition,goal=divmod(index-1-len(chapter["cases"]),len(book["intent"]))
            _,situation,condition_action=book["context"][condition]
            _,ask,next_action=book["intent"][goal]
            example=" ".join([example,situation,ask])
            guidance=" ".join([guidance,condition_action,next_action,"Check "+chapter["evidence"]+"."])
            kind="Practice variation"
        result.append(dict(situation=example,guidance=guidance,kind=kind,bin=chapter["path"],index=index))
    return result


@lru_cache(maxsize=1)
def index():
    entries=[]
    for root,book in books().items():
        for chapter in book["chapters"]:
            row=dict(bin=chapter["path"],situation=chapter["example"],guidance=chapter["guidance"],kind="Workflow")
            if chapter["source"]:
                s=chapter["source"]
                row=dict(row,guidance=row["guidance"]+" "+s["apply"]+" "+s["test"],source=s["url"])
            entries.append((row,words(chapter["path"]),words(chapter["example"]+" "+row["guidance"]+" "+chapter["evidence"])))
            for first,second in chapter["cases"]:
                entries.append((dict(bin=chapter["path"],situation=first+" — "+second,guidance=chapter["guidance"],kind="Authored case"),
                                words(chapter["path"]),words(first+" "+second)))
    from app.services.assistant_links import card_reference, library
    for path in library()["cards"]:
        row = card_reference(path)
        entries.append((row,words(path),words(" ".join(row.get(k,"") for k in
                        ("situation","guidance","finding","evidence","test","source_title")))))
    freq=Counter(term for _,p,t in entries for term in p|t)
    postings={}
    for idx,(_,path_terms,body_terms) in enumerate(entries):
        for term in path_terms|body_terms:
            postings.setdefault(term,[]).append(idx)
    return entries,postings,{term:math.log1p(len(entries)/(1+count)) for term,count in freq.items()}


def search(scope,topic,query,custom,limit=6):
    terms=words(query)
    if not terms:return []
    entries,postings,weights=index()
    matches=sorted({i for term in terms for i in postings.get(term,())})
    ranking=[]
    for row,p,t in [entries[i] for i in matches]+[(r,words(r["bin"]),words(r["situation"]+" "+r["guidance"])) for r in custom]:
        if not permitted(row["bin"],scope) or not under(row["bin"],topic):continue
        hits=terms & (p|t)
        if not hits:continue
        score=sum(weights.get(w,3)*(2 if w in p and w in t else 1) for w in hits)
        if row.get("revision"):score*=1.35
        if row.get("kind")=="Workflow":score*=1.12
        ranking.append((score,row))
    ranking.sort(key=lambda pair:-pair[0])
    result=[]
    used=Counter()
    for _,row in ranking:
        if used[row["bin"]]>=2:continue
        used[row["bin"]]+=1
        result.append(row)
        if len(result)==limit:break
    # Expand a specific practice case only when both the situation and requested
    # operation match. This keeps the model input short for ordinary lookups.
    if result:
        path=result[0]["bin"]
        book=books().get(path.split(SEP)[0],{})
        chapter=next((c for c in book.get("chapters",[]) if c["path"]==path),None)
        if chapter:
            def best(lenses):
                scored=[(len(terms & words(name+" "+prompt)),i) for i,(name,prompt,_) in enumerate(lenses)]
                return max(scored, key=lambda item:item[0])
            c_score,condition=best(book["context"])
            i_score,intent=best(book["intent"])
            if c_score>=2 and i_score>=2:
                index_value=1+len(chapter["cases"])+condition*len(book["intent"])+intent
                result.insert(1,page(book,chapter,index_value,1)[0])
    return result[:limit]


def outline(scope,custom_paths=()):
    nodes={}
    def add(path,count=0):
        if not permitted(path,scope):return
        bits=path.split(SEP)
        for i in range(len(bits)):
            name=SEP.join(bits[:i+1])
            nodes[name]=nodes.get(name,0)+count
    for name,book in books().items():
        for chapter in book["chapters"]:add(chapter["path"],practice_count(book,chapter))
    from app.services.assistant_links import library
    from app.services.assistant_practice import size
    for path in library()["cards"]:add(path,size(path))
    for path in custom_paths:add(path,1)
    return nodes


def children(nodes,path):
    return [p for p in nodes if under(p,path) and p!=path and p.count(SEP)==(path.count(SEP)+1 if path else 0)]


def details(scope,path,offset=0,limit=6):
    book=books().get(path.split(SEP)[0],{})
    if not permitted(path,scope):return {}
    chapter=next((c for c in book.get("chapters",[]) if c["path"]==path),None)
    if chapter is None:
        from app.services.assistant_links import card_details
        return card_details(path,offset,limit)
    related=[chapter["related"]] if permitted(chapter["related"],scope) else []
    return dict(source=chapter["source"],related=related,examples=page(book,chapter,offset,limit),
                count=practice_count(book,chapter),guidance=chapter["guidance"],evidence=chapter["evidence"])
