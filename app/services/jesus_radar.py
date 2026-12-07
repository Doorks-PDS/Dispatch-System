"""Daily read-only research intake and paired, project-scoped evaluation records."""
from app.services.atlas_settings import setting
from functools import lru_cache
from html.parser import HTMLParser
import hashlib
import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime,timedelta,timezone
from pathlib import Path

import httpx
from fastapi import HTTPException

from app.services.file_transaction import atomic_write_text,file_transaction
from app.services.jesus_studio import require_studio
from app.services import jesus_pins

SOURCES={
    "OpenAI SDK":"https://api.github.com/repos/openai/openai-python/releases?per_page=6",
    "Gemini SDK":"https://api.github.com/repos/googleapis/python-genai/releases?per_page=6",
    "OpenAI Codex":"https://api.github.com/repos/openai/codex/releases?per_page=6",
    "Claude SDK":"https://api.github.com/repos/anthropics/anthropic-sdk-python/releases?per_page=6",
    "Grok SDK":"https://api.github.com/repos/xai-org/xai-sdk-python/releases?per_page=6",
    "Stanford HELM":"https://api.github.com/repos/stanford-crfm/helm/releases?per_page=6",
    "Datasette":"https://api.github.com/repos/simonw/datasette/releases?per_page=6",
    "Vega-Lite":"https://api.github.com/repos/vega/vega-lite/releases?per_page=6",
    "arXiv cs.CL":"https://rss.arxiv.org/rss/cs.CL",
}
PDS_SOURCES={
    "Resend delivery guidance":("https://resend.com/docs/dashboard/emails/idempotency-keys",
          "Business / Delivery / Approval",r"idempotency|duplicate|retry"),
    "Twilio delivery guidance":("https://www.twilio.com/docs/messaging/guides/track-outbound-message-status",
          "Doorks / Calendar / Reminders",r"delivery status|status callback|delivered|undelivered"),
}
SOURCES.update({k:row[0] for k,row in PDS_SOURCES.items()})
FOUNDATIONS=[
    ("Tool use","Give each tool a clear input, observable result and recovery path. Start with the simplest workflow that completes the task.",
     "https://www.anthropic.com/research/building-effective-agents"),
    ("Evaluation","Replay representative tasks and inspect the final state. For a schedule change, check the saved visit, crew and date.",
     "https://www.anthropic.com/research/demystifying-evals-for-ai-agents"),
    ("Retrieval","Measure whether Atlas found the right source and whether the answer follows from it. A good citation alone cannot establish both.",
     "https://aclanthology.org/2024.eacl-demo.16/"),
    ("Coding research","Use fresh, representative fixtures and inspect real diffs. Check that a passing evaluation would catch the failure you care about.",
     "https://openai.com/index/separating-signal-from-noise-coding-evaluations/"),
]
DOCS={"ChatGPT":"https://help.openai.com/en/articles/6825453-chatgpt-release-notes","OpenAI":"https://developers.openai.com/api/docs/changelog","Claude":"https://platform.claude.com/docs/en/release-notes/overview",
      "Grok":"https://docs.grok.com/developers/release-notes"}
SOURCES.update({name+" release notes":url for name,url in DOCS.items()})
SEED=[
    ("OpenAI","Tool discovery","Try choosing the appropriate tool from a larger catalog. Compare selection accuracy and time on the same owner requests.",DOCS["OpenAI"]),
    ("Claude","Browser-assisted setup","Compare step-by-step guidance with a browser-assisted walkthrough on a synthetic setup page. Check the final state and the approval boundary.",DOCS["Claude"]),
    ("Research","Grounded answers","Evaluate retrieval and answer faithfulness independently on the same five product questions. Keep the exact source passage for each answer.","https://aclanthology.org/2024.eacl-demo.16/"),
]


def candidates(state):
    entries={hashlib.sha256((source+topic).encode()).hexdigest()[:12]:
             dict(source=source,title=topic,topic=topic,test=test,link=link,published="",seen="")
             for source,topic,test,link in SEED}
    entries.update(state.get("entries",{}))
    return entries


TRACKS=[
    ("Search and memory",r"retrieval|grounding|citation|memory","Replay the same support questions and compare source accuracy and retained corrections."),
    ("Tool reliability",r"tool.call|function.call|agent|structured.output","Replay an interrupted setup and a duplicate request; check the resulting records and receipts."),
    ("Software development",r"coding|code generat|reasoning|evaluation","Reproduce a known defect in an isolated checkout; compare the diff and failing-then-passing tests."),
    ("Creative production",r"multimodal|video|vision|image","Compare a caption or storyboard against the same approved brand brief and source images."),
]


