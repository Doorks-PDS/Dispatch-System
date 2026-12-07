"""Detect repeated unchanged reads within a single model run."""
import asyncio
import hashlib
import json
from copy import copy
from functools import wraps

from app.services.assistant_activity import report


class RepeatedLookup(Exception):
    """The model retried an unchanged lookup after receiving a recovery hint."""


def guard(tools):
    memo = {}
    epoch = 0

    def wrap(tool):
        nonlocal epoch
        invoke = getattr(tool, "on_invoke_tool", None)
        if not callable(invoke) or not isinstance(getattr(tool,"name",None),str):
            return tool
        read = tool.name.startswith(("search_", "find_", "get_", "read_", "list_", "inspect_", "recall_", "browse_"))
        @wraps(invoke)
        async def checked(context, arguments):
            nonlocal epoch
            if not read:
                epoch += 1
                memo.clear()
                return await invoke(context,arguments)
            try:
                normalized = json.dumps(json.loads(arguments),sort_keys=True,separators=(",",":"))
            except (ValueError,TypeError):
                normalized = str(arguments)
            key=(epoch,tool.name,normalized)
            item=memo.setdefault(key,{"lock":asyncio.Lock(),"identical":0})
            async with item["lock"]:
                if item["identical"] >= 2:
                    report("Trying a different lookup")
                    if item.get("warned"):
                        raise RepeatedLookup()
                    item["warned"]=True
                    return ("The previous two calls returned the same evidence. Use that evidence, try a different "
                            "source or narrower identifier, or ask for the one missing detail. This lookup was skipped.")
                output=await invoke(context,arguments)
                digest=hashlib.sha256(str(output).encode()).digest()
                item["identical"]=item["identical"]+1 if item.get("last")==digest else 1
                item["last"]=digest
                return output
        guarded=copy(tool)
        guarded.on_invoke_tool=checked
        return guarded
    return [wrap(tool) for tool in tools]
