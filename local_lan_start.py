#!/usr/bin/env python3
"""Compose start for LOCAL_BARE_METAL_LAN: the LAN override and slice placement, verified before `up -d`.

The effective model is rendered on the SUT, where the secrets live. Only non-secret facts come back to the
Mac: service names, cgroup parents and published bindings. Those facts are checked before the platform
starts, and the running containers' bindings are checked again afterwards. Each platform publishes exactly
its own approved endpoint port, on the LAN address, and nothing else.
"""

import json

import local_lan_profile as lp

ENDPOINT_BINDINGS = 1

# Runs on the SUT as `python3 -c SCRIPT bench override base_json lan_address port`. It renders the base
# model, writes the LAN override (mode 0600, replaced atomically), renders the merged model, and prints
# only non-secret facts as JSON.
RENDER_SCRIPT = """\
import hashlib, json, os, subprocess, sys
bench, override_path, base_json, lan_address, port = sys.argv[1:6]
sys.path.insert(0, bench)
import local_lan_profile as lp
base = json.loads(base_json)
def render(argv):
    done = subprocess.run(argv + ["config", "--format", "json"], capture_output=True, text=True,
                          timeout=300, check=True)
    return json.loads(done.stdout)
text = lp.lan_override_text(render(base), lan_address, [int(port)])
temporary = override_path + ".tmp"
descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(descriptor, "w", encoding="utf-8") as fp:
    fp.write(text)
os.replace(temporary, override_path)
effective = render(base + ["-f", override_path])
facts = {}
for name, service in effective["services"].items():
    bindings = [{"host_ip": b.get("host_ip", ""), "published": str(b.get("published", "")),
                 "target": b.get("target")} for b in service.get("ports") or []]
    facts[name] = {"cgroup_parent": service.get("cgroup_parent"), "ports": bindings}
sys.stdout.write(json.dumps({"override_sha256": hashlib.sha256(text.encode()).hexdigest(),
                             "services": facts}, sort_keys=True))
"""


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def render_argv(spec, lan_address, endpoint_port):
    """The SUT command that renders and writes the override. Arguments are JSON, never shell text."""
    override = spec["lan_override"]
    return ["python3", "-c", RENDER_SCRIPT, override["bench_dir"], override["path"],
            json.dumps(spec["compose"]), lan_address, str(endpoint_port)]


def check_effective(summary, *, lan_address, endpoint_port, expected_services):
    """Refuse before `up` unless the merged model is exactly the approved shape."""
    services = summary.get("services")
    _require(isinstance(services, dict) and len(services) == expected_services,
             "effective model service count differs from the locked set")
    bindings = 0
    for name, facts in services.items():
        _require(facts.get("cgroup_parent") == lp.SLICE, f"{name} is outside the shared slice")
        for binding in facts.get("ports") or []:
            _require(binding.get("host_ip") == lan_address, f"{name} publishes outside the LAN address")
            _require(binding.get("published") == str(endpoint_port), f"{name} publishes an unapproved port")
            bindings += 1
    _require(bindings == ENDPOINT_BINDINGS, "the endpoint must be published exactly once")
    return {"services": len(services), "endpoint_bindings": bindings}


def start_argv(spec, override_path):
    """`up -d` with the LAN override as the last compose file. Never `down`, `rm` or `-v`."""
    return spec["compose"] + ["-f", override_path, "up", "-d"]


def check_runtime_bindings(inspected, *, lan_address, endpoint_port):
    """`docker inspect` NetworkSettings.Ports for each running container, read after start."""
    _require(isinstance(inspected, list), "runtime bindings must be a list")
    bindings = 0
    for ports in inspected:
        for key, mappings in (ports or {}).items():
            if not mappings:
                continue
            for mapping in mappings:
                host = mapping.get("HostIp", "")
                _require(host == lan_address, "a running container publishes outside the LAN address")
                _require(str(mapping.get("HostPort")) == str(endpoint_port),
                         "a running container publishes an unapproved port")
                bindings += 1
    _require(bindings == ENDPOINT_BINDINGS, "the endpoint must be bound exactly once at runtime")
    return {"endpoint_bindings": bindings}


def check_native_listener(listing, *, lan_address, endpoint_port):
    """`ss -ltnH` output: the native service must listen on the LAN address only, never a wildcard."""
    suffix = f":{endpoint_port}"
    matches = [line.split()[3] for line in listing.splitlines()
               if len(line.split()) >= 4 and line.split()[3].endswith(suffix)]
    _require(matches == [f"{lan_address}:{endpoint_port}"],
             "the native service must listen on the LAN address and only there")
    return {"listen": matches[0]}
