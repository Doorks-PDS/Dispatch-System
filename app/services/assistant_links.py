"""Source cards and navigable relationships for the two assistant centers."""
from collections import defaultdict, deque
from functools import lru_cache
import json
from pathlib import Path

from app.services import assistant_knowledge as graph


@lru_cache(maxsize=1)
def library():
    path = Path(__file__).resolve().parents[1] / "knowledge" / "connected_research.json"
    return json.loads(path.read_text(encoding="utf-8"))


def card_reference(path):
    card = library()["cards"][path]
    result = dict(bin=path, situation=card["question"], guidance=card["guidance"],
                  evidence=card["evidence"], test=card["test"], kind="Working reference")
    if source := library()["sources"].get(card["source"]):
        result.update(source=source["url"], finding=source["finding"], source_title=source["title"])
    return result


def card_details(path,offset=0,limit=5):
    card = library()["cards"].get(path)
    if not card:
        return {}
    from app.services import assistant_practice as practice
    count=practice.size(path)
    source = library()["sources"].get(card["source"])
    return dict(guidance=card["guidance"], question=card["question"], evidence=card["evidence"],
                test=card["test"], source=dict(source, apply=card["guidance"], test=card["test"]) if source else None,
                examples=[practice.case(path,card,i) for i in range(offset,min(count,offset+limit))],
                count=count,generated_count=count)


@lru_cache(maxsize=2)
def built_in_edges(scope):
    edges = {}
    for book in graph.books().values():
        for chapter in book["chapters"]:
            key = (chapter["path"], chapter["related"])
            edges[key] = "Check " + chapter["evidence"] + " when using this workflow."
    for origin, card in library()["cards"].items():
        for link in card["links"]:
            edges[origin, link["path"]] = link["reason"]
    return tuple((a,b,reason) for (a,b),reason in edges.items()
                 if graph.permitted(a,scope) and graph.permitted(b,scope))


def network(scope, notes):
    edges = defaultdict(dict)
    def connect(a, b, reason):
        if a != b and graph.permitted(a,scope) and graph.permitted(b,scope):
            edges[a].setdefault(b,reason)
            edges[b].setdefault(a,reason)
    for a,b,reason in built_in_edges(scope):
        connect(a,b,reason)
    for origin,path,title,row in notes:
        for target in row.get("related",[]):
            connect(path,target,"Linked by the reviewed lesson “"+title+"”.")
    return edges


def routes(edges, start, depth):
    """Breadth-first traversal of explicit links. Never invent a route from similar words."""
    queue=deque([(start,[])])
    visited={start}
    while queue:
        current, trail=queue.popleft()
        if len(trail)>=depth:
            continue
        for target,reason in edges.get(current,{}).items():
            if target in visited:
                continue
            visited.add(target)
            extended=[*trail,dict(path=target,reason=reason)]
            yield target,extended
            queue.append((target,extended))


def reference(scope,path,notes):
    rows=[(title,row) for _,p,title,row in notes if p==path]
    if rows:
        title,row=max(rows,key=lambda pair:pair[1].get("at",""))
        return dict(bin=path,situation=title,guidance=row["text"],source=row.get("citation",""))
    if path in library()["cards"]:
        return card_reference(path)
    details=graph.details(scope,path,limit=1)
    if details.get("guidance"):
        return dict(bin=path,guidance=details["guidance"],source=(details.get("source") or {}).get("url",""))
    return dict(bin=path)


def enrich(scope, hits, query, notes):
    if not hits:
        return hits
    edges=network(scope,notes)
    terms=graph.words(query)
    enriched=[]
    for row in hits[:3]:
        ranked=[]
        for target,trail in routes(edges,row["bin"],2):
            ref=reference(scope,target,notes)
            if "guidance" not in ref:
                continue
            overlap=len(terms & graph.words(target+" "+ref["guidance"]))
            # Require query evidence for the second hop. Direct authored edges can
            # still explain a dependency whose name the person did not know.
            if len(trail)==2 and not overlap:
                continue
            ranked.append((overlap-2*(len(trail)-1),target,dict(bin=target,trail=trail,
                           guidance=ref["guidance"],source=ref.get("source",""))))
        ranked.sort(key=lambda item:(-item[0],item[1]))
        enriched.append(dict(row,connections=[entry for _,_,entry in ranked[:2]]))
    return enriched+hits[3:]
