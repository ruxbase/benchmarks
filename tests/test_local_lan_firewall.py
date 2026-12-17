"""Behavioural tests for scripts/local-lan/sut-firewall-rules.sh.

Real iptables and ufw are root-only and are not used here. Fake binaries keep
their state in a JSON file, so the script's exact command sequence, idempotency,
fail-closed behaviour and rollback can be checked on any machine. The addresses
are documentation-range values, not the owner's LAN.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "local-lan" / "sut-firewall-rules.sh"
MAC = "192.0.2.10"
SUT = "192.0.2.20"
LAN_IF = "eth-test"
UNRELATED = "-p tcp --dport 9999 -j RETURN"

FAKE_IPTABLES = """#!{py}
import json, os, sys
STATE = os.environ["FAKE_STATE"]
def load():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {{"chains": {{"DOCKER-USER": []}}, "ufw": []}}
def save(state):
    json.dump(state, open(STATE, "w"), indent=1)
state = load()
op, chain, spec = sys.argv[1], sys.argv[2], " ".join(sys.argv[3:])
rules = state["chains"].get(chain)
if op == "-S":
    if rules is None:
        sys.exit(1)
    print("-N " + chain)
    for rule in rules:
        print("-A " + chain + " " + rule)
    sys.exit(0)
if rules is None:
    sys.exit(1)
if op == "-C":
    sys.exit(0 if spec in rules else 1)
if op == "-I":
    rules.insert(0, spec)
    save(state)
    sys.exit(0)
if op == "-D":
    if spec in rules:
        rules.remove(spec)
        save(state)
        sys.exit(0)
    sys.exit(1)
if op == "-L":
    for number, rule in enumerate(rules, 1):
        print(number, rule)
    sys.exit(0)
sys.exit(2)
"""

FAKE_UFW = """#!{py}
import json, os, sys
STATE = os.environ["FAKE_STATE"]
state = json.load(open(STATE)) if os.path.exists(STATE) else {{"chains": {{"DOCKER-USER": []}}, "ufw": []}}
verb, words = sys.argv[1], sys.argv[2:]
if verb == "allow":
    spec = " ".join(words)
    if spec in state["ufw"]:
        print("Skipping adding existing rule")
        sys.exit(0)
    state["ufw"].append(spec)
elif verb == "delete" and words[:1] == ["allow"]:
    spec = " ".join(words[1:])
    if spec not in state["ufw"]:
        print("Could not delete non-existent rule")
        sys.exit(1)
    state["ufw"].remove(spec)
else:
    sys.exit(2)
json.dump(state, open(STATE, "w"), indent=1)
"""

FAKE_ID = """#!/bin/sh
if [ "$1" = "-u" ]; then
  echo "${FAKE_UID:-0}"
else
  /usr/bin/id "$@"
