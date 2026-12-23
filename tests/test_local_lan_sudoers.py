"""The owner's sudoers drop-in grants exactly the TrailBase unit's start and stop, and the lifecycle uses only that."""
import shutil
import subprocess
import unittest
from pathlib import Path

import local_lan_lifecycle as lc

DROP_IN = Path(__file__).resolve().parents[1] / "scripts" / "local-lan" / "rbbench-trailbase-lan.sudoers"
UNIT = "rbbench-trailbase-lan.service"
RUN_USER = "az"


def rules():
    return [line.strip() for line in DROP_IN.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


class SudoersDropInTests(unittest.TestCase):
    def test_the_alias_grants_exactly_start_and_stop_of_the_trailbase_unit(self):
        alias = [line for line in rules() if line.startswith("Cmnd_Alias")]
        self.assertEqual(len(alias), 1)
        commands = alias[0].split("=", 1)[1].strip().split(", ")
        self.assertEqual(commands, [f"/usr/bin/systemctl start {UNIT}", f"/usr/bin/systemctl stop {UNIT}"])

    def test_the_run_user_gets_only_that_alias_without_a_password(self):
        user_rules = [line for line in rules() if not line.startswith("Cmnd_Alias")]
        self.assertEqual(user_rules, [f"{RUN_USER} ALL=(root) NOPASSWD: RBBENCH_TRAILBASE_LAN"])

    def test_no_wildcard_shell_daemon_reload_or_other_verb_is_granted(self):
        text = "\n".join(rules())
        for forbidden in ("*", "NOPASSWD: ALL", "daemon-reload", "restart", "enable", "edit", "/bin/sh", "bash",
                          "/usr/bin/su", "ALL)"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, text)

    def test_the_documented_install_name_has_no_dot_because_sudo_skips_dotted_names(self):
        install_path = "/etc/sudoers.d/rbbench-trailbase-lan"
        self.assertNotIn(".", install_path.rsplit("/", 1)[1])
        self.assertIn(install_path, DROP_IN.read_text(encoding="utf-8"))

    def test_visudo_accepts_the_drop_in_when_visudo_is_available(self):
        visudo = shutil.which("visudo") or "/usr/sbin/visudo"
        if not Path(visudo).exists():
            self.skipTest("visudo is not installed on this machine")
        done = subprocess.run([visudo, "-c", "-f", str(DROP_IN)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)


class LifecycleMatchesTheDropInTests(unittest.TestCase):
    def test_the_lifecycle_control_prefix_is_the_one_command_the_drop_in_grants(self):
        self.assertEqual(lc.OWNER_CONTROL, ["sudo", "-n", "/usr/bin/systemctl"])
        granted = [line.split("=", 1)[1].strip().split(", ") for line in rules() if line.startswith("Cmnd_Alias")][0]
        for command in granted:
            with self.subTest(command=command):
                self.assertEqual(command.split(" ")[0], lc.OWNER_CONTROL[-1])


if __name__ == "__main__":
    unittest.main()
