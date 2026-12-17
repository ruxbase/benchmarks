"""Behavioural tests for scripts/local-lan/sut-envelope-and-firewall.sh.

Real iptables, ufw, systemctl and root are not used. Fake binaries keep state in JSON or
log files, and the system paths are temporary directories, so the script's command
sequence, idempotency, refusals and verification can be checked on any machine. The
addresses are documentation-range values, not the owner's LAN.
"""

import getpass
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "local-lan" / "sut-envelope-and-firewall.sh"
MAC = "192.168.50.10"
SUT = "192.168.50.20"
LAN_IF = "eth-test"
UNRELATED = "-p tcp --dport 9999 -j RETURN"
CPU_MAX = "500000 100000"
MEMORY_MAX = "6442450944"
SWAP_MAX = "0"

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
sys.exit(2)
"""

FAKE_UFW = """#!{py}
import json, os, sys
STATE = os.environ["FAKE_STATE"]
state = json.load(open(STATE)) if os.path.exists(STATE) else {{"chains": {{"DOCKER-USER": []}}, "ufw": []}}
args = sys.argv[1:]
if args[:1] == ["status"]:
    print("Status: " + state.get("ufw_status", "active"))
    print("Default: " + state.get("ufw_default", "deny (incoming), allow (outgoing), disabled (routed)"))
    for number, rule in enumerate(state["ufw"], 1):
        print("[%2d] %s" % (number, rule))
    sys.exit(0)
if args[:1] == ["--force"]:
    args = args[1:]
if args[:1] == ["delete"] and len(args) == 2 and args[1].isdigit():
    index = int(args[1]) - 1
    if index >= len(state["ufw"]):
        sys.exit(1)
    del state["ufw"][index]
    json.dump(state, open(STATE, "w"), indent=1)
    sys.exit(0)
verb, words = args[0], args[1:]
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

FAKE_SYSTEMCTL = """#!{py}
import os, sys
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
"""

FAKE_ID = """#!/bin/sh
if [ "$1" = "-u" ] && [ "$#" -eq 1 ]; then
  echo "${{FAKE_UID:-0}}"
else
  /usr/bin/id "$@"
fi
"""

FAKE_GETENT = """#!/bin/sh
name="$2"
printf '%s:x:%s:%s::/:/bin/false\\n' "$name" "$(/usr/bin/id -u "$name")" "$(/usr/bin/id -g "$name")"
"""


class EnvelopeScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lbm-envelope-"))
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.state = self.tmp / "state.json"
        self.log = self.tmp / "systemctl.log"
        self.systemd = self.tmp / "systemd"
        self.cgroup = self.tmp / "cgroup"
        self.ss = self.tmp / "ss.txt"
        self.depot = self.tmp / "depot"
        self.depot.mkdir()
        self.trail = self.tmp / "trail"
        self.trail.write_text("#!/bin/sh\n")
        self.trail.chmod(0o755)
        self.ss.write_text("")
        self._write_fake("iptables", FAKE_IPTABLES)
        self._write_fake("ufw", FAKE_UFW)
        self._write_fake("systemctl", FAKE_SYSTEMCTL)
        self._write_fake("id", FAKE_ID)
        self._write_fake("getent", FAKE_GETENT)
        self.seed()

    def _write_fake(self, name, body):
        path = self.bin / name
        path.write_text(body.format(py=sys.executable))
        path.chmod(0o755)

    def seed(self, unrelated=False, ufw=None, ufw_status="active"):
        chains = {"DOCKER-USER": [UNRELATED] if unrelated else []}
        self.state.write_text(json.dumps({"chains": chains, "ufw": ufw or [], "ufw_status": ufw_status}))

    def start_slice(self):
        """Simulate systemd having started the slice: the kernel files then hold the applied values."""
        slice_dir = self.cgroup / "rbbenchbudget.slice"
        slice_dir.mkdir(parents=True, exist_ok=True)
        (slice_dir / "cpu.max").write_text(CPU_MAX + "\n")
        (slice_dir / "memory.max").write_text(MEMORY_MAX + "\n")
        (slice_dir / "memory.swap.max").write_text(SWAP_MAX + "\n")

    def run_script(self, action, uid="0", **overrides):
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_STATE": str(self.state),
            "FAKE_LOG": str(self.log),
            "FAKE_UID": uid,
            "LBM_GENERATOR_IP": MAC,
            "LBM_SUT_IP": SUT,
            "LBM_SUT_IF": LAN_IF,
            "LBM_RUN_USER": getpass.getuser(),
            "LBM_TRAIL_BIN": str(self.trail),
            "LBM_TRAIL_DEPOT": str(self.depot),
            "LBM_SYSTEMD_DIR": str(self.systemd),
            "LBM_CGROUP_ROOT": str(self.cgroup),
            "LBM_SS_FILE": str(self.ss),
        }
        env.update(overrides)
        return subprocess.run(["bash", str(SCRIPT), action], env=env, capture_output=True, text=True)

    def apply_ok(self):
        self.start_slice()
        result = self.run_script("apply")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def load_state(self):
        return json.loads(self.state.read_text())

    def docker_rules(self):
        return self.load_state()["chains"]["DOCKER-USER"]


