"""Vary repeated clarification without replaying actions or collecting transcripts."""
import hashlib
import json
import re
from pathlib import Path

from app.services.file_transaction import atomic_write_text, file_transaction

STUCK = re.compile(
    r"\b(?:going (?:around )?in circles|stuck in a loop|(?:stop|you keep) "
    r"(?:repeating|asking (?:me )?(?:that|the same question))|already "
    r"(?:told|answered) (?:you|that))[\s.!?,]*$", re.I)
READ_BACK = re.compile(r"\b(?:repeat|again please|read (?:it|that) back|what was the question)\b", re.I)
PROTECTED = ("reception_practice","internal_lookup","assistant_review", "task_decision", "field_draft", "clarification", "studio_form",
             "document_cards", "action_proposals", "invoice_editor", "standalone_estimate", "standalone_invoice", "sick_call")


def complaint_only(text):
    match=STUCK.search(text)
    if not match:
        return False
    # Keep a new ticket number, address, or correction even when it precedes the complaint.
    prefix=text[:match.start()].casefold().replace("’","'")
    filler={"we","we're","you","you're","i","i'm","it","it's","this","that","is","are","am","feels","like","think",
            "just","still","really","again","yeah","hey","okay","ok","look","sorry","please","honestly","keep","keeps"}
    return all(word in filler for word in re.findall(r"[\w']+",prefix))


def path_for(request, payload):
    thread = payload.saved_thread or getattr(payload.task_context, "thread", "")
    folder = getattr(request.app.state, "data_dir", None)
    if not thread or not folder:
        return None
    identity = "/".join((request.session["active_platform"], str(request.state.auth_user["id"]), thread))
    return Path(folder) / "assistant_teaching" / "question_state" / (hashlib.sha256(identity.encode()).hexdigest()+".json")


def topic_for(result):
    if any(result.get(key) for key in PROTECTED):
        return ""
    answer = str(result.get("answer", "")).strip().lower()
    if len(answer) > 750 or "?" not in answer:
        return ""
    question = answer.split("?", 1)[0].split("\n")[-1]
    if result.get("choose_project") or "which connected project" in question:
        return "project"
    if re.search(r"\b(?:which|what|where|when|who|can you give)\b", question):
        if re.search(r"\b(?:visit|ticket|job number)\b", question):
            return "ticket"
        if re.search(r"\b(?:customer|address|detail|invoice|estimate|contact|location|crew|job|date|name|number)\b", question):
            return "details"
    return ""


def visit_choices(request,payload):
    from app.services.pds_conversation_tasks import conversation_file, visible_job
    if not payload.task_context:
        return []
    path=conversation_file(request,payload.task_context.thread)
    task=(json.loads(path.read_text()).get("task") or {}) if path.exists() else {}
    refs=re.findall(r"#(\d{4}-\d+|\d{6})\b",task.get("last_question",""))
    store=getattr(request.app.state,"calendar_store",None)
    choices=[]
    for ref in dict.fromkeys(refs):
        job=store.get_by_job_number(ref) if store else None
        if job and visible_job(request,job):
            detail=job.get("address") or job.get("customer") or ""
            choices.append({"label":f"#{ref} · {detail}","text":ref})
    return choices[:6]


def alternative(request, topic, attempts, payload):
    if request.session["active_platform"] == "sdc":
        if topic == "project":
            from app.services.jesus_studio import projects
            names = "\n".join(f"{name} · {repo}" for name, repo in projects().items())
            prompt = ("Here are the connected projects. Which one should receive your work?" if attempts == 1
                      else "You can say “keep it here” to leave your brief in this chat, or pick a project below.")
            return {"answer": prompt + "\n" + names}
        return {"answer": ("What should the finished result look like? One example is enough." if attempts == 1
                            else "We can return to that detail later. Which part would you like to work on next?")}
    cancel = {"label": "Cancel this task", "text": "cancel this task"}
    if topic == "ticket":
        prompt = ("I’m missing the exact visit. You can give me the street number and customer together, or open the ticket from the calendar."
                  if attempts == 1 else "Let’s use the ticket itself. Open the calendar, select the visit and continue from its ticket.")
        response={"answer":prompt,"navigation":[{"target":"calendar","label":"Open calendar"}]}
        if choices:=visit_choices(request,payload):
            response.update(answer="Which of these visits should I use? Tap the address that matches.",task_choices=choices)
        return response
    prompt = ("Give me the detail in your own words, or change the request." if attempts == 1
              else "You can cancel this task and start fresh. Your saved business records are still available.")
    return {"answer": prompt, "task_choices": [cancel]}


def repair(request, payload, run):
    path = path_for(request, payload)
    if not path:
        return run()
    turn = payload.saved_turn or payload.task_context.turn
    with file_transaction(path):
        state = json.loads(path.read_text()) if path.exists() else {}
        if state.get("question") and complaint_only(payload.message):
            attempts = state.get("attempts", 0) + int(state.get("turn") != turn)
            response = alternative(request, state["topic"], attempts, payload)
            if state.get("choose_project"):
                response["choose_project"] = True
            if payload.task_context:
                response["task_version"] = payload.task_context.version
            atomic_write_text(path, json.dumps(dict(state, attempts=attempts, turn=turn)))
            return dict(response, workspace=request.session["active_platform"], read_only=True, dialogue_recovery=True, recovery_topic=state["topic"])
        result = run()
        if result.get("social_turn"):
            return result
        topic = topic_for(result)
        if not topic:
            path.unlink(missing_ok=True)
            return result
        question = " ".join(result["answer"].lower().split())
        digest = hashlib.sha256(question.encode()).hexdigest()
        # Two different phrasings can ask for the very same identifier.
        # New candidate lists are progress and should be shown as returned.
        same_identifier = topic in {"ticket","project"} and state.get("topic")==topic and not any(
            marker in result["answer"] for marker in ("#", " · ", "1.", "\n-"))
        repeated = state.get("question") == digest or same_identifier
        attempts = state.get("attempts", 0) if repeated else 0
        if repeated and state.get("turn") != turn and not READ_BACK.search(payload.message):
            attempts += 1
            recovery = alternative(request, topic, attempts, payload)
            if result.get("task_choices"):
                recovery.pop("task_choices", None)
            result = {**result, **recovery, "dialogue_recovery": True, "recovery_topic": topic}
            if result.get("display_answer"):
                result["display_answer"] = result["answer"]
        # Keep only a fingerprint and coarse category for this user and thread.
        atomic_write_text(path, json.dumps(dict(question=digest, topic=topic, turn=turn,
            attempts=attempts, choose_project=bool(result.get("choose_project")))))
        return result
