"""Every setting: environment variables first, then the .env file in the config directory."""

import os
import re
from pathlib import Path


def config_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "flights-cli"


def env_file():
    """Lines of the .env file. Raises ValueError when it cannot be read."""
    path = config_dir() / ".env"
    try:
        return path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return []
    except UnicodeDecodeError:
        raise ValueError(f"{path} is not UTF-8 text") from None
    except OSError as e:
        raise ValueError(f"cannot read {path}: {e.strerror}") from None


def get(name):
    """Value of setting `name`, or '' when it is not set."""
    if name in os.environ:
        return os.environ[name].strip()
    for line in reversed(env_file()):  # the last assignment wins, as in a shell
        key, _, value = line.strip().removeprefix("export ").partition("=")
        if key.strip() == name:
            return value.strip().strip("'\"")
    return ""


def split_list(text):
    """'[a b]', '["a", "b"]' or 'a,b' -> ['a', 'b']."""
    text = text.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return [x for item in re.split(r"[,\s]+", text) if (x := item.strip("'\""))]


def get_list(name):
    return split_list(get(name))


def airport_groups():
    """FLIGHTS_GROUPS='HOME:[SEA PAE] HUBS:[LAS DEN]' -> {'HOME': ['SEA', 'PAE'], 'HUBS': ['LAS', 'DEN']}.
    Without brackets, a semicolon ends a group: 'HOME:SEA,PAE;HUBS:LAS,DEN'."""
    groups = re.findall(r"([^\s,;:\[\]]+)\s*:\s*(\[[^\]]*\]|[^;]*)", get("FLIGHTS_GROUPS").upper())
    return {name: codes for name, text in groups if (codes := split_list(text))}