class EnvelopeUnitTests(EnvelopeScriptTests):
    def test_slice_unit_carries_the_exact_shared_limits(self):
        self.apply_ok()
        text = (self.systemd / "rbbenchbudget.slice").read_text()
        self.assertIn("CPUQuota=500%", text)
        self.assertIn(f"MemoryMax={MEMORY_MAX}", text)
        self.assertIn("MemorySwapMax=0", text)

    def test_trailbase_unit_is_inside_the_slice_on_the_lan_address_only(self):
        self.apply_ok()
        text = (self.systemd / "rbbench-trailbase-lan.service").read_text()
        self.assertIn("Slice=rbbenchbudget.slice", text)
        self.assertIn(f"--address {SUT}:4000", text)
        self.assertNotIn("0.0.0.0", text)
        self.assertNotIn("--address localhost", text)
        self.assertIn("Restart=no", text)
        self.assertNotIn("WantedBy", text)

    def test_only_the_slice_is_started_and_the_trailbase_unit_is_not(self):
        self.apply_ok()
        calls = self.log.read_text().splitlines()
        self.assertIn("start rbbenchbudget.slice", calls)
        self.assertFalse(any("rbbench-trailbase-lan" in call for call in calls))


class EnvelopeFirewallTests(EnvelopeScriptTests):
    def test_native_rule_is_scoped_to_mac_sut_address_and_lan_interface(self):
        self.apply_ok()
        rules = self.load_state()["ufw"]
        self.assertEqual(rules, [f"in on {LAN_IF} from {MAC} to {SUT} port 4000 proto tcp comment lbm-trailbase-from-mac"])

    def test_docker_rules_match_the_original_destination_and_admit_only_the_mac(self):
        self.apply_ok()
        rules = self.docker_rules()
        for port in (18090, 18080):
            accept = f"-i {LAN_IF} -s {MAC} -p tcp -m conntrack --ctstate NEW --ctorigdst {SUT} --ctorigdstport {port} -m comment --comment lbm-accept-mac-{port} -j ACCEPT"
            drop = f"-i {LAN_IF} -p tcp -m conntrack --ctstate NEW --ctorigdst {SUT} --ctorigdstport {port} -m comment --comment lbm-drop-lan-{port} -j DROP"
            self.assertIn(accept, rules)
            self.assertIn(drop, rules)
        self.assertEqual(len(rules), 4)

    def test_no_rule_exists_for_any_other_port(self):
        self.apply_ok()
        everything = " ".join(self.docker_rules()) + " " + " ".join(self.load_state()["ufw"])
        for port in ("18300", "18401", "18999", "18400", "5432", "6379", "8123"):
            self.assertNotIn(f"ctorigdstport {port}", everything)
            self.assertNotIn(f"port {port} ", everything + " ")

    def test_apply_twice_leaves_the_firewall_identical(self):
        self.apply_ok()
        first = self.load_state()
        self.assertEqual(self.run_script("apply").returncode, 0)
        self.assertEqual(self.load_state(), first)

    def test_unrelated_docker_user_rules_are_kept(self):
        self.seed(unrelated=True)
        self.apply_ok()
        self.assertIn(UNRELATED, self.docker_rules())

    def test_legacy_assessment_and_drop_rules_are_removed(self):
        legacy_drop = "-i eth-test -p tcp -m comment --comment lbm-drop-lan-published -j DROP"
        self.state.write_text(json.dumps({
            "chains": {"DOCKER-USER": [legacy_drop, UNRELATED]},
            "ufw": ["from 192.168.50.10 to any port 18901:18902 proto tcp comment lbm-assess-from-mac",
                    "in on eth-test from 192.168.50.10 to 192.168.50.20 port 18901:18902 proto tcp comment lbm-assess-from-mac"],
            "ufw_status": "active"}))
        self.apply_ok()
        self.assertNotIn(legacy_drop, self.docker_rules())
        self.assertIn(UNRELATED, self.docker_rules())
        self.assertFalse(any("18901" in rule for rule in self.load_state()["ufw"]))

    def test_remove_deletes_the_lbm_accept_and_native_rules_and_keeps_the_drop_rules(self):
        # Deliberate change: LAN DROP rules stay after remove, so the published ports remain closed.
        self.seed(unrelated=True)
        self.apply_ok()
        result = self.run_script("remove")
        self.assertEqual(result.returncode, 0, result.stderr)
        rules = self.docker_rules()
        self.assertIn(UNRELATED, rules)
        self.assertEqual(len([rule for rule in rules if "lbm-drop-lan-" in rule]), 2)
        self.assertFalse(any("lbm-accept-mac-" in rule for rule in rules))
        self.assertEqual(self.load_state()["ufw"], [])
        self.assertTrue((self.systemd / "rbbenchbudget.slice").exists())

    def test_remove_on_clean_state_is_not_an_error(self):
        self.assertEqual(self.run_script("remove").returncode, 0)