fi
"""


class FirewallScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lbm-fw-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.state = self.tmp / "state.json"
        self._write_fake("iptables", FAKE_IPTABLES)
        self._write_fake("ufw", FAKE_UFW)
        (self.bin / "id").write_text(FAKE_ID)
        (self.bin / "id").chmod(0o755)

    def _write_fake(self, name, body):
        path = self.bin / name
        path.write_text(body.format(py=sys.executable))
        path.chmod(0o755)

    def seed(self, unrelated=False):
        chains = {"DOCKER-USER": [UNRELATED] if unrelated else []}
        self.state.write_text(json.dumps({"chains": chains, "ufw": []}))

    def run_script(self, action, **overrides):
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_STATE": str(self.state),
            "LBM_GENERATOR_IP": MAC,
            "LBM_SUT_IP": SUT,
            "LBM_SUT_IF": LAN_IF,
            "LBM_PUBLISHED_PORTS": "18090",
        }
        env.update(overrides)
        return subprocess.run(
            ["bash", str(SCRIPT), action], env=env, capture_output=True, text=True
        )

    def load_state(self):
        return json.loads(self.state.read_text())

    def test_apply_creates_only_the_scoped_assessment_and_container_rules(self):
        self.seed()
        result = self.run_script("apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertEqual(
            state["ufw"],
            [f"in on {LAN_IF} from {MAC} to {SUT} port 18901:18902 proto tcp "
             "comment lbm-assess-from-mac"],
        )
        rules = state["chains"]["DOCKER-USER"]
        self.assertEqual(len(rules), 2, rules)
        self.assertIn(f"-s {MAC}", rules[0])
        self.assertIn("-j ACCEPT", rules[0])
        self.assertIn("--ctorigdstport 18090", rules[0])
        self.assertIn("-j DROP", rules[1])
        self.assertIn("--ctorigdstport 18090", rules[1])
        self.assertIn(f"--ctorigdst {SUT}", rules[0])
        self.assertIn(f"--ctorigdst {SUT}", rules[1])

    def test_no_unconditional_drop_outside_approved_ports(self):
        self.seed()
        self.run_script("apply", LBM_PUBLISHED_PORTS="18090,18080")
        for rule in self.load_state()["chains"]["DOCKER-USER"]:
            if "-j DROP" in rule:
                self.assertIn("--ctorigdstport", rule, rule)

    def test_apply_twice_changes_nothing(self):
        self.seed()
        self.assertEqual(self.run_script("apply").returncode, 0)
        first = self.state.read_text()
        second = self.run_script("apply")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.state.read_text(), first)

    def test_apply_refuses_when_docker_user_chain_is_missing(self):
        self.state.write_text(json.dumps({"chains": {}, "ufw": []}))
        result = self.run_script("apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.load_state()["ufw"], [])

    def test_apply_keeps_unrelated_docker_user_rules(self):
        self.seed(unrelated=True)
        self.assertEqual(self.run_script("apply").returncode, 0)
        rules = self.load_state()["chains"]["DOCKER-USER"]
        self.assertIn(UNRELATED, rules)
        self.assertEqual(len(rules), 3)

    def test_remove_restores_the_chain_and_keeps_unrelated_rules(self):
        self.seed(unrelated=True)
        self.run_script("apply")
        result = self.run_script("remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertEqual(state["ufw"], [])
        self.assertEqual(state["chains"]["DOCKER-USER"], [UNRELATED])

    def test_remove_on_clean_state_is_not_an_error(self):
        self.seed()
        self.assertEqual(self.run_script("remove").returncode, 0)

    def test_apply_replaces_legacy_unscoped_rules_from_the_earlier_script(self):
        legacy_drop = (f"-i {LAN_IF} -p tcp -m conntrack --ctstate NEW --ctorigdst {SUT} "
                       "-m comment --comment lbm-drop-lan-published -j DROP")
        legacy_ufw = (f"from {MAC} to any port 18901:18902 proto tcp "
                      "comment lbm-assess-from-mac")
        self.state.write_text(json.dumps({
            "chains": {"DOCKER-USER": [legacy_drop, UNRELATED]},
            "ufw": [legacy_ufw],
        }))
        result = self.run_script("apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = self.load_state()
        self.assertNotIn(legacy_ufw, state["ufw"])
        self.assertEqual(len(state["ufw"]), 1)
        self.assertNotIn(legacy_drop, state["chains"]["DOCKER-USER"])
        self.assertIn(UNRELATED, state["chains"]["DOCKER-USER"])
        self.assertEqual(len(state["chains"]["DOCKER-USER"]), 3)

    def test_rejects_unapproved_or_malformed_port_lists(self):
        self.seed()
        for ports in ("22", "18090,abc", "80", "18090,70000", ""):
            result = self.run_script("apply", LBM_PUBLISHED_PORTS=ports)
            self.assertNotEqual(result.returncode, 0, ports)
        self.assertEqual(self.load_state()["ufw"], [])

    def test_rejects_invalid_addresses_and_interface(self):
        self.seed()
        self.assertNotEqual(
            self.run_script("apply", LBM_GENERATOR_IP="not-an-ip").returncode, 0
        )
        self.assertNotEqual(
            self.run_script("apply", LBM_SUT_IF="eth0;rm").returncode, 0
        )
        self.assertEqual(self.load_state()["ufw"], [])

    def test_requires_root(self):
        self.seed()
        result = self.run_script("apply", FAKE_UID="1000")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.load_state()["ufw"], [])


if __name__ == "__main__":
    unittest.main()
