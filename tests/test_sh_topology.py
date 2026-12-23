"""Compose model, limit verification, host checks and owned cleanup, with a fake Docker."""
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from singlehost import cleanup, doctor, images, limits, proc, profiles, topology
from singlehost.proc import HOME_ENV, StackError

PROJECT = "rbsh-0123456789ab"
OTHER = "rbsh-ba9876543210"
DEV = profiles.load_config()["resource_profiles"]["dev"]
MIB = 1024 ** 2


class FakeDocker:
    """Answers by command prefix and records every call."""

    def __init__(self, answers=None):
        self.answers, self.calls = answers or {}, []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        for prefix, output in self.answers.items():
            if args[1:1 + len(prefix)] == list(prefix):
                output = output(args) if callable(output) else output
                if isinstance(output, int):
                    return subprocess.CompletedProcess(args, output, "", "secret server output")
                return subprocess.CompletedProcess(args, 0, output, "")
        return subprocess.CompletedProcess(args, 0, "", "")


class TempHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        lock = patch.object(proc, "HOST_LOCK", self.home / "host.lock")
        lock.start()
        self.addCleanup(lock.stop)


def model(resources=DEV, **kwargs):
    values = {"variant": topology.Variant("app:1"), "loadgen_image": "lg:1",
              "postgres_image": "pg@sha256:x", "resources": resources,
              "secrets_dir": Path("/cache/secrets"), **kwargs}
    return topology.compose_model(PROJECT, **values)


