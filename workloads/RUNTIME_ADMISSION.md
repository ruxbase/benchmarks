# Runtime admission — inventory slice

Read-only local Docker inventory; not a complete admission certificate. Run only on a dedicated disposable rbbench project. Example for the existing Ruxbase diagnostic stack:

```sh
python3 runtime_inventory.py --project rbbench-EXAMPLE --services app,postgres --origin http://127.0.0.1:18090 --cpu-budget 5 --memory-budget 6g --out /private/runtime-inventory --confirm-disposable
```

Use exact actual project and complete declared running service list. 120-second audit budget outside competitive measurement. Capture image IDs/repository digests, explicit CPU quota and memory limits, aggregate limits, stable container generation and membership, local published port binding, non-volume mounts and namespace/device review flags, other running Docker container count. No raw environment, mount paths, command arguments or unrelated container identities emitted. `lock_candidate` is an observation, not an approved lock. Independently review expected service inventory, upstream registry digests and config/limits, then pass a separate reviewed JSON lock (`--expected-lock`) using the same schema. Exit 0 only for exact lock match without flagged issues, 1 review required, 2 incomplete. Local builds without repository digests are flagged rather than silently accepted; source-to-image provenance requires separate verification. No source lock changes from a CI observation. CI exercises actual Docker on a protocol double, not a BaaS qualification.

Remaining: verify full official topology, local build provenance, TrailBase native binary checksum and process/cgroup limits (not Docker inventory), host exclusivity and contention, independent generator and network, effective cgroup limits beyond Docker configuration (cpuset/ancestor quotas), strict RLS and equivalent workload review. Bind mounts in official stacks need explicit review, not removal merely to pass the checker. Do not treat `RUNTIME_LOCK_CHECK_PASS` as permission to rank or publish. No change to 120-minute competitive cap.

## Native TrailBase inventory

`python3 native_runtime.py --pid <PID> --binary /private/trail --archive /private/trailbase.zip --port 18400 --confirm-disposable`

Linux only, same ordinary UID, explicit disposable process. Verify pinned v0.37.5 archive SHA-256, hash its unique `trail` member without extraction, compare with `/proc/PID/exe`, check PID generation and loopback listener ownership via procfs socket inodes. Inspect visible cgroup v2 ancestor CPU quotas/memory limits and process leader affinity; reject hidden mount roots, preserve unavailable limits explicitly. These are observed upper bounds, not dedicated allocations: sibling contention, thread-specific affinity, cgroup namespace visibility and host exclusivity require independent review. No cgroup creation, process changes, or automatic admission. Always REVIEW_REQUIRED on verified identity; INCOMPLETE for identity failures. CI attaches the observation to the actual pinned binary run; no performance score. Archive hash is the historical verified release pin; executable hash is observed, not a separately signed upstream attestation.

## Actual diagnostic platform observations

The live Ruxbase, Supabase and Appwrite CI jobs now attach `LIVE_PLATFORM_RUNTIME_OBSERVATION` after the real native workload checks, before cleanup. Bind exact declared services (Ruxbase 2, Supabase subset 6, official Appwrite 20), configured image references and local resolved image IDs to the running containers; verify repo digest if requested as part of the reference; recheck membership and generations. No service excluded and no runtime/source lock automatically approved. Use existing Ruxbase 5 CPU/6 GiB diagnostic budget only as an audit comparison (not an allocation or approved competitive budget); retain missing limits, local build provenance and mount flags. TrailBase actual binary observation remains separate. Source pins are intended source identities, not cryptographic build provenance. CI observations can identify candidates for later independent review, not substitutes for VPS observations or registry verification. New live CI pending.