def path(directory):
    return Path(directory)/"jesus_research"/"daily-intake.json"


class ReleaseText(HTMLParser):
    """Keep document headings and body paragraphs; omit menus and scripts."""
    def __init__(self):
        super().__init__()
        self.active=False
        self.tag=""
        self.buffer=[]
        self.blocks=[]

    def handle_starttag(self,tag,attrs):
        if tag in {"main","article","h1"}:self.active=True
        if self.active and tag in {"h2","h3","p","li"}:
            self.tag=tag;self.buffer=[]

    def handle_data(self,value):
        if self.tag:self.buffer.append(value)

    def handle_endtag(self,tag):
        if tag==self.tag:
            block=" ".join(" ".join(self.buffer).split())
            if len(block)>=45:self.blocks.append(block)
            self.tag=""
        if tag in {"main","article"}:self.active=False


def fetch(source,url):
    with httpx.stream("GET",url,headers={"User-Agent":"SDC-Atlas-Research/1"},timeout=8) as response:
        response.raise_for_status()
        body=bytearray()
        for chunk in response.iter_bytes():
            body.extend(chunk)
            if len(body)>2_500_000:raise ValueError("Feed too large")
    if source in PDS_SOURCES:
        parser=ReleaseText()
        parser.feed(body.decode("utf-8",errors="replace"))
        matches=[b for b in parser.blocks if re.search(PDS_SOURCES[source][2],b,re.I)]
        return [(" ".join(matches)[:1200],url,"")] if matches else []
    if source.endswith("release notes"):
        parsed=ReleaseText();parsed.feed(body.decode("utf-8",errors="replace"))
        blocks=[b for b in parsed.blocks if any(re.search(t[1],b,re.I) for t in TRACKS)]
        return [(b,url,"") for b in blocks[:12]]
    if source.startswith("arXiv"):
        if b"<!ENTITY" in body.upper():raise ValueError("Unexpected XML declaration")
        channel=ET.fromstring(body).find("{*}channel")
        if channel is None:raise ValueError("Missing RSS channel")
        return [(str(item.findtext("{*}title") or ""),item.findtext("{*}link") or "",item.findtext("{*}pubDate") or "")
                for item in channel.findall("{*}item")][:150]
    return [(("(prerelease) " if r.get("prerelease") else "")+str(r.get("name") or r["tag_name"])+" · "+str(r.get("body") or "")[:1000],r["html_url"],r.get("published_at",""))
            for r in json.loads(body) if not r.get("draft")]


def refresh(directory,now=None):
    now=now or datetime.now(timezone.utc)
    target=path(directory)
    with file_transaction(target):
        state=jesus_pins.read(target)
        if state.get("next","")>now.isoformat():return
        entries=state.setdefault("entries",{})
        checks=state.setdefault("sources",{})
        for name,url in SOURCES.items():
            if checks.get(name,{}).get("ok","")[:10]==now.date().isoformat():continue
            try:
                rows=fetch(name,url)
                if not rows and not name.startswith("arXiv"):raise ValueError("Empty feed")
                for description,link,published in rows:
                    if link!=url and not link.startswith(("https://github.com/","https://arxiv.org/","http://arxiv.org/")):continue
                    identity=name+link+(description if name.endswith("release notes") else "")
                    key=hashlib.sha256(identity.encode()).hexdigest()[:12]
                    cleaned=" ".join(description.split())
                    track=next((t for t in TRACKS if re.search(t[1],cleaned,re.I)),None)
                    if not track and name.startswith("arXiv"):continue
                    fingerprint=hashlib.sha256(cleaned.encode()).hexdigest()
                    previous=entries.get(key,{})
                    if previous.get("fingerprint")==fingerprint:continue
                    revisions=previous.get("revisions",[])
                    if previous and previous["title"]!=cleaned[:220]:
                        revisions=(revisions+[dict(title=previous["title"],seen=previous["seen"])])[-3:]
                    source_tests = {
                        "Stanford HELM":"Compare current and candidate models on the same project tasks, including a correction and an ambiguous match.",
                        "Datasette":"Inspect the release for a relevant data-handling change and test it on a synthetic catalog before adopting it.",
                        "Gemini SDK":"Compare a corrected multi-turn tool request against the existing assistant using the same records and expected final state.",
                        "OpenAI Codex":"Test the release on a small business code change, review the diff and compare time and regression results with the current build path.",
                        "Vega-Lite":"Compare an existing report and a prototype against the same grouped data, totals and labels.",
                    }
                    if name in PDS_SOURCES:
                        source_tests[name]="Compare the documented provider behavior with a saved delivery receipt and review how the office describes its state."
                    entries[key]=dict(excerpt=cleaned[:650],fingerprint=fingerprint,revisions=revisions,source=name,title=cleaned[:220],link=link.replace("http://arxiv.org","https://arxiv.org"),
                                      published=published,seen=now.isoformat(),topic=track[0] if track else "SDK update",
                                      test=source_tests.get(name) or (track[2] if track else "Check the release notes for a change relevant to a connected tool and replay its current workflow."))
                checks[name]={"ok":now.isoformat(),"status":"checked"}
            except (httpx.HTTPError,ValueError,ET.ParseError,KeyError,TypeError,ImportError):
                checks[name]={**checks.get(name,{}),"status":"unavailable"}
        state["entries"]=dict(sorted(entries.items(),key=lambda pair:pair[1]["seen"])[-300:])
        state["next"]=(now+timedelta(hours=24)).isoformat()
        from app.services.assistant_digest import update
        update(state,now.date().isoformat(),lambda:atomic_write_text(target,json.dumps(state)))
        atomic_write_text(target,json.dumps(state))
        logging.getLogger("uvicorn.error").info("Daily research index: %s/%s feeds checked; %s records; %s",
                sum(c.get("status")=="checked" for c in checks.values()),len(SOURCES),len(state["entries"]),state["digest"]["status"])