class EnvelopeRefusalTests(EnvelopeScriptTests):
    def assert_refused(self, result, reason):
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(reason, result.stderr)

    def test_apply_requires_root(self):
        self.assert_refused(self.run_script("apply", uid="1000"), "run as root")

    def test_apply_refuses_when_ufw_is_inactive(self):
        self.seed(ufw_status="inactive")
        self.assert_refused(self.run_script("apply"), "UFW must be active")

    def test_apply_refuses_when_docker_user_chain_is_missing(self):
        self.state.write_text(json.dumps({"chains": {}, "ufw": [], "ufw_status": "active"}))
        self.assert_refused(self.run_script("apply"), "DOCKER-USER chain is missing")

    def test_apply_refuses_public_or_identical_addresses(self):
        self.assert_refused(self.run_script("apply", LBM_GENERATOR_IP="8.8.8.8"), "private IPv4")
        self.assert_refused(self.run_script("apply", LBM_SUT_IP="0.0.0.0"), "private IPv4")
        self.assert_refused(self.run_script("apply", LBM_SUT_IP=MAC), "must differ")

    def test_apply_refuses_a_relative_or_spaced_trailbase_path(self):
        self.assert_refused(self.run_script("apply", LBM_TRAIL_BIN="trail"), "absolute")
        spaced = self.tmp / "with space"
        spaced.write_text("#!/bin/sh\n")
        self.assert_refused(self.run_script("apply", LBM_TRAIL_BIN=str(spaced)), "whitespace")

    def test_apply_refuses_root_as_the_trailbase_account(self):
        self.assert_refused(self.run_script("apply", LBM_RUN_USER="root"), "must not be root")

    def test_apply_refuses_a_bad_interface_name(self):
        self.assert_refused(self.run_script("apply", LBM_SUT_IF="eth 0;rm"), "not a valid interface")

    def test_script_handles_no_password_and_opens_no_catch_all_address(self):
        text = SCRIPT.read_text().lower()
        self.assertNotIn("password", text)
        self.assertNotIn("0.0.0.0/0", text)


