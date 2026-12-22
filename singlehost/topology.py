"""The disposable Compose stack: PostgreSQL, one application container and the load generator."""
from __future__ import annotations

from dataclasses import dataclass, field
import http.client
import os
from pathlib import Path
import re
import secrets
import time
from typing import Any

from bench import ROOT
from singlehost.cleanup import check_project, cleanup, record_project, remove_project, stack_dir
from singlehost.doctor import doctor
from singlehost.proc import (PRIVATE_FILE, CommandError, Runner, StackError, checked, execute, private_dir, write_private,
                             write_private_json)

__all__ = ["Stack", "Variant", "cleanup", "compose_model", "create_stack", "doctor",
           "new_project", "remove_project"]

MIB = 1024 ** 2
DB_USER = "bench_owner"
DB_NAME = "ruxbase"
APP_PORT = 8090
BASE_URL = f"http://app:{APP_PORT}"
DATA_DIR = "/app/ruxbase_data"
SHM_BYTES = 256 * MIB  # The 64 MiB Docker default makes parallel queries fail; still in mem_limit.
# The password exists in one file of the private stack directory. Containers read it there, so it
# is in no argument list, no `docker inspect` output and no Compose file.
PASSWORD_FILE = "db_password"
PASSWORD_PATH = "/run/ruxbench/db_password"
PASSWORD_MODE = 0o444  # Read by other uids inside the containers; the host directory is 0700.
# The engine takes its connection string only from DATABASE_URL (or a flag, which is worse).
WITH_DATABASE = (f'set -eu; password=$(cat {PASSWORD_PATH}); '
                 f'export DATABASE_URL="postgres://{DB_USER}:$password@postgres:5432/{DB_NAME}'
                 '?sslmode=disable"; unset password; ')
APP_SCRIPT = WITH_DATABASE + 'exec ruxbase "$@"'
# `superuser upsert` accepts the password only as an argument, so this one is visible in the
# container's process list while the command runs. fixtures.provision replaces it at once.
SUPERUSER_SCRIPT = ("IFS= read -r secret; " + WITH_DATABASE
                    + f'exec ruxbase superuser upsert "$1" "$secret" --dir={DATA_DIR}')
HEALTH_TIMEOUT = 180
UPSERT_ATTEMPTS = 3
CHECKPOINT_TIMEOUT = 600
UPSERT_RETRY_SECONDS = 2
URL_CREDENTIALS = re.compile(r"(\w+://)[^/\s]*@")
HEALTH_POLL = 0.25
POSTGRES_COMMAND = ["postgres", "-c", "wal_level=logical", "-c", "max_replication_slots=10",
                    "-c", "max_wal_senders=10", "-c", "max_slot_wal_keep_size=1GB"]


@dataclass(frozen=True)
class Variant:
    """What the single application container runs. JS hooks and strict row-level security are
    on only for the scenarios that measure them, so they cannot slow the others."""
    image: str
    js_hooks: bool = False
    strict_rls: bool = False


def new_project() -> str:
    return "rbsh-" + secrets.token_hex(6)


def _limits(resources: dict) -> dict:
    memory = resources["memory_mib"] * MIB
    limits = {"cpus": resources["cpus"], "mem_limit": memory, "memswap_limit": memory}
    return {**limits, "cpuset": resources["cpuset"]} if resources.get("cpuset") else limits


def _bind(source: Path, target: str) -> dict:
    return {"type": "bind", "source": str(source), "target": target, "read_only": True,
            "bind": {"create_host_path": False}}


def _password_bind(secrets_dir: Path) -> dict:
    # Beside the secrets directory, which the load generator mounts and which must not hold it.
    return _bind(secrets_dir.parent / PASSWORD_FILE, PASSWORD_PATH)


def _postgres(image: str, resources: dict, secrets_dir: Path) -> dict:
    return {
        "image": image, "command": POSTGRES_COMMAND, "shm_size": SHM_BYTES,
        "environment": {"POSTGRES_USER": DB_USER, "POSTGRES_DB": DB_NAME,
                        "POSTGRES_PASSWORD_FILE": PASSWORD_PATH},
        "healthcheck": {"test": ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", DB_USER,
                                 "-d", DB_NAME],
                        "interval": "3s", "timeout": "3s", "retries": 40},
        "volumes": ["pgdata:/var/lib/postgresql", _password_bind(secrets_dir)], **_limits(resources),
    }


