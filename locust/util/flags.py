import os

# ConfigArgParse converts every other LOCUST_* variable into an option value, and
# it recognises exactly these spellings of "off". Flags that are consulted before
# the parser exists (locust/__init__.py runs on import) have to accept the same
# words, or LOCUST_HEADLESS=false and LOCUST_SKIP_MONKEY_PATCH=0 mean the opposite
# of each other.
FALSY_VALUES = ("", "0", "false", "no", "off")


def env_flag(name: str) -> bool:
    """Whether an environment variable is set to a truthy value.

    Unset, empty and the ConfigArgParse spellings of "off" are False. Everything
    else is True, so the documented `NAME=1` style keeps working for people who
    only ever set the variable to switch it on.
    """
    return os.getenv(name, "").lower() not in FALSY_VALUES
