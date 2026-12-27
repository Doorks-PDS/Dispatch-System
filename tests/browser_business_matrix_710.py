"""Run multi-turn scenarios via the real chat composer in local Chromium."""
import argparse
import asyncio
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
from urllib.request import build_opener, ProxyHandler

from playwright.async_api import async_playwright
from browser_business_assistants_710 import FIXTURE_SERVER, SEED

SERVER=FIXTURE_SERVER.replace("uvicorn.run(",SEED+"\nuvicorn.run(")
PDS_BINS=["morning shift handoff","partial shipment outstanding PO","spoken detail caller corrected street","interrupted invoice","multi-visit labor"]
SDC_BINS=["stage commit and push","verify the deployed commit","tool selection and arguments","build an operating assistant","campaign publication receipt"]
BUSINESSES=["a cabinet shop","a garage door business","a hair salon","a repair company","a small manufacturer","a retail shop"]
OBJECTS=["hinge","closer","operator","pivot","handle","door"]
GREETINGS=["Good morning!","How are you doing today?","Hello Moses!","Hey!"]


HANDOFFS = ["What should we tackle first today?", "What's on our plate this morning?",
            "Can I get an office briefing?", "Give me the morning handoff"]
FILTERS = ["Show me invoices", "What about billing?", "Just invoices", "Focus on our invoices"]
PICKS = ["Open the first ticket", "Tell me about the first one", "Use the first job", "First"]
REASONS = ["What does it need?", "Why that one?", "What's holding it up?", "What should we do next?"]
TYPES = ["clinic", "school", "bakery", "office", "warehouse", "plant", "lab", "hotel"]
SITES = ["Pine", "Maple", "Orange", "Valley", "Lake", "Hill", "Oak", "Cedar", "Elm", "River"]
STREETS = ["Market Street", "West Avenue", "Center Road", "East Way", "Commerce Drive"]
DETAILS = ["It started this morning.", "The manager will meet the technician.", "Use the north entrance.",
           "A technician was here last month.", "The site is open until five."]
BRIEFS = ["The owner wants to see unfinished work from a phone.", "The team already tracks it on paper.",
          "They lose time copying details between jobs.", "I'd like the office to see what changed.",
          "We have two people doing the same data entry.", "The team needs to hand off work between shifts."]
REQUIREMENTS = ["follow-ups", "dispatch intake", "parts orders", "booking changes", "customer requests", "late orders"]
# Generate independently phrased follow-ups, including terse selections, corrections and interruptions.
def variant(seq, n):
    return seq[n % len(seq)]