def _app(variant: Variant, resources: dict, secrets_dir: Path) -> dict:
    command = ["serve", f"--http=0.0.0.0:{APP_PORT}", f"--dir={DATA_DIR}",
               "--automigrate=false", "--hooksWatch=false"]
    service = {
        "image": variant.image, "pull_policy": "never",
        # Compose reads "$$" as "$". `exec` leaves the engine as process 1.
        "entrypoint": ["/bin/sh", "-c", APP_SCRIPT.replace("$", "$$"), "ruxbase"],
        "command": command,
        # No published value: Docker picks a free ephemeral loopback port.
        "ports": [{"target": APP_PORT, "host_ip": "127.0.0.1", "protocol": "tcp"}],
        "volumes": [f"appdata:{DATA_DIR}", _password_bind(secrets_dir)], **_limits(resources),
    }
    if variant.js_hooks:
        service["command"] = [*command, "--hooksDir=/hooks"]
        service["volumes"] = [*service["volumes"], _bind(ROOT / "extensions/js", "/hooks")]
    if variant.strict_rls:
        service["environment"] = {"RUXBASE_RLS_STRICT": "true"}
    return service


def _idle(image: str, resources: dict, secrets_dir: Path) -> dict:
    return {"image": image, "entrypoint": ["sleep", "infinity"], "init": True,
            "user": f"{os.getuid()}:{os.getgid()}",  # Reads the 0600 credentials mount.
            "volumes": [_bind(secrets_dir, "/secrets")], **_limits(resources)}


def compose_model(project: str, *, variant: Variant, loadgen_image: str, postgres_image: str,
                  resources: dict, secrets_dir: Path, k6_image: str | None = None) -> dict:
    services = {"postgres": _postgres(postgres_image, resources["postgres"], secrets_dir),
                "app": _app(variant, resources["app"], secrets_dir),
                "loadgen": {**_idle(loadgen_image, resources["loadgen"], secrets_dir),
                            "pull_policy": "never"}}
    if k6_image:
        k6 = _idle(k6_image, resources["loadgen"], secrets_dir)
        services["k6"] = {**k6, "volumes": [*k6["volumes"],
                                            _bind(ROOT / "workloads", "/workloads")]}
    return {"name": check_project(project), "services": services,
            "networks": {"default": {"driver": "bridge"}},
            "volumes": {"pgdata": {}, "appdata": {}}}


