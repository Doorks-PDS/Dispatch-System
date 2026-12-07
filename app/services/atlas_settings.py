"""Atlas connection settings also accept previously configured deployment keys."""
import os


def setting(key, default=None):
    if key in os.environ:
        return os.environ[key]
    return os.environ.get(key.replace("ATLAS_","JESUS_",1),default)


def required(key):
    value=setting(key)
    if value is None:
        raise KeyError(key)
    return value


def chat_model(workspace):
    shared=os.getenv("DOORKS_MOSES_MODEL","gpt-4.1-mini")
    return setting("ATLAS_CHAT_MODEL",shared) if workspace=="sdc" else shared