def scenario(platform, i):
    k, scene = divmod(i, 6)
    opening, group, select, explain = next(itertools.islice(itertools.product(HANDOFFS, FILTERS, PICKS, REASONS),
                                                             k % 256, None))
    site = variant(SITES,k) + " " + variant(TYPES,k//len(SITES)).title()
    address = f"{300+i} {variant(STREETS,k)}"
    detail = variant(DETAILS,k)
    if platform=="pds":
        if scene==0:
            return [(opening,"office handoff"),(group,"Invoices to prepare"),(select,"1226-910"),
                    (explain,"field notes"),("Draft an invoice for that job","Handoff Fixture")]
        if scene==1:
            return [(f"Create a new job for the customer {site} at the address {address}. The {variant(OBJECTS,k)} needs service. {detail}",site),
                    (f"Actually the address is {i+1700} Example Way and the contact is Dana.",f"{i+1700} Example Way"),
                    ("Before I confirm, what are you going to change?",site),("Cancel this task","cancel")]
        if scene==2:
            return [("Create an invoice.","customer"),("What are the jobs that have the status complete? Let me choose from there.","completed"),
                    ("Option 1","Handoff Fixture"),("Cancel this task","cancel"),(opening,"office handoff"),(group,"Invoices to prepare")]
        if scene==3:
            return [(variant(GREETINGS,k),"mind"),("I need to do my completion form.","visit"),
                    (variant(["We're going in circles","You keep asking me that","I'm stuck in a loop"],k//4),"exact visit"),
                    ("You're going in circles","calendar"),("Cancel this task","cancel"),(opening,"office handoff")]
        if scene==4:
            return [(f"Search the bins for {variant(PDS_BINS,k)}","Connected through"),
                    (opening,"office handoff"),(group,"Invoices to prepare"),(select,"1226-910")]
        return [(f"Create a new job for the customer {site} at the address {address}. The {variant(OBJECTS,k+1)} needs service.",site),
                ("Before I confirm, what are you going to change?",site),("Cancel this task","cancel"),
                ("I need to do my completion form.","visit"),("We're going in circles","exact visit")]
    title = variant(BUSINESSES,k+scene)
    context = variant(BRIEFS,k//len(BUSINESSES))
    topic = variant(REQUIREMENTS,k//3)
    if scene in {0,1}:
        return [(f"I'm thinking out loud here. I want to design software for {title}. {context} Help me figure out the first workflow.","business software brief"),
                (f"Actually, add a business assistant to own {topic} for the {site} account.",site),
                ("Where did we leave off?",site),("Hand this off to Codex","connected project"),("pilot","example/pilot")]
    if scene==2:
        return [(f"Search the bins for {variant(SDC_BINS,k)}","Connected through"),
                ("How do I connect Render?","ATLAS_CLIENT_RENDER_SERVICES"),("Check Render for pilot","unavailable for pilot"),
                ("Check OpenAI for pilot","unconfigured")]
    if scene==3:
        return [(f"Plan an app for {title}. {context}","business software brief"),
                (f"The dispatcher needs to assign a service request for {site}.",site),
                ("Hand this off","connected project"),("Keep it here","working brief"),("Show the brief",site)]
    if scene==4:
        return [(variant(["Hello Atlas","Good morning!","How are you doing?","Hello"],k),""),
                (f"Search the web for {title} customer service software","unavailable"),
                ("Plan software for "+title+". "+context,"business software brief"),
                (f"Include an operating assistant to check {topic} for {site}.",site)]
    return [(f"Map out a system for {title}. {context}","business software brief"),
            (f"Include {topic} for {site}.",site),("Hand this off to Codex","connected project"),
            ("We're going in circles","connected projects"),("keep it here","working brief"),("Show the brief",site)]


async def drive(base,args,cases=scenario):
    counts={p:{"conversations":0,"turns":0,"failed":0} for p in ("pds","sdc")}
    fingerprints={"pds":set(),"sdc":set()}
    failures=[]
    async with async_playwright() as pw:
        browser=await pw.chromium.launch(executable_path=args.chrome,args=["--no-sandbox"])
        async def worker(platform,offset):
            ctx=await browser.new_context(viewport={"width":390 if offset%2==0 else 1260,"height":844})
            assert (await ctx.request.post(base+"/auth/login",data={"username":"officeqa","password":"localtest-only-662"})).ok
            assert (await ctx.request.post(base+"/auth/login-pin",data={"pin":"8341"})).ok
            if platform=="sdc":assert (await ctx.request.post(base+"/platforms/switch",data={"platform":"sdc"})).ok
            page=await ctx.new_page()
            await page.add_init_script("window.confirm=()=>true")
            await page.goto(base+"/ui",wait_until="domcontentloaded")
            await page.locator("#workspaceMosesBubble").click()
            for i in range(args.start+offset,args.start+args.per_assistant,args.lanes):
                await page.evaluate("() => [...document.querySelectorAll('button')].find(b=>b.title==='Start a fresh conversation without changing any records').click()")
                words=cases(platform,i)
                for index,(text,expected) in enumerate(words):
                    try:
                        await page.wait_for_function("!document.querySelector('#workspaceMosesPanel .moses-send').disabled",polling=15,timeout=10000)
                        async with page.expect_response(lambda r:r.url.endswith("/doorks-assistant/chat") and r.request.method=="POST",timeout=12000) as event:
                            await page.evaluate("""text=>{const input=document.querySelector('#mosesChatMessage');
                              input.value=text;input.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('#workspaceMosesPanel .moses-send').click()}""",text)
                        response=await event.value
                        data=await response.json()
                        counts[platform]["turns"]+=1
                        assert response.ok and data.get("answer","").strip() and expected.casefold() in data.get("answer","").casefold(),str(data.get("answer",data))[:420]
                        if text.casefold()=="keep it here":
                            assert not data.get("assistant_review") and not data.get("proposal"), "Unexpected project handoff"
                        await page.wait_for_function("!document.querySelector('#workspaceMosesPanel .moses-send').disabled",polling=15,timeout=12000)
                        rendered=await page.locator('.moses-chat-line[data-author="moses"]').last.get_attribute("aria-label")
                        assert rendered and len(rendered.split(": ",1)[-1].strip())>1, "Missing rendered assistant reply"
                    except Exception as exc:
                        counts[platform]["failed"]+=1
                        if len(failures)<30:failures.append([platform,i,index,text,str(exc)[:450]])
                        if args.per_assistant<=12:print("FAIL",failures[-1],flush=True)
                        break
                else:
                    counts[platform]["conversations"]+=1
                    fingerprints[platform].add(hashlib.sha256(json.dumps(words).encode()).hexdigest())
                if i and i%100==offset and offset==0:print(platform,i,counts[platform],flush=True)
            await ctx.close()
        await asyncio.gather(*(worker(p,i) for p in counts for i in range(min(args.lanes,args.per_assistant))))
        await browser.close()
    report=dict(counts=counts,distinct_transcripts={p:len(s) for p,s in fingerprints.items()},sample_failures=failures)
    print(json.dumps(report),flush=True)
    if args.report:Path(args.report).write_text(json.dumps(report,indent=2))
    return not failures


def main(cases=scenario,server=SERVER):
    parser=argparse.ArgumentParser()
    parser.add_argument("--chrome")
    parser.add_argument("--start",type=int,default=0)
    parser.add_argument("--per-assistant",type=int,default=400)
    parser.add_argument("--lanes",type=int,default=2)
    parser.add_argument("--report")
    args=parser.parse_args()
    repo=Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="business-browser-") as work:
        root=Path(work)
        shutil.copy2(repo/"main.py",root/"main.py")
        for name in ("app","templates","static"):(root/name).symlink_to(repo/name,target_is_directory=True)
        (root/"server.py").write_text(server)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        base=f"http://127.0.0.1:{port}"
        env={k:os.environ[k] for k in ("PATH","HOME","LANG","LD_LIBRARY_PATH","VIRTUAL_ENV") if k in os.environ}
        env.update(DOORKS_DATA_DIR=str(root/"data"),NO_PROXY="127.0.0.1,localhost")
        proc=subprocess.Popen([sys.executable,"server.py",str(port)],env=env,cwd=root)
        try:
            import time
            for _ in range(120):
                if proc.poll() is not None:raise RuntimeError("Test server exited")
                try:
                    with build_opener(ProxyHandler({})).open(base+"/health",timeout=1):break
                except OSError:time.sleep(.15)
            else:raise RuntimeError("Test server unavailable")
            return asyncio.run(drive(base,args,cases))
        finally:
            proc.terminate()
            proc.wait(timeout=15)

if __name__=="__main__":sys.exit(0 if main() else 1)