class EnvelopeVerificationTests(EnvelopeScriptTests):
    def test_status_passes_when_slice_values_and_listeners_are_correct(self):
        self.apply_ok()
        result = self.run_script("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("verified rbbenchbudget.slice/cpu.max = 500000 100000", result.stdout)
        self.assertIn(f"verified rbbenchbudget.slice/memory.max = {MEMORY_MAX}", result.stdout)

    def test_verification_fails_when_the_slice_is_not_started(self):
        result = self.run_script("status")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cpu.max is 'MISSING'", result.stderr)

    def test_verification_fails_on_a_wildcard_listener_for_an_approved_port(self):
        self.apply_ok()
        self.ss.write_text("LISTEN 0 4096 0.0.0.0:18090 0.0.0.0:*\n")
        result = self.run_script("status")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("wildcard listener on port 18090", result.stderr)

    def test_verification_fails_when_a_database_port_listens_on_the_lan_address(self):
        self.apply_ok()
        self.ss.write_text(f"LISTEN 0 4096 {SUT}:5432 0.0.0.0:*\n")
        result = self.run_script("status")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("database port 5432 listens", result.stderr)

    def test_loopback_listeners_are_allowed(self):
        self.apply_ok()
        self.ss.write_text("LISTEN 0 4096 127.0.0.1:18090 0.0.0.0:*\n")
        self.assertEqual(self.run_script("status").returncode, 0)


class EnvelopeReviewFindingTests(EnvelopeScriptTests):
    """Regression tests for the independent review of the owner script (stale rules, verification, refusals)."""

    def test_status_refuses_when_the_containment_rules_are_missing(self):
        self.apply_ok()
        self.state.write_text(json.dumps({"chains": {"DOCKER-USER": []}, "ufw": [], "ufw_status": "active"}))
        result = self.run_script("status")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing containment rule", result.stderr)

    def test_apply_refuses_when_the_ufw_default_incoming_policy_is_not_deny(self):
        self.start_slice()
        self.state.write_text(json.dumps({
            "chains": {"DOCKER-USER": []}, "ufw": [], "ufw_status": "active",
            "ufw_default": "allow (incoming), allow (outgoing), disabled (routed)"}))
        result = self.run_script("apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("default incoming policy must be deny", result.stderr)
        self.assertEqual(self.docker_rules(), [])

    def test_apply_refuses_an_untagged_rule_that_admits_tcp_4000(self):
        self.seed(ufw=[f"in on {LAN_IF} from 192.168.50.99 to {SUT} port 4000 proto tcp"])
        self.start_slice()
        result = self.run_script("apply")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("untagged UFW rule admits TCP 4000", result.stderr)
        self.assertEqual(self.docker_rules(), [])

    def test_status_refuses_an_untagged_rule_that_admits_tcp_4000(self):
        self.apply_ok()
        state = self.load_state()
        state["ufw"].append(f"in on {LAN_IF} from 192.168.50.99 to {SUT} port 4000 proto tcp")
        self.state.write_text(json.dumps(state))
        result = self.run_script("status")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("untagged UFW rule admits TCP 4000", result.stderr)

    def test_apply_removes_docker_accepts_from_an_earlier_generator(self):
        old = (f"-i {LAN_IF} -s 192.168.50.99 -p tcp -m conntrack --ctstate NEW --ctorigdst {SUT} "
               "--ctorigdstport 18090 -m comment --comment lbm-accept-mac-18090 -j ACCEPT")
        self.state.write_text(json.dumps({"chains": {"DOCKER-USER": [old]}, "ufw": [], "ufw_status": "active"}))
        self.apply_ok()
        rules = self.docker_rules()
        self.assertNotIn(old, rules)
        self.assertTrue(any(f"-s {MAC} " in rule and "lbm-accept-mac-18090" in rule for rule in rules))

    def test_apply_removes_the_native_rule_of_an_earlier_generator(self):
        old = f"in on {LAN_IF} from 192.168.50.99 to {SUT} port 4000 proto tcp comment lbm-trailbase-from-mac"
        self.state.write_text(json.dumps({"chains": {"DOCKER-USER": []}, "ufw": [old], "ufw_status": "active"}))
        self.apply_ok()
        self.assertEqual(self.load_state()["ufw"],
                         [f"in on {LAN_IF} from {MAC} to {SUT} port 4000 proto tcp comment lbm-trailbase-from-mac"])

    def test_leading_zero_octets_are_refused(self):
        result = self.run_script("apply", LBM_GENERATOR_IP="192.168.050.10")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("private IPv4", result.stderr)


if __name__ == "__main__":
    unittest.main()
