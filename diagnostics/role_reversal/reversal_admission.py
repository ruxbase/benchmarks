"""Admission for the owner-authorised VPS role-reversal diagnostic. Never ranked.

The original Generator runs as the SUT and the original SUT runs as the
Generator. The new SUT has 6 vCPUs and about 11.7 GiB, below the official SUT
floors in configs/host-admission.json, so official Host Pair Admission refuses
it. This module records that refusal and applies its own diagnostic floor. It
edits nothing official and its output cannot be reconciled as a competitive or
exploratory result.
"""
import hashlib
import os
import time
from pathlib import Path

import exploratory_trial as x
import host_admission as h
import link_admission as link
import vps_envelope as venv

CLASSIFICATION = "ROLE_REVERSAL_DIAGNOSTIC_ONLY"
COMPETITIVE = "NOT_ESTABLISHED_ROLE_REVERSAL"
TOLERATED_SUT_ISSUES = frozenset({"CPU_CAPACITY", "MEMORY_CAPACITY"})
MIN_SUT_CPUS = 6
MIN_SUT_MEMORY_BYTES = 11 * 1024 ** 3
SCOPE = {"platform": "ruxbase", "mode": "read", "rate": 100}
# The only authorised runs, in order: (cycle, purpose, preallocated VUs).
SLOTS = (("a", "warmup", 10), ("a", "trial", 10), ("b", "warmup", 10), ("b", "trial", 100))
CONFIRMATIONS = ("confirm_disposable", "confirm_role_reversal", "confirm_exclusive_workload",
                 "confirm_trusted_private_network")
SESSION_KEYS = ("classification", "role_reversal", "ranked_ready", "trial_id", "source_commit",
                "source_tree", "nonce", "host_receipt_sha256", "link_receipt_sha256",
                "historical_host_receipt_sha256", "link_evidence_status", "link_evidence_topology",
                "official_admission", "competitive_admission")


def need(ok, msg):
    if not ok:
        raise ValueError(msg)


def _check_receipt(role, row, now):
    """One fresh host receipt; returns the official issues it reports about itself."""
    need(isinstance(row, dict) and row.get("schema") == 1 and row.get("kind") == "HOST_PREFLIGHT"
         and row.get("role") == role and row.get("ranked_ready") is False
         and row.get("execution") == "OPERATOR_LOCAL_READ_ONLY"
         and row.get("profile_sha256") == h.profile_hash(), "host evidence shape mismatch")
    issues = h.issues(row)
    status = "BLOCKED" if issues else "HOST_PREFLIGHT_REVIEW_REQUIRED"
    need(row.get("issues") == issues and row.get("status") == status,
         "host evidence misreports its own issues")
    for key, pattern in (("nonce", h.HEX32), ("machine_fingerprint", h.HEX64),
                         ("boot_fingerprint", h.HEX64), ("source_commit", h.HEX40),
                         ("source_tree", h.HEX40)):
        need(isinstance(row.get(key), str) and pattern.fullmatch(row[key]), "invalid host evidence identity")
    start, end = row.get("started_unix"), row.get("ended_unix")
    need(type(start) is int and type(end) is int and 29 <= end - start <= 36
         and 0 <= now - end <= h.profile()["max_pair_age_seconds"], "stale or invalid host window")
    return issues


def diagnostic_pair(sut, generator, now=None):
    """Every Host Pair condition except SUT capacity, which is recorded as refused."""
    now = int(time.time()) if now is None else now
    sut_issues = _check_receipt("sut", sut, now)
    need(not _check_receipt("generator", generator, now), "generator host evidence not admitted")
    need(set(sut_issues) <= TOLERATED_SUT_ISSUES, "SUT fails a condition other than capacity")
    need(sut["effective_cpus"] >= MIN_SUT_CPUS and sut["memory_bytes"] >= MIN_SUT_MEMORY_BYTES,
         "SUT below the diagnostic floor")
    need(all(sut[k] == generator[k] for k in ("nonce", "source_commit", "source_tree", "profile_sha256")),
         "host evidence session mismatch")
    need(all(sut[k] != generator[k] for k in ("machine_fingerprint", "boot_fingerprint")),
         "same or cloned host identity")
    need(abs(sut["ended_unix"] - generator["ended_unix"]) <= h.profile()["max_pair_end_skew_seconds"],
         "host observation windows too far apart")
    limits = h.profile()["roles"]["sut"]
    return {"classification": CLASSIFICATION, "ranked_ready": False,
            "source_commit": sut["source_commit"], "source_tree": sut["source_tree"],
            "official_admission": {
                "result": "REFUSED" if sut_issues else "NOT_REFUSED", "sut_issues": sut_issues,
                "profile_sha256": h.profile_hash(), "sut_effective_cpus": sut["effective_cpus"],
                "sut_memory_bytes": sut["memory_bytes"],
                "required_effective_cpus": limits["min_effective_cpus"],
                "required_memory_bytes": limits["min_memory_bytes"]}}