@dataclass
class Stack:
    """Operations on one running project. Every command is bounded and argument-list only."""
    project: str
    directory: Path
    settings: dict[str, Any]  # compose_model keywords except the variant
    runner: Runner = execute
    variant: Variant | None = field(default=None)

    @property
    def secrets_dir(self) -> Path:
        return self.directory / "secrets"

    def compose(self, *args: str, label: str, **kwargs: Any) -> str:
        command = ["docker", "compose", "--project-name", self.project, "--env-file",
                   str(self.directory / ".env"), "-f", str(self.directory / "compose.json"), *args]
        return checked(self.runner, command, label, **kwargs)

    def _write_model(self, variant: Variant) -> None:
        model = compose_model(self.project, variant=variant, secrets_dir=self.secrets_dir,
                              **self.settings)
        write_private_json(self.directory / "compose.json", model)
        self.variant = variant

    def start_services(self, variant: Variant) -> None:
        """Start everything except the application."""
        self._write_model(variant)
        idle = [s for s in ("loadgen", "k6") if s != "k6" or self.settings.get("k6_image")]
        self.compose("up", "-d", "--wait", "postgres", *idle, label="starting services",
                     timeout=600)

    def start_app(self, variant: Variant | None = None) -> None:
        """Start the application, recreating its container only when the variant changes."""
        wanted = variant or self.variant
        if wanted is None:
            raise StackError("no application variant selected")
        if wanted != self.variant:
            self._write_model(wanted)
        self.compose("up", "-d", "--no-deps", "app", label="starting the application", timeout=300)
        self.wait_healthy()

    def use_resources(self, resources: dict) -> None:
        """Recreate the database and load generator containers with other limits. The volumes,
        and so the template databases, stay; caches in memory are dropped."""
        self.stop_app()
        # So that stopping the database needs no crash recovery. Run in the maintenance database:
        # the application's own has been renamed to a template by now.
        self.psql("CHECKPOINT;", database="postgres", timeout=CHECKPOINT_TIMEOUT)
        self.settings = {**self.settings, "resources": resources}
        self._write_model(self.variant)
        idle = [s for s in ("loadgen", "k6") if s != "k6" or self.settings.get("k6_image")]
        self.compose("up", "-d", "--wait", "--force-recreate", "postgres", *idle,
                     label="applying resource limits", timeout=600)

    def stop_app(self) -> None:
        self.compose("stop", "app", label="stopping the application", timeout=120)

    def restart(self, service: str) -> None:
        """Kill whatever a timed-out exec left running inside an idle container."""
        self.compose("restart", "-t", "1", service, label=f"restarting {service}", timeout=120)

    def container(self, service: str) -> str:
        ids = self.compose("ps", "--all", "-q", service, label="listing containers").split()
        if len(ids) != 1 or not re.fullmatch(r"[0-9a-f]{64}", ids[0]):
            raise StackError(f"expected exactly one {service} container")
        return ids[0]

    def containers(self) -> dict[str, str]:
        names = ["app", "postgres", "loadgen", *(["k6"] if self.settings.get("k6_image") else [])]
        return {name: self.container(name) for name in names}

    def app_port(self) -> int:
        output = self.compose("port", "app", str(APP_PORT), label="reading the local port").strip()
        host, _, port = output.rpartition(":")
        if host != "127.0.0.1" or not port.isdigit() or not 1024 <= int(port) <= 65535:
            raise StackError("the application is not bound to a loopback port")
        return int(port)

    def is_healthy(self) -> bool:
        connection = http.client.HTTPConnection("127.0.0.1", self.app_port(), timeout=5)
        try:
            connection.request("GET", "/api/health?ready")
            return connection.getresponse().status == 200
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()

    def wait_healthy(self, timeout: float = HEALTH_TIMEOUT) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                if self.is_healthy():
                    return
            except StackError:
                pass  # No published port yet, or the container is still being replaced.
            time.sleep(HEALTH_POLL)
        raise StackError("the application did not become healthy in time")

    def exec(self, service: str, *command: str, label: str, stdin: str | None = None,
             timeout: float = 120, env: dict | None = None) -> str:
        """`env` values reach the container by name, so they never appear in the argument list."""
        names = [part for key in (env or {}) for part in ("-e", key)]
        extra = {"env": {**os.environ, **env}} if env else {}
        return self.compose("exec", "-T", *names, service, *command, label=label, stdin=stdin,
                            timeout=timeout, **extra)

    def psql(self, sql: str, *, database: str = DB_NAME, timeout: float = 120) -> str:
        return self.exec("postgres", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", DB_USER,
                         "-d", database, label="PostgreSQL statement", stdin=sql, timeout=timeout)

    def sample_query(self, container: str, sql: str) -> str:
        """Plain `docker exec`: starting Compose every second would disturb the measurement."""
        return checked(self.runner, ["docker", "exec", container, "psql", "-XqAt", "-U", DB_USER,
                                     "-d", DB_NAME, "-c", sql], "resource query", timeout=10)

    def upsert_superuser(self, email: str, password: str) -> None:
        """Retried: the command is an idempotent upsert and has failed intermittently right after
        the application started. The engine's output is kept privately, without the password."""
        for attempt in range(1, UPSERT_ATTEMPTS + 1):
            try:
                self.exec("app", "/bin/sh", "-c", SUPERUSER_SCRIPT, "ruxbase", email,
                          stdin=password + "\n", label="creating the disposable superuser")
                return
            except CommandError as exc:
                output = URL_CREDENTIALS.sub(r"\1<redacted>@",
                                             (exc.stdout + exc.stderr).replace(password,
                                                                              "<redacted>"))
                # Beside the stacks, so that removing this one does not remove the evidence.
                private_log = self.directory.parent / "upsert-failures.log"
                with private_log.open("a") as log:
                    log.write(f"{self.project} attempt {attempt}: {output[-2000:]}\n")
                private_log.chmod(PRIVATE_FILE)
                if attempt == UPSERT_ATTEMPTS:
                    raise
                time.sleep(UPSERT_RETRY_SECONDS)


def create_stack(home: Path, *, project: str | None = None, runner: Runner = execute,
                 **settings: Any) -> Stack:
    """Record ownership first, then write the private Compose inputs. Starts nothing."""
    name = check_project(project or new_project())
    record_project(home, name)
    directory = stack_dir(home, name)
    private_dir(directory.parent)
    private_dir(directory)
    private_dir(directory / "secrets")
    write_private(directory / ".env", "")  # Named explicitly, so that Compose reads no other one.
    write_private(directory / PASSWORD_FILE, secrets.token_hex(32))
    (directory / PASSWORD_FILE).chmod(PASSWORD_MODE)
    return Stack(name, directory, settings, runner)
