"""Replay isolated multi-turn Atlas conversations without external providers."""
import itertools
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.routers.doorks_assistant import Message, saved_chat
from app.services.jesus_threads import history
from app.services.jesus_forms import TEMPLATES


def check():
    os.environ.pop("OPENAI_API_KEY",None)
    os.environ["DOORKS_ASSISTANT_OWNER_ID"]="studio-fixture"
    count=0
    with tempfile.TemporaryDirectory() as folder:
        app=SimpleNamespace(state=SimpleNamespace(data_dir=folder))
        greetings=["Hey Atlas", "Good morning!", "How are you doing?", "Hello"]
        searches=["Search the web for", "Look up online", "Google", "Research online:"]
        requests=["Create a", "Can you create a", "Could you please design a", "Atlas, build me a"]
        for greeting,search,phrase,title in itertools.product(greetings,searches,requests,TEMPLATES):
            thread=uuid4().hex
            def turn(text):
                r=SimpleNamespace(session={"active_platform":"sdc"},app=app,
                    state=SimpleNamespace(auth_role="office_admin",auth_user={"id":"studio-fixture"}))
                r.scope={"type":"http","app":app}
                msg=Message(message=text,saved_thread=thread,saved_turn=uuid4().hex)
                result=saved_chat(msg,r)
                assert saved_chat(msg,r)["answer"]==result["answer"]
                return result,r
            answer,_=turn(greeting)
            assert answer.get("read_only"),(greeting,answer)
            answer,_=turn(f'{search} public accessibility guidelines')
            assert "unavailable" in answer["answer"],(search,answer)
            answer,r=turn(f'{phrase} {title} form')
            assert answer.get("studio_form",{}).get("fields")==TEMPLATES[title],(phrase,title,answer)
            saved=history(r,thread)
            assert len(saved["turns"])==3 and saved["turns"][0]["question"]==greeting
            assert saved["turns"][-1]["studio_form"]["title"]==title
            count+=1
    print(f'{count} distinct studio conversations, {3*count} turns plus {3*count} retry checks passed.')

if __name__=="__main__":check()