def check_captures(sut, generator, sut_exit, generator_exit, nonce, commit, now=None):
    """Judge the two official captures of one cycle.

    The official answer for this SUT is a refusal (exit 2 with a BLOCKED
    receipt), so the exit code alone admits nothing: the receipts of this
    session must say exactly which conditions refused it.
    """
    need(generator_exit == 0, "the Generator did not pass official host capture")
    need(sut_exit == 2, "the SUT capture did not end with the official refusal")
    need(isinstance(sut, dict) and isinstance(generator, dict), "host receipt is not a record")
    record = diagnostic_pair(sut, generator, now)
    need(record["official_admission"]["result"] == "REFUSED", "the SUT receipt records no official refusal")
    need(sut["nonce"] == nonce, "host receipts belong to another session")
    need(record["source_commit"] == commit, "host receipts were taken at another revision")
    return record


def check_reversed_identity(role, machine_id, hist_sut, hist_gen):
    """Each host must be the machine that held the other role in the preserved campaign."""
    need(role in ("sut", "generator"), "unknown host role")
    x.check_current_host_is_historical(hist_gen if role == "sut" else hist_sut, machine_id)


def current_identity():
    """This host and checkout. Run from the checkout root."""
    boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip().replace("-", "")
    return {"machine_id": x.read_machine_id(), "boot_id": boot_id,
            "commit": h.command(["git", "rev-parse", "HEAD"]),
            "tree": h.command(["git", "rev-parse", "HEAD^{tree}"]),
            "clean": not h.command(["git", "status", "--porcelain", "--untracked-files=all"])}


def check_host(receipt, identity):
    need(h.fingerprint("machine", receipt["nonce"], identity["machine_id"]) == receipt["machine_fingerprint"]
         and h.fingerprint("boot", receipt["nonce"], identity["boot_id"]) == receipt["boot_fingerprint"],
         "current host differs from preflight")
    need(identity["commit"] == receipt["source_commit"] and identity["tree"] == receipt["source_tree"]
         and identity["clean"] is True, "checkout differs from preflight")


def check_live_resources(cpu, memory_bytes, swap_bytes):
    need(cpu >= MIN_SUT_CPUS and memory_bytes >= MIN_SUT_MEMORY_BYTES and swap_bytes == 0,
         "live SUT resources differ from the diagnostic floor")


def live_sut(receipt):
    """Stands in for vps_envelope.live_host, whose official floors this host does not meet."""
    check_host(receipt, current_identity())
    cpu, cap, _ = h.cgroup_observation()
    memory = h.memory(Path("/proc/meminfo").read_text())
    effective = memory["memory_bytes"] if cap is None else min(memory["memory_bytes"], cap)
    check_live_resources(cpu, effective, memory["swap_bytes"])


def authorize(args):
    need(all(getattr(args, flag, False) is True for flag in CONFIRMATIONS),
         "explicit disposable, role-reversal, exclusive and private-network confirmation required")
    need(isinstance(args.trial_id, str) and x.HEX32.fullmatch(args.trial_id), "invalid trial id")


def bind_session(args, role):
    """Deterministic session of this host for one run: fresh receipts plus preserved evidence."""
    authorize(args)
    sut, sh = link.receipt(args.sut)
    generator, gh = link.receipt(args.generator)
    record = diagnostic_pair(sut, generator)
    identity = current_identity()
    check_host(sut if role == "sut" else generator, identity)
    target, th = link.receipt(args.target_receipt)
    probe, ph = link.receipt(args.probe_receipt)
    hist_sut, hsh = link.receipt(args.historical_sut)
    hist_gen, hgh = link.receipt(args.historical_generator)
    evidence = x.assess_link_evidence(target, probe, preserved=(hist_sut, hsh, hist_gen, hgh))
    need(evidence["recorded_status"] == "FAILED_RECORDED_NOT_A_PASS",
         "the preserved failed link evidence is required")
    check_reversed_identity(role, identity["machine_id"], hist_sut, hist_gen)
    return {"classification": CLASSIFICATION, "role_reversal": True, "ranked_ready": False,
            "trial_id": args.trial_id, "source_commit": record["source_commit"],
            "source_tree": record["source_tree"], "nonce": sut["nonce"],
            "host_receipt_sha256": {"sut": sh, "generator": gh},
            "link_receipt_sha256": {"target": th, "generator": ph},
            "historical_host_receipt_sha256": {"original_sut": hsh, "original_generator": hgh},
            "link_evidence_status": evidence["recorded_status"],
            "link_evidence_topology": "ORIGINAL_ROLES_BEFORE_REVERSAL",
            "official_admission": record["official_admission"],
            "competitive_admission": COMPETITIVE}


