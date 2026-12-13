# Runtime admission — inventory slice

Read-only local Docker inventory; not a complete admission certificate. Run only on a dedicated disposable rbbench project. Example for the existing Ruxbase diagnostic stack:

```sh
python3 runtime_inventory.py --project rbbench-EXAMPLE --services app,postgres --origin http://127.0.0.1:18090 --cpu-budget 5 --memory-budget 6g --out /private/runtime-inventory --confirm-disposable
```

Use exact actual project and complete declared running service list. 120-second audit budget outside competitive measurement. Capture image IDs/repository digests, explicit CPU quota and memory limits, aggregate limits, stable container generation and membership, local published port binding, non-volume mounts and namespace/device review flags, other running Docker container count. No raw environment, mount paths, command arguments or unrelated container identities emitted. `lock_candidate` is an observation, not an approved lock. Independently review expected service inventory, upstream registry digests and config/limits, then pass a separate reviewed JSON lock (`--expected-lock`) using the same schema. Exit 0 only for exact lock match without flagged issues, 1 review required, 2 incomplete. Local builds without repository digests are flagged rather than silently accepted; source-to-image provenance requires separate verification. No source lock changes from a CI observation. CI exercises actual Docker on a protocol double, not a BaaS qualification.

Remaining: verify full official topology, local build provenance, TrailBase native binary checksum and process/cgroup limits (not Docker inventory), host exclusivity and contention, independent generator and network, effective cgroup limits beyond Docker configuration (cpuset/ancestor quotas), strict RLS and equivalent workload review. Bind mounts in official stacks need explicit review, not removal merely to pass the checker. Do not treat `RUNTIME_LOCK_CHECK_PASS` as permission to rank or publish. No change to 120-minute competitive cap.