class ComposeModel(unittest.TestCase):
    def test_only_the_application_is_published_on_an_ephemeral_loopback_port(self):
        services = model()["services"]
        self.assertEqual(services["app"]["ports"],
                         [{"target": 8090, "host_ip": "127.0.0.1", "protocol": "tcp"}])
        for name in ("postgres", "loadgen"):
            self.assertNotIn("ports", services[name])

    def test_every_service_has_cpu_and_memory_limits_and_no_swap(self):
        for name, service in model(k6_image="k6")["services"].items():
            wanted = DEV.get(name, DEV["loadgen"])
            self.assertEqual(service["cpus"], wanted["cpus"])
            self.assertEqual(service["mem_limit"], wanted["memory_mib"] * MIB)
            self.assertEqual(service["memswap_limit"], service["mem_limit"])

    def test_cpuset_is_optional(self):
        self.assertNotIn("cpuset", model()["services"]["app"])
        pinned = {**DEV, "app": {**DEV["app"], "cpuset": "0-1"}}
        self.assertEqual(model(pinned)["services"]["app"]["cpuset"], "0-1")

    def test_postgres_uses_logical_wal_and_default_durability(self):
        command = " ".join(model()["services"]["postgres"]["command"])
        self.assertIn("wal_level=logical", command)
        for setting in ("fsync", "synchronous_commit", "full_page_writes"):
            self.assertNotIn(setting, command)

    def test_no_service_configuration_holds_the_password(self):
        services = model()["services"]
        self.assertEqual(services["postgres"]["environment"]["POSTGRES_PASSWORD_FILE"],
                         topology.PASSWORD_PATH)
        self.assertNotIn("POSTGRES_PASSWORD", services["postgres"]["environment"])
        self.assertNotIn("environment", services["app"])
        for name in ("postgres", "app"):
            mount = services[name]["volumes"][-1]
            self.assertEqual((mount["source"], mount["target"], mount["read_only"]),
                             ("/cache/db_password", topology.PASSWORD_PATH, True))
        self.assertNotIn("db_password", json.dumps(services["loadgen"]))

    def test_application_script_passes_its_arguments_and_the_url_to_the_engine(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake, secret = Path(tmp, "ruxbase"), Path(tmp, "db_password")
            fake.write_text('#!/bin/sh\necho "$DATABASE_URL" "$@"\n')
            fake.chmod(0o755)
            secret.write_text("s3cret")
            env = {"PATH": f"{tmp}:{os.environ['PATH']}"}

            def run(script, *args, stdin=""):
                script = script.replace(topology.PASSWORD_PATH, str(secret))
                return subprocess.run(["/bin/sh", "-c", script, "ruxbase", *args], env=env,
                                      input=stdin, capture_output=True, text=True)
            url = "postgres://bench_owner:s3cret@postgres:5432/ruxbase?sslmode=disable"
            self.assertEqual(run(topology.APP_SCRIPT, "serve", "--a=b c").stdout,
                             f"{url} serve --a=b c\n")
            self.assertEqual(run(topology.SUPERUSER_SCRIPT, "a@b", stdin="pw $x\n").stdout,
                             f"{url} superuser upsert --dir={topology.DATA_DIR} -- a@b pw $x\n")
            secret.unlink()
            self.assertNotEqual(run(topology.APP_SCRIPT, "serve").returncode, 0)

    def test_entrypoint_is_escaped_for_compose(self):
        script = model()["services"]["app"]["entrypoint"][2]
        self.assertEqual(script.replace("$$", ""), script.replace("$", ""))

    def test_js_hooks_are_mounted_only_for_the_js_variant(self):
        self.assertNotIn("/hooks", json.dumps(model()["services"]["app"]))
        app = model(variant=topology.Variant("app:1", js_hooks=True))["services"]["app"]
        self.assertIn("--hooksDir=/hooks", app["command"])
        self.assertTrue(app["volumes"][-1]["read_only"])

    def test_strict_rls_is_set_only_for_its_variant(self):
        self.assertNotIn("RUXBASE_RLS_STRICT", json.dumps(model()))
        app = model(variant=topology.Variant("app:1", strict_rls=True))["services"]["app"]
        self.assertEqual(app["environment"]["RUXBASE_RLS_STRICT"], "true")

    def test_foreign_project_name_is_refused(self):
        with self.assertRaises(StackError):
            topology.compose_model("vibress", variant=topology.Variant("a"), loadgen_image="l",
                                   postgres_image="p", resources=DEV, secrets_dir=Path("/x"))


class StackCommands(TempHome):
    def stack(self, docker):
        return topology.create_stack(self.home, project=PROJECT, runner=docker, loadgen_image="lg",
                                     postgres_image="pg", resources=DEV)

    def test_creation_records_ownership_and_writes_private_files_only(self):
        docker = FakeDocker()
        stack = self.stack(docker)
        self.assertEqual([e["project"] for e in cleanup.recorded(self.home)], [PROJECT])
        self.assertEqual((stack.directory / ".env").read_text(), "")
        password = stack.directory / topology.PASSWORD_FILE
        self.assertRegex(password.read_text(), r"^[0-9a-f]{64}$")
        self.assertEqual(stat.S_IMODE(password.stat().st_mode), 0o444)
        self.assertEqual(stat.S_IMODE(stack.directory.stat().st_mode), 0o700)
        self.assertNotEqual(password.parent, stack.secrets_dir)
        self.assertEqual(docker.calls, [])

    def test_exec_passes_secret_environment_by_name(self):
        seen = {}

        def docker(args, **kwargs):
            seen.update(args=args, env=kwargs["env"])
            return subprocess.CompletedProcess(args, 0, "", "")
        self.stack(docker).exec("k6", "k6", "run", label="x", env={"BENCH_USER_TOKEN": "s3cret"})
        self.assertNotIn("s3cret", " ".join(seen["args"]))
        self.assertEqual(seen["env"]["BENCH_USER_TOKEN"], "s3cret")

    def test_superuser_password_is_not_a_host_argument(self):
        seen = {}

        def docker(args, **kwargs):
            seen.update(args=args, **kwargs)
            return subprocess.CompletedProcess(args, 0, "", "")
        self.stack(docker).upsert_superuser("a@b", "s3cret")
        self.assertNotIn("s3cret", " ".join(seen["args"]))
        self.assertEqual(seen["stdin"], "s3cret\n")

    def test_port_must_be_loopback(self):
        stack = self.stack(lambda args, **k: subprocess.CompletedProcess(args, 0, self.port, ""))
        self.port = "127.0.0.1:49153\n"
        self.assertEqual(stack.app_port(), 49153)
        self.port = "0.0.0.0:49153\n"
        with self.assertRaises(StackError):
            stack.app_port()

    def test_errors_do_not_expose_server_output(self):
        stack = self.stack(FakeDocker({("compose",): 1}))
        with self.assertRaises(StackError) as caught:
            stack.stop_app()
        self.assertNotIn("secret", str(caught.exception))

    def test_unhealthy_application_times_out(self):
        stack = self.stack(FakeDocker())
        with patch.object(topology, "HEALTH_POLL", 0), self.assertRaisesRegex(StackError, "healthy"):
            stack.wait_healthy(timeout=0.01)


class Limits(unittest.TestCase):
    WANTED = {"cpus": 1.5, "memory_mib": 1024}

    def verify(self, cgroup="150000 100000\n1073741824\n0\n", nano=1_500_000_000, swap=1024 * MIB):
        declared = {"cpus": nano, "memory": 1024 * MIB, "memory_swap": swap, "cpuset": ""}
        docker = FakeDocker({("inspect",): json.dumps(declared), ("exec",): cgroup})
        return limits.verify_service("c" * 64, self.WANTED, docker)

    def test_agreeing_sources_are_verified(self):
        self.assertEqual(self.verify(), {"cpus": 1.5, "memory_bytes": 1024 * MIB, "swap_bytes": 0,
                                         "verified": True})

    def test_unlimited_or_different_cgroup_is_not_verified(self):
        for cgroup in ("max 100000\n1073741824\n0\n", "150000 100000\nmax\n0\n",
                       "150000 100000\n1073741824\nmax\n", "200000 100000\n1073741824\n0\n"):
            self.assertFalse(self.verify(cgroup)["verified"])

    def test_declared_swap_is_not_verified(self):
        self.assertFalse(self.verify(swap=2048 * MIB)["verified"])

    def test_unreadable_cgroup_is_not_measured(self):
        result = self.verify(cgroup=1)
        self.assertEqual((result["cpus"], result["verified"]), ("NOT_MEASURED", False))

    def test_any_unverified_service_stops_the_run(self):
        with self.assertRaisesRegex(StackError, "app"):
            limits.verify_limits({"app": "c" * 64}, {"app": self.WANTED, "loadgen": self.WANTED},
                                 FakeDocker({("inspect",): json.dumps(
                                     {"cpus": 0, "memory": 0, "memory_swap": 0, "cpuset": ""}),
                                     ("exec",): "max 100000\nmax\nmax\n"}))


class Images(unittest.TestCase):
    def test_emulated_image_is_refused(self):
        docker = FakeDocker({("image", "inspect"): "sha256:1 amd64\n"})
        self.assertEqual(images.verify_native({"app": "a"}, "amd64", docker), {"app": "sha256:1"})
        with self.assertRaisesRegex(StackError, "emulated"):
            images.verify_native({"app": "a"}, "arm64", docker)
        with self.assertRaisesRegex(StackError, "unsupported"):
            images.verify_native({"app": "a"}, "riscv64", docker)

    def test_builds_are_labelled_with_the_project(self):
        docker = FakeDocker()
        images.build_goext(PROJECT, {"revision": "a" * 40, "path": Path("/src")}, docker)
        self.assertIn(f"{cleanup.IMAGE_LABEL}={PROJECT}", docker.calls[0])
        self.assertIn("engine=/src", docker.calls[0])

    def test_present_pinned_image_is_not_pulled(self):
        docker = FakeDocker()
        images.pull("x@sha256:1", docker)
        self.assertEqual([c[1] for c in docker.calls], ["image"])


class Cleanup(TempHome):
    def docker(self):
        return FakeDocker({("ps",): "c1\nc2\n", ("volume", "ls"): f"{PROJECT}_pgdata\n",
                           ("network", "ls"): "n1\n", ("image", "ls"): f"{PROJECT}-app:1\n"})

    def test_removes_only_labelled_resources_of_recorded_projects(self):
        cleanup.record_project(self.home, PROJECT)
        cleanup.record_project(self.home, OTHER)
        docker = self.docker()
        cleanup.cleanup(home=self.home, project=PROJECT, runner=docker)
        listings = [c for c in docker.calls if "--filter" in c]
        self.assertTrue(all(c[-1].endswith(f"={PROJECT}") for c in listings))
        removals = [c[1:] for c in docker.calls if "--filter" not in c]
        self.assertEqual(removals, [["rm", "-f", "c1", "c2"],
                                    ["volume", "rm", f"{PROJECT}_pgdata"], ["network", "rm", "n1"],
                                    ["image", "rm", f"{PROJECT}-app:1"]])
        self.assertFalse(any("prune" in c for c in docker.calls))
        self.assertEqual([e["project"] for e in cleanup.recorded(self.home)], [OTHER])

    def test_dry_run_changes_nothing(self):
        cleanup.record_project(self.home, PROJECT)
        docker = self.docker()
        result = cleanup.cleanup(home=self.home, dry_run=True, runner=docker)
        self.assertEqual(result["projects"][0]["containers"], ["c1", "c2"])
        self.assertTrue(all("--filter" in c for c in docker.calls))
        self.assertEqual(len(cleanup.recorded(self.home)), 1)

    def test_cleanup_is_refused_while_a_run_holds_the_host_lock(self):
        cleanup.record_project(self.home, PROJECT)
        docker = self.docker()
        with proc.host_lock():
            with self.assertRaisesRegex(StackError, "active"):
                cleanup.cleanup(home=self.home, runner=docker)
            self.assertEqual(docker.calls, [])
            cleanup.cleanup(home=self.home, dry_run=True, runner=docker)
        self.assertTrue(cleanup.cleanup(home=self.home, runner=docker)["projects"][0]["removed"])

    def test_failed_file_removal_is_reported_and_keeps_the_project_recorded(self):
        cleanup.record_project(self.home, PROJECT)
        cleanup.stack_dir(self.home, PROJECT).mkdir(parents=True)
        with patch.object(cleanup.shutil, "rmtree", side_effect=PermissionError("/private/x")), \
                self.assertRaisesRegex(StackError, "PermissionError") as caught:
            cleanup.cleanup(home=self.home, runner=self.docker())
        self.assertNotIn("/private", str(caught.exception))
        self.assertEqual(len(cleanup.recorded(self.home)), 1)

    def test_foreign_and_unrecorded_projects_are_refused(self):
        for name in ("vibress", "rbsh-", "rbsh-0123456789ab\n", PROJECT):
            docker = FakeDocker()
            with self.assertRaises(StackError):
                cleanup.cleanup(home=self.home, project=name, runner=docker)
            self.assertEqual(docker.calls, [])

    def test_tampered_state_file_removes_nothing(self):
        (self.home / "state.json").write_text('{"projects":[{"project":"vibress"}]}')
        docker = FakeDocker()
        with self.assertRaises(StackError):
            cleanup.cleanup(home=self.home, runner=docker)
        self.assertEqual(docker.calls, [])

    def test_failed_removal_keeps_the_project_recorded(self):
        cleanup.record_project(self.home, PROJECT)
        docker = self.docker()
        docker.answers = {("rm",): 1, **docker.answers}
        with self.assertRaises(StackError):
            cleanup.cleanup(home=self.home, runner=docker)
        self.assertEqual(len(cleanup.recorded(self.home)), 1)


class Doctor(TempHome):
    def report(self, system="Linux", **changes):
        info = {"OSType": "linux", "NCPU": 16, "MemTotal": 32 * 1024 ** 3, "CgroupVersion": "2",
                "ServerVersion": "29", "KernelVersion": "6", "OperatingSystem": "Debian", **changes}
        docker = FakeDocker({("info",): json.dumps(info), ("version",): "amd64\n",
                             ("compose",): "5\n", ("-C",): ""})
        with patch.dict(os.environ, {HOME_ENV: str(self.home)}), \
                patch.object(doctor, "MIN_FREE_BYTES", 0):
            result = doctor.doctor("standard", runner=docker, system=system)
        return result["status"], {c["name"]: c["status"] for c in result["checks"]}

    def test_native_linux_passes(self):
        self.assertEqual(self.report()[0], "PASS")

    def test_docker_in_a_vm_is_dev_only_not_a_failure(self):
        for status, checks in (self.report(system="Darwin"),
                               self.report(OperatingSystem="Docker Desktop")):
            self.assertEqual((status, checks["host_metrics"]), ("DEV_ONLY", "DEV_ONLY"))

    def test_small_host_and_cgroup_v1_fail(self):
        self.assertEqual(self.report(NCPU=2)[1]["cpu_budget"], "FAIL")
        self.assertEqual(self.report(MemTotal=1024 ** 3)[1]["memory_budget"], "FAIL")
        self.assertEqual(self.report(CgroupVersion="1")[0], "FAIL")

    def test_unknown_profile_is_a_configuration_error(self):
        with self.assertRaises(profiles.ConfigError):
            doctor.doctor("huge")


class DiskType(TempHome):
    def disk(self, name, rotational="1", flags="fpu", partition=False):
        block = self.home / "devices" / name
        (block / "queue").mkdir(parents=True)
        (block / "queue/rotational").write_text(rotational + "\n")
        (self.home / "block").mkdir()
        (self.home / "block" / name).symlink_to(block)
        target = block
        if partition:
            target = block / f"{name}1"
            target.mkdir()
            (target / "partition").write_text("1\n")
        (self.home / "dev/block").mkdir(parents=True)
        (self.home / "dev/block/8:1").symlink_to(target)
        (self.home / "cpuinfo").write_text(f"flags\t: {flags}\n")
        return doctor.disk_type(None, sys_root=str(self.home), device=os.makedev(8, 1),
                                cpuinfo=str(self.home / "cpuinfo"))

    def test_rotational_partition_is_hdd(self):
        self.assertEqual(self.disk("sda", partition=True), "HDD")

    def test_solid_state(self):
        self.assertEqual(self.disk("sdb", rotational="0"), "SSD")

    def test_nvme(self):
        self.assertEqual(self.disk("nvme0n1", rotational="0"), "NVMe")

    def test_virtual_disk_is_unknown(self):
        self.assertEqual(self.disk("vda"), "UNKNOWN")

    def test_guest_is_unknown(self):
        self.assertEqual(self.disk("sda", flags="fpu hypervisor"), "UNKNOWN")

    def test_missing_information_is_unknown(self):
        self.assertEqual(doctor.disk_type("/", sys_root=str(self.home)), "UNKNOWN")

class PinnedBuildImages(unittest.TestCase):
    def test_config_images_are_passed_to_our_builds(self):
        import json
        from bench import ROOT
        from singlehost import images
        pins = json.loads((ROOT / "configs/single-host.json").read_text())["images"]
        calls = []

        def runner(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 0, "", "")

        images.build_loadgen("rbsh-0123456789ab", runner)
        images.build_goext("rbsh-0123456789ab", {"revision": "a" * 40, "path": ROOT}, runner)
        for command in calls:
            self.assertIn(f"GO_BUILDER_IMAGE={pins['go_builder']}", command)
            self.assertIn(f"RUNTIME_IMAGE={pins['runtime']}", command)


class LockFilePermissions(unittest.TestCase):
    def test_other_users_can_open_the_lock_under_a_strict_umask(self):
        import os
        import stat
        import tempfile
        from pathlib import Path
        from singlehost import proc
        previous = os.umask(0o077)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                fd = proc._open_lock(Path(tmp) / "lock")
                os.close(fd)
                self.assertEqual(stat.S_IMODE((Path(tmp) / "lock").stat().st_mode), 0o644)
        finally:
            os.umask(previous)


class SuperuserUpsert(unittest.TestCase):
    """About one generated password in 64 starts with "-", which the engine read as a flag."""

    def stack(self, code):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            return subprocess.CompletedProcess(args, code, "", "engine said s3cret no")
        directory = Path(tmp.name) / "stack"
        directory.mkdir()
        return topology.Stack("rbsh-0123456789ab", directory, {}, run), calls

    def test_a_password_starting_with_a_dash_reaches_the_engine_as_an_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "db_password"
            secret.write_text("x")
            fake = Path(tmp) / "ruxbase"
            fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
            fake.chmod(0o700)
            script = topology.SUPERUSER_SCRIPT.replace(topology.PASSWORD_PATH, str(secret))
            ran = subprocess.run(["sh", "-c", script, "ruxbase", "a@b.invalid"], input="-Vsecret\n",
                                 capture_output=True, text=True, check=True,
                                 env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})
        args = ran.stdout.split()
        self.assertEqual(args[args.index("--"):], ["--", "a@b.invalid", "-Vsecret"])
        self.assertLess(args.index(f"--dir={topology.DATA_DIR}"), args.index("--"))

    def test_a_failure_is_raised_at_once_and_logged_without_the_password(self):
        stack, calls = self.stack(1)
        with self.assertRaisesRegex(StackError, "superuser"):
            stack.upsert_superuser("a@b.invalid", "s3cret")
        self.assertEqual(len(calls), 1)
        log = (stack.directory.parent / "upsert-failures.log").read_text()
        self.assertIn("engine said", log)
        self.assertNotIn("s3cret", log)


class ResourceChange(unittest.TestCase):
    def test_limits_can_be_changed_after_the_application_database_was_renamed_away(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        def run(args, **kwargs):
            gone = "psql" in args and args[args.index("-d") + 1] == "ruxbase"
            return subprocess.CompletedProcess(args, 2 if gone else 0, "", "")
        stack = topology.Stack("rbsh-0123456789ab", Path(tmp.name), {}, run)
        with patch.object(topology.Stack, "_write_model"), patch.object(topology.Stack, "stop_app"):
            stack.use_resources(DEV)
        self.assertEqual(stack.settings["resources"], DEV)


if __name__ == "__main__":
    unittest.main()
