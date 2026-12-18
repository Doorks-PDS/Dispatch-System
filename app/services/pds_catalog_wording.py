"""Apply reviewed office wording to one verified existing catalog part."""
import re
from difflib import SequenceMatcher

from app.routers.data import _parts_path, _read_parts_catalog
from app.services.moses_pds_parts import _guard
from app.services import catalog_requests as commands
from app.services.pds_catalog_guard import atomic_json, catalog_lock
from app.services.pds_conversation_tasks import ask, language_fields, review


def parse(message):
    """Common spoken requests also work when the language model is unavailable."""
    if replacement:=commands.replacement(message):
        return replacement
    msg = re.sub(r"^(?:hey[, ]+)?moses[, ]+", "", message, flags=re.I).strip(" .!?")
    spoken = re.search(r"(?:description of (?:the )?part[, ]+)?(?:i think (?:it.s|it is) (?:a |an )?)?([\w.-]+\s+[\w.-]*\d[\w.-]*)[, ]+(?:only )?(?:add|append|include) (?:the (?:word|phrase) )?(.+?)(?: to (?:it|that|the description))?$", msg, re.I)
    if spoken:
        return {"target":spoken[1].strip(), "words":spoken[2].strip(" ‘“”’\"'.")}
    patterns = (
        r"(?:add|append|put|include)\s+(?P<words>.+?)\s+(?:to|into|in|on)\s+(?:the\s+)?description\s+(?:of|for|on)\s+(?P<target>.+)",
        r"(?:add|append|put|include)\s+(?P<words>.+?)\s+(?:to|into|in|on)\s+(?P<target>.+?)(?:'s)?\s+description",
        r"(?:add|put)\s+(?:into|in|to)\s+(?:the\s+)?description\s+(?:of|for)\s+(?P<target>.+?)(?:[,:]\s*|\s+that (?:it is|it.s) (?:a |an )?)(?P<words>.+)",
        r"(?:update|edit|change)\s+(?:the\s+)?(?:description\s+(?:of|for)\s+)?(?P<target>.+?)(?:'s\s+description|\s+description)?\s+to\s+(?:include|add|mention)\s+(?P<words>.+)",
    )
    for pattern in patterns:
        match = re.search(pattern + r"$", msg, re.I)
        if match:
            return {key: value.strip(" ‘“”’\"'.") for key, value in match.groupdict().items()}
    target = re.search(r"(?:add (?:a |the )?description to|(?:edit|update|change) (?:the )?)(.+?)(?: in (?:the |our )?parts? list| part)$", msg,re.I)
    if target and re.search(r"\d",target[1]):
        return {"target":target[1].strip()}
    response = language_fields(
        "Extract an additive catalog description edit. Return JSON with target (manufacturer/model or the user's pointer), "
        "and words (only the exact phrase the user wants appended). Copy each from the message. "
        "Leave any missing field empty. Never invent a description or a model.", msg)
    return {k: v for k in ("target", "words") if isinstance(v := response.get(k), str)
            and v and v.casefold() in msg.casefold()}


def normalized(text):
    return re.sub(r'[^a-z0-9]', '', str(text or '').lower())


def matches(rows, target):
    target = re.sub(r'\b([a-z]{1,3})\s+(\d+)\b', r'\1\2', target, flags=re.I)
    terms = re.findall(r'[a-z0-9]+(?:[-./][a-z0-9]+)*', target.lower())
    models = [normalized(term) for term in terms if any(c.isdigit() for c in term)]
    brands = [term for term in terms if not any(c.isdigit() for c in term)
              and term not in {'the','part','number','model','sku','by','from','for','catalog','a','please'}]
    found = []
    for row in rows:
        model = normalized(row.get('part_number'))
        brand = re.findall('[a-z0-9]+', str(row.get('manufacturer','')).lower())
        if models:
            if not all(model.startswith(m) or m in [normalized(v) for v in re.findall(r'\w+', str(row.get('part_number','')))] for m in models):
                continue
            # A spoken manufacturer may be slightly misspelled. Use it to narrow the
            # model family, then show the saved spelling and SKU before committing.
            if brands and not all(any(b in word or SequenceMatcher(None,b,word).ratio() >= .77 for word in brand+[model]+re.findall(r'[a-z0-9]+',str(row.get('description','')).lower())) for b in brands):
                continue
        elif not terms or not all(term in (' '.join([str(row.get(k,'')) for k in ('part_number','manufacturer','description')])).lower()
                                  for term in brands) or not brands:
            continue
        found.append(row)
    fully_named = [r for r in found if normalized(target) == normalized(label(r))]
    return fully_named or found


def label(row):
    return ' '.join(str(row.get(k) or '').strip() for k in ('manufacturer','part_number')).strip()


def has_phrase(description, words):
    return bool(re.search(r'(?<!\w)'+re.escape(words)+r'(?!\w)', description, re.I))