def resource_session(binding, trial_id, sut_ip, generator_ip, port):
    need(binding["trial_id"] == trial_id, "trial identity mismatch")
    envelope = (venv.ROOT / "configs/resource-envelope.json").read_bytes()
    return {**{key: binding[key] for key in SESSION_KEYS},
            "endpoint": x.endpoint_binding(sut_ip, generator_ip, port),
            "resource_profile_sha256": hashlib.sha256(envelope).hexdigest()}


def check_scope(args):
    """Return the preallocated VUs of an authorised run; refuse everything else."""
    for name, value in SCOPE.items():
        need(getattr(args, name, None) == value, f"diagnostic scope requires {name}={value}")
    for cycle, purpose, preallocated in SLOTS:
        if (args.cycle, args.purpose) == (cycle, purpose):
            return preallocated
    raise ValueError("unauthorised diagnostic run")


# Durable campaign state, kept beside the claimed slots. A later run needs positive
# proof that everything before it passed, so an interrupted run also blocks it.
STOPPED = "STOPPED"


def _slot_names():
    return [f"{index}-{cycle}-{purpose}" for index, (cycle, purpose, _) in enumerate(SLOTS)]


def _slot_index(cycle, purpose):
    order = [(c, p) for c, p, _ in SLOTS]
    need((cycle, purpose) in order, "unauthorised diagnostic run")
    return order.index((cycle, purpose))


def _create(path, text=""):
    """Write a new ledger entry. Entries are never rewritten or removed."""
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
        handle.write(text)


def _open_ledger(ledger):
    folder = Path(ledger)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


REVISION = "REVISION"


def bind_revision(ledger, cycle, commit):
    """A campaign runs one authorised revision: cycle a records it, cycle b must match."""
    path = Path(ledger) / REVISION
    if cycle == "a" and not path.exists():
        _create(_open_ledger(ledger) / REVISION, commit + "\n")
    need(path.is_file() and path.read_text().strip() == commit,
         "the campaign is bound to another revision")


def stop_campaign(ledger, reason):
    """Record a mandatory stop. The first reason is kept."""
    try:
        _create(_open_ledger(ledger) / STOPPED, str(reason) + "\n")
    except FileExistsError:
        pass


def check_campaign(ledger, cycle):
    folder = Path(ledger)
    need(not (folder / STOPPED).exists(), "campaign stopped; no further runs")
    need(cycle == "a" or (folder / "a.complete").is_file(), "cycle a did not complete")


def claim_slot(ledger, cycle, purpose):
    """Use up one authorised run. Each is taken once, in order, and never released."""
    index, names = _slot_index(cycle, purpose), _slot_names()
    folder = _open_ledger(ledger)
    check_campaign(folder, cycle)
    need(all((folder / f"{name}.cleared").is_file() for name in names[:index]),
         "authorised runs are taken in order, each after the one before it cleared its gate")
    try:
        _create(folder / names[index])
    except FileExistsError:
        raise ValueError("authorised run already used") from None


def clear_slot(ledger, cycle, purpose, journal_sha256):
    """Record that a claimed run passed its evidence gate."""
    name = _slot_names()[_slot_index(cycle, purpose)]
    check_campaign(ledger, cycle)
    need((Path(ledger) / name).is_file(), "run was never claimed")
    _create(Path(ledger) / f"{name}.cleared", journal_sha256 + "\n")


def complete_cycle(ledger, cycle):
    """Record that both runs of a cycle cleared and reconciled."""
    check_campaign(ledger, cycle)
    names = [name for name, (c, _, _) in zip(_slot_names(), SLOTS) if c == cycle]
    need(names and all((Path(ledger) / f"{name}.cleared").is_file() for name in names),
         "both runs of the cycle must have cleared their gates")
    _create(Path(ledger) / f"{cycle}.complete")


def check_containment(model, sut_ip, port):
    """The API on the private SUT address only; no other service publishes anything."""
    services = model.get("services") if isinstance(model, dict) else None
    need(isinstance(services, dict) and "app" in services, "compose model without an app service")
    for name, service in services.items():
        need(service.get("network_mode") != "host", "host networking is not contained")
        ports = service.get("ports") or []
        if name != "app":
            need(not ports, f"service {name} must not publish ports")
            continue
        need(len(ports) == 1 and ports[0].get("host_ip") == sut_ip
             and str(ports[0].get("published")) == str(port),
             "the API must be published on the private SUT address only")
