"""Narrow, exact normalisation of `docker compose config` output for envelope verification.

Only known Compose 5.x additions are accepted, each checked against its exact expected form:
the resolved secret (matched against a single original ${VAR:?required} placeholder), default
network and project-named volume blocks, `required: true` on depends_on, `mode: ingress` on
ports, and long-form volume syntax. Resource, security, command, image and healthcheck fields
are never touched. The resolved secret is never stored or returned.
"""
import copy
import re

PLACEHOLDER = re.compile(r"\$\{[A-Z_][A-Z0-9_]*:\?required\}")
SHORT_VOLUME = re.compile(r"([A-Za-z0-9_.-]+):(/[^:]+)")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _align_secret(original_value, actual_value):
    """Return the original text when the actual text equals it with only the placeholder filled in."""
    if not PLACEHOLDER.search(original_value):
        return actual_value
    require(len(PLACEHOLDER.findall(original_value)) == 1, "one placeholder per value only")
    parts = PLACEHOLDER.split(original_value)
    pattern = re.compile("(.+)".join(re.escape(p) for p in parts))
    match = pattern.fullmatch(actual_value)
    require(match is not None and match.group(1) != "", "resolved environment value differs outside the placeholder")
    return original_value


IMAGE_DEFAULT_KEYS = {"entrypoint": "Entrypoint", "command": "Cmd"}


def _normalize_image_defaults(name, orig, svc, image_defaults):
    """Accept entrypoint/command Compose copies from the image only when they equal the image's own."""
    for key, image_key in IMAGE_DEFAULT_KEYS.items():
        if key not in svc or key in orig:
            continue
        if svc[key] is None:
            svc.pop(key)  # Compose writes an explicit null when nothing is set
            continue
        require(image_defaults is not None and name in image_defaults,
                "image defaults required to verify copied entrypoint/command")
        require(svc[key] == image_defaults[name].get(image_key), "copied entrypoint/command differs from image")
        svc.pop(key)


def _normalize_service(orig, svc, name=None, image_defaults=None):
    _normalize_image_defaults(name, orig, svc, image_defaults)
    for key, value in orig.get("environment", {}).items():
        if isinstance(value, str) and key in svc.get("environment", {}):
            svc["environment"][key] = _align_secret(value, svc["environment"][key])
    if "networks" not in orig and svc.get("networks") == {"default": None}:
        svc.pop("networks")
    orig_deps = orig.get("depends_on", {})
    for dep_name, dep in svc.get("depends_on", {}).items():
        if "required" not in orig_deps.get(dep_name, {}) and dep.get("required") is True:
            dep.pop("required")
    for port, orig_port in zip(svc.get("ports", []), orig.get("ports", [])):
        if "mode" not in orig_port and port.get("mode") == "ingress":
            port.pop("mode")


def _normalize_default_blocks(original, actual):
    project = original["name"]
    if "networks" not in original and "networks" in actual:
        require(set(actual["networks"]) == {"default"}, "unexpected network block")
        entry = actual["networks"]["default"]
        require(entry.get("name") == f"{project}_default" and set(entry) <= {"name", "ipam"},
                "unexpected default network block")
        actual.pop("networks")
    if "volumes" in original and "volumes" in actual:
        for key, declared in original["volumes"].items():
            entry = actual["volumes"].get(key)
            require(entry is not None, "declared volume missing from resolved model")
            if declared == {}:
                require(entry == {"name": f"{project}_{key}"}, "unexpected volume name")
                actual["volumes"][key] = {}


def long_form_expected(original):
    """Expand short-form volume strings in the original to the long form Compose resolves."""
    result = copy.deepcopy(original)
    for svc in result["services"].values():
        if "volumes" not in svc:
            continue
        expanded = []
        for item in svc["volumes"]:
            if isinstance(item, str):
                m = SHORT_VOLUME.fullmatch(item)
                require(m is not None, "unsupported volume syntax in envelope model")
                item = {"type": "volume", "source": m.group(1), "target": m.group(2), "volume": {}}
            expanded.append(item)
        svc["volumes"] = expanded
    return result


def normalize_effective(original, actual, image_defaults=None):
    """Return the resolved model with only the known Compose additions removed or aligned.

    image_defaults maps service name -> {"Entrypoint": [...], "Cmd": [...]} from the image config.
    """
    require("services" in actual, "effective model has no services")
    work = copy.deepcopy(actual)
    require(set(work["services"]) == set(original["services"]), "service set differs")
    for name, svc in work["services"].items():
        _normalize_service(original["services"][name], svc, name, image_defaults)
    _normalize_default_blocks(original, work)
    return work