def conversation(request, task, message, commit, pointer):
    _guard(request)
    fields = task['fields']
    path = _parts_path(request)
    with catalog_lock(path):
        catalog = _read_parts_catalog(path)
        rows = [r for r in catalog['items'] if r.get('id') and not r.get('catalog_archived')
                and r.get('active') is not False and not r.get('archived') and not r.get('deleted_at')
                and not r.get('inactive') and r.get('item_type','part') == 'part']
        by_id = {r['id']:r for r in rows}
        if commit:
            row = by_id.get(fields.get('id'))
            if not row or label(row) != fields.get('label') or sum(r['id']==row['id'] for r in rows)!=1:
                raise ValueError('That catalog record changed. Identify the part again.')
            words = fields['words']
            before = str(row.get('description') or '')
            if fields.get('replace'):
                if (before!=fields.get('before') or row.get('supplier')!=fields.get('supplier')
                        or not commands.safe_words(words)):
                    raise ValueError("The reviewed catalog details changed. Review the latest wording before saving.")
                row['description']=words
                atomic_json(path,catalog)
                task['catalog_changed']=row['id']
                return f"Updated {label(row)} in the Parts List. Saved description: {words}"
            if not has_phrase(before,words):
                row['description'] = before.rstrip() + (' — ' if before.strip() else '') + words
                atomic_json(path,catalog)
            task['catalog_changed'] = row['id']
            return f"{label(row)} is searchable by “{words}”. Saved description: {row['description']}"
    # Language interpretation and follow-up questions run outside the catalog lock.
    if commands.UNSAFE.search(message) or commands.OTHER.search(message):
        fields.clear()
        return ask(task,'restart','Give me one catalog model and its exact wording, or say cancel.')
    waiting = task.get('wait')
    if task.get('review'):
        correction = re.fullmatch(r'(?:actually[, ]+)?(?:use|make (?:it|that)|say|change it to) (.+?)(?: instead)?[.!]?',message,re.I)
        exact_words = re.search(r"\b(?:only |just )?(?:add|append|include) (?:only |just )?the (?:word|phrase) (.+?)(?: to it)?[.!]?$",message,re.I)
        if exact_words:
            fields.pop('replace',None)
            fields['words']=exact_words[1].strip(' “”.')
            waiting='corrected'
        elif correction:
            fields['words'] = correction[1].strip(' “”.')
            waiting = 'corrected'
    if waiting == 'part':
        choices = fields.get('choices', [])
        ordinal = re.fullmatch(r'(?:the )?(first|second|third|fourth|fifth|sixth|seventh|eighth)(?: one| option)?[.!]?',message,re.I)
        if ordinal:
            message = str('first second third fourth fifth sixth seventh eighth'.split().index(ordinal[1].lower())+1)
        choice = re.fullmatch(r'(?:option\s+|number\s+)?(\d+)[.)]?',message.strip(),re.I)
        if choice and 1 <= int(choice[1]) <= len(choices):
            fields['id'] = choices[int(choice[1])-1]
        else:
            term = re.sub(r"^(?:the (?:one )?from|from|the) ", "", message.strip(),flags=re.I)
            exact = [identifier for identifier in choices if identifier in by_id and normalized(term) in {
                normalized(by_id[identifier].get('part_number')),normalized(by_id[identifier].get('supplier')),
                normalized(label(by_id[identifier]))}]
            if not exact:
                # Dictated manufacturer names vary. A repeated exact SKU can
                # distinguish one of the already offered family variants.
                model_tokens = {normalized(word) for word in term.split() if any(c.isdigit() for c in word)}
                nearby = matches([by_id[i] for i in choices if i in by_id], term)
                exact = [r['id'] for r in nearby if normalized(r.get('part_number')) in model_tokens]
            if len(exact)==1:
                fields['id'] = exact[0]
            else:
                fields['target'] = term
                fields.pop('id',None)
    elif waiting == 'words':
        fields['words'] = message.strip(' “”.')
    elif waiting != 'corrected':
        parsed = parse(message)
        if parsed.get('target'):
            fields.clear()
        elif fields.get('replace') and not parsed.get('words'):
            fields.clear()
            return ask(task,'restart','Please give the model and complete new description again.')
        fields.update(parsed)
    target = fields.get('target','')
    pointing = re.fullmatch(r'(?:(?:this|the selected|that|selected)\s+(?:catalog\s+)?(?:part|item)|it|its)',target,re.I)
    if pointing and pointer:
        fields['id'] = pointer
    row = by_id.get(fields.get('id'))
    if not row:
        choices = matches(rows,target) if target and not pointing else []
        if fields.get('replace'):
            exact=commands.exact_sku(target).casefold()
            selected=[r for r in rows if exact in (str(r.get('part_number','')).casefold(),label(r).casefold())]
            if selected:
                choices=selected
            elif len(choices)==1:
                fields['choices']=[choices[0]['id']]
                return ask(task,'part','Is this the part? Reply with 1 or its exact model.\n1. '+label(choices[0]))
        if len(choices) == 1:
            row = choices[0]
        else:
            choices.sort(key=lambda r:(label(r).casefold(),str(r.get('supplier','')),r['id']))
            fields['choices'] = [r['id'] for r in choices[:8]]
            listing = '\n'.join(f"{i}. " + ' · '.join(str(v) for v in
                                (label(r), r.get('supplier'), r.get('description')) if v)
                                for i,r in enumerate(choices[:8],1))
            return ask(task,'part',('Which part? Reply with its number or full model.\n'+listing) if choices
                       else 'Which catalog part? Give me its manufacturer and model.')
    fields.update(id=row['id'],label=label(row))
    words = fields.get('words','').strip()
    if not words or len(words)>250:
        return ask(task,'words',f"What wording should I add to {label(row)}?")
    if fields.get("replace"):
        before=str(row.get("description") or "")
        if not commands.safe_words(words):
            return ask(task,'words','What should the complete new description say?')
        if before.strip()==words:
            task['finished']=True
            return f"{label(row)} already has that description."
        fields.update(before=before,supplier=row.get('supplier'))
        supplier=" · "+str(row["supplier"]) if row.get("supplier") else ""
        return review(task,f"Replace the full description of {label(row)}{supplier}?\nCurrent: {before or '(empty)'}\nProposed: {words}")
    if has_phrase(str(row.get('description') or ''), words):
        task['finished'] = True
        return f"{label(row)} already includes “{words}” in its catalog description."
    return review(task,f"Add “{words}” to {label(row)} in the Parts List?\nCurrent description: {row.get('description') or '(empty)'}")
