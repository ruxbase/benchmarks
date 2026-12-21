"""Private LAN campaign configuration, loaded from a local file that is never committed.

Set RUXBASE_LAN_CONFIG to the JSON file. Required keys are listed in REQUIRED_KEYS. The file holds
the SUT host, origin, remote root, compose project names and container id prefixes. No default
values exist, so a run without its configuration fails before touching any host.
"""
import json
import os
from pathlib import Path

ENV_VAR = "RUXBASE_LAN_CONFIG"
REQUIRED_KEYS = ("host", "origin", "lan_address", "remote_root", "projects", "app_containers")
REVISIONS = ("baseline", "candidate")


class ConfigError(ValueError):
    pass


def load(path=None):
    """Return the validated configuration mapping. Raises ConfigError when it is absent or incomplete."""
    location = Path(path or os.environ.get(ENV_VAR, "")).expanduser()
    if not str(location) or not location.is_file():
        raise ConfigError(f"set {ENV_VAR} to a local LAN configuration file")
    data = json.loads(location.read_text(encoding="utf-8"))
    missing = [key for key in REQUIRED_KEYS if key not in data]
    if missing:
        raise ConfigError("LAN configuration is missing: " + ", ".join(missing))
    for table in ("projects", "app_containers"):
        if set(data[table]) != set(REVISIONS):
            raise ConfigError(f"{table} must name exactly {', '.join(REVISIONS)}")
    return data