def overview(request,topic=""):
    require_studio(request)
    state=jesus_pins.read(path(request.app.state.data_dir))
    lines=["AI research"]
    for name,desc,link in FOUNDATIONS:lines.append(f"{name} · {desc}\n{link}")
    lines.append("Provider capability references\n"+"\n".join(name+" · "+url for name,url in DOCS.items()))
    checks=state.get("sources",{})
    lines.append("Daily intake\n"+"\n".join(name+" · "+checks.get(name,{}).get("status","awaiting first check")+
                    (" · last success "+checks[name]["ok"][:10] if checks.get(name,{}).get("ok") else "") for name in SOURCES))
    entries=sorted(candidates(state).items(),key=lambda p:(p[1]["seen"],p[1]["published"]),reverse=True)
    matches=[(key,r) for key,r in entries if not topic or jesus_pins.terms(topic)&jesus_pins.terms(r["topic"]+" "+r["title"]) or topic==key]
    for key,r in matches[:8]:
        lines.append(f"{key} · {r['source']} · {r['topic']}\n{r['title']}\n{r['link']}\nSuggested test: {r['test']}")
    return "\n\n".join(lines)


def start_trial(request,project,key):
    require_studio(request)
    research=candidates(jesus_pins.read(path(request.app.state.data_dir)))
    if key not in research:raise HTTPException(404,"Research entry unavailable.")
    entry=research[key]
    return jesus_pins.pin(request,project,entry["topic"]+" trial: "+entry["title"],entry["link"],entry["test"])


def trial(request,project,pin_id,case,baseline,candidate,evidence):
    target=jesus_pins.location(request,project)
    if not case.strip() or len(case)>120 or not evidence.strip() or len(evidence)>500:
        raise HTTPException(422,"Supply a distinct case and its measured result or test receipt.")
    with file_transaction(target):
        data=jesus_pins.read(target);row=data.get(pin_id)
        if not row:raise HTTPException(404,"Research pin unavailable.")
        cases=row.setdefault("trials",{})
        key=case.strip().casefold()
        result=dict(baseline=baseline,candidate=candidate,evidence=evidence)
        if key in cases and cases[key]!=result:raise HTTPException(409,"Use a distinct case or revision for a new result.")
        cases[key]=result
        atomic_write_text(target,json.dumps(data))
    return assessment(cases)


def assessment(cases):
    improved=sum(not r["baseline"] and r["candidate"] for r in cases.values())
    regressed=sum(r["baseline"] and not r["candidate"] for r in cases.values())
    n=len(cases)
    status=("Investigate the regressions." if regressed else "Recommend a reviewed change." if n>=5 and improved else "Collect more evidence.")
    return f"{n} distinct paired cases · {improved} improved · {regressed} regressed. {status}"


