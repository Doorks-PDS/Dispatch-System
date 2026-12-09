"""Exercise numbered Atlas follow-ups through persisted chats, using local routes only."""
import itertools
import os
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from test_business_assistants_710 import studio_chat


def check():
    os.environ.pop("OPENAI_API_KEY", None)
    os.environ["DOORKS_ASSISTANT_OWNER_ID"] = "owner"
    subjects = ("the PDS office", "our PDS door service office", "the Doorks office", "our PDS dispatch team",
                "the Doorks dispatch office", "our Doorks door service company", "the field service office in Doorks", "our PDS service team")
    goals = ("workflow", "automation", "workflow for two jobs at one site", "workflow across several return visits",
             "office workflow across two teams", "workflow with multiple estimates", "workflow for new dispatches", "workflow for site-specific repairs")
    openings = ("What would you recommend for", "What can we improve about", "Where would you recommend improving", "What do you recommend to automate")
    followups = ("go ahead with step {} and lmk", "review step {}, please", "okay, start with step {}", "check item {}",
                 "let’s do step {}", "please go ahead with step {}")
    scopes = (("1","Dispatch intake saves"), ("two","separate confirmation"), ("3","incoming quantities"))
    cases = list(itertools.product(openings, subjects, goals, followups, scopes))
    random.Random(731).shuffle(cases)
    with tempfile.TemporaryDirectory() as root:
        os.environ["DOORKS_DATA_DIR"] = root
        from main import app
        request = SimpleNamespace(app=app, session={"active_platform":"sdc"}, scope={"type":"http","app":app})
        for opening, subject, goal, followup, (number, expected) in cases[:2048]:
            send = studio_chat(request)
            question = f"{opening} {subject} {goal}?"
            assert "1. Review dispatch" in send(question)["answer"], question
            action, turn = followup.format(number), uuid4().hex
            result = send(action, turn)["answer"]
            assert expected in result and "Missing route" not in result, (action, result)
            assert send(action, turn)["answer"] == result
    print("2048 distinct saved Atlas conversations, 4096 turns and 2048 retry checks passed.")


if __name__ == "__main__":
    check()
