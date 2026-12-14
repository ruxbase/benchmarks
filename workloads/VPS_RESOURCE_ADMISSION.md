# Phase 03C.3 — VPS resource plan and observations (operator-owned)

This is a proposed 5 CPU / 6 GiB / zero-swap whole-stack envelope, not authorization to run or publish. The actual VPS and independent generator have not been accessed by CI. Do not run on production or the separately frozen Ruxbase qualification campaign host while it is in use. Owner must approve budget, dedicated hosts, private transport, and maintenance window. No script in this phase installs, starts, stops, or deletes any service. Plan generation is offline; capture is read-only and rejects GitHub-hosted CI.

## Prepare and review

Use an exact clean checkout and existing official disposable platform deployment. First run the two-host preflight and link pair described in HOST_ADMISSION.md and LINK_ADMISSION.md. Retain all four raw receipts. Prepare an offline unit file and (for Docker) an overlay from the fully resolved, isolated, private Compose model:

```sh
python3 vps_envelope.py prepare --platform ruxbase --model /tmp/rb-original.json --out /tmp/rb-resource-plan
```

Use platform supabase or appwrite for the entire official topology, never a subset. For native TrailBase use prepare without platform/model. Models may contain secrets: keep them mode 0600 outside checkout, do not upload them. Overlay contains only resource fields and service names. Owner reviews and manually installs the generated rbbenchbudget.slice under /run/systemd/system only if no same-name unit/cgroup exists, then reloads systemd and starts the slice. Never overwrite existing units or stop unrelated services. Operator owns privileged actions, cleanup and data/volume locations. Resolve the original Compose files with the appended resource.override.yml using the same project/env, then verify the exact resolved delta:

```sh
python3 vps_envelope.py verify-model --platform ruxbase --original /tmp/rb-original.json --effective /tmp/rb-effective.json --out /tmp/rb-resource-delta.json
```

Only then start the disposable complete stack with the reviewed effective configuration. Use the official pinned images and prior runtime provenance procedures; this verifier does not replace them or prove that the live config is identical to the supplied Compose model. For TrailBase manually launch the pinned binary as the ordinary operator UID/GID in rbbenchbudget-trailbase.service under rbbenchbudget.slice, with loopback listener and a bounded RuntimeMaxSec. Use the established native archive/identity checks; no automatic sudo invocation. The resource capture is not a remote API transport setup.

## Observe before and after a short diagnostic

```sh
python3 vps_envelope.py capture --platform ruxbase --project PROJECT --original /tmp/rb-original.json --effective /tmp/rb-effective.json --phase before --sut /tmp/rb-sut-preflight.json --generator /tmp/rb-generator-preflight.json --target-receipt /tmp/rb-link-sut.json --probe-receipt /tmp/rb-link-generator.json --out /tmp/rb-resource-before.json --confirm-disposable
```

For TrailBase replace Docker project/model arguments with --binary, --archive, --pid (actual MainPID), --port and --platform trailbase. Repeat with phase after and a fresh output path. Both captures require the same still-fresh host/link evidence (15-minute window), same SUT machine/boot identity, exact clean checkout, valid live CPU/memory capacity and zero swap. Docker requires all 2/11/20 services and no unrelated containers, fixed parent and no stricter observed CPU/memory quota; native requires one verified ordinary process generation and its service subtree. This checks snapshots, not continuous enforcement or exclusivity. If provisioning exceeds freshness, preserve failure; do not extend the gate or reuse stale receipts. This is a short diagnostic procedure, not the 120-minute competitive campaign gate.

```sh
python3 vps_envelope.py compare --before /tmp/rb-resource-before.json --after /tmp/rb-resource-after.json --out /tmp/rb-resource-continuity.json
```

Exit 0 means REVIEW_REQUIRED only. Capture failure is INCOMPLETE and exit 2; retain evidence, do not silently retry. Clean up only the owner-created disposable stack/unit, confirm empty cgroup, and retain operator cleanup record. Repeat sequentially for each platform. Actual all-platform observations, verified runtime image/build/config, dedicated-host exclusivity, remote workload transport, aligned telemetry, independent review and explicit owner approval remain required. No competitive execution in this phase.