# Feed items are leads. A reviewed lesson or measured trial records any local conclusion.
SOURCE_BINS = {
    "Stanford HELM": "Research library / AI systems / Compare models",
    "Datasette": "Research library / Engineering / Import preview and recovery",
    "Vega-Lite": "Research library / Data analysis / Explain a metric",
}
TRACK_BINS = {
    "Search and memory": "Research library / Synthesis / Connect findings",
    "Tool reliability": "Research library / AI systems / Choose a tool",
    "Software development": "Research library / Engineering / Turn a failure into a test",
    "Creative production": "Research library / Creative production / Readable captions",
    "Research": "Research library / Evidence / Transfer to local work",
}


def reading_guide(item):
    """Derive a brief local reading guide even when a daily AI pass is unavailable."""
    if not item.get("seen"):
        return ""
    if item["source"] in PDS_SOURCES:
        return "Use this provider reference to interpret the delivery receipt before choosing a follow-up."
    by_topic={
        "Search and memory": "Use this item to investigate how the assistant retrieves a source or retains a correction.",
        "Tool reliability": "Use this item to investigate tool selection, duplicate requests or recovery after an interruption.",
        "Software development": "Use this item to identify a change that can be checked against an existing software test.",
        "Creative production": "Use this item to identify a change to compare against an approved creative brief.",
    }
    return by_topic.get(item["topic"],"Check the publisher's stated change against the version and workflow you use.")


def intake_view(directory,query="",offset=0):
    state=jesus_pins.read(path(directory))
    checks=state.get("sources",{})
    terms=jesus_pins.terms(query)
    results=[]
    for key,row in candidates(state).items():
        if terms and not terms & jesus_pins.terms(" ".join([row["title"],row["source"],row["topic"]])):
            continue
        origin=row["source"]
        dest=(PDS_SOURCES[origin][1] if origin in PDS_SOURCES else SOURCE_BINS.get(origin)) or TRACK_BINS.get(row["topic"]) or TRACK_BINS.get(origin)
        dest=dest or "Research library / Discovery / Track a release"
        results.append(dict(id=key,path=dest,source=origin,title=row["title"],url=row["link"],
                       published=row["published"],seen=row["seen"],test=row.get("suggested_test",row["test"]),interpretation=row.get("interpretation") or reading_guide(row),seed=not row["seen"]))
    results.sort(key=lambda row:(row["seen"],row["published"],row["id"]),reverse=True)
    return dict(digest=state.get("digest",{}),items=results[offset:offset+8],count=len(results),offset=offset,
                checks=[dict(name=name,status=checks.get(name,{}).get("status","awaiting first check"),
                             last_success=checks.get(name,{}).get("ok","")) for name in SOURCES])

def local_research_rows(directory,scope):
    """Read the last successful intake locally. The cache follows atomic file replacement."""
    target=path(directory)
    try:
        stat=target.stat()
    except FileNotFoundError:
        return ()
    return _indexed_intake(target,stat.st_ino,stat.st_mtime_ns,scope)


@lru_cache(maxsize=6)
def _indexed_intake(target,inode,modified,scope):
    state=jesus_pins.read(target)
    rows=[]
    for item in state.get("entries",{}).values():
        pds=PDS_SOURCES.get(item["source"])
        if scope=="pds" and not (pds and item["link"]==pds[0]):
            continue
        topic=(pds[1] if pds else SOURCE_BINS.get(item["source"])) or TRACK_BINS.get(item["topic"]) or "Research library / Discovery / Track a release"
        rows.append(dict(bin=topic,situation=item["title"],guidance="Unreviewed publisher lead. "+((item.get("interpretation") or reading_guide(item)) if scope=="sdc" else reading_guide(item))+" Trial: "+(item.get("suggested_test",item["test"]) if scope=="sdc" else item["test"]),
                         source=item["link"],kind="Research lead",seen=item["seen"]))
    return tuple(rows)


class DailyIndexWorker:
    """Run the read-only intake on installations without the owner-bound studio worker's research pass."""
    def __init__(self,directory):
        import threading
        self.directory=directory
        self.stop_event=threading.Event()
        self.thread=None

    def start(self):
        import threading
        enabled=setting("ATLAS_DAILY_RESEARCH",os.getenv("RENDER","false")).lower()=="true"
        if not enabled or os.getenv("DOORKS_ASSISTANT_OWNER_ID"):
            return
        self.stop_event.clear()
        self.thread=threading.Thread(target=self.run,daemon=True,name="daily-knowledge-index")
        self.thread.start()

    def run(self):
        while not self.stop_event.is_set():
            try:
                refresh(self.directory)
            except Exception:
                logging.getLogger("uvicorn.error").exception("Daily knowledge index unavailable")
            self.stop_event.wait(60)

    def stop(self):
        self.stop_event.set()
