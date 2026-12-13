# Resource diagnostic

Run in a dedicated disposable Linux Docker host during a short workload, from a separate terminal:

```sh
python3 resources.py --project rbbench-your-project --services app,postgres --out /private/resources.jsonl --seconds 15 --interval 2 --confirm-disposable
```

The sampler reads only the local Unix Docker socket. Supply the full expected service inventory (one running container per service; replicas/init jobs currently require a future extension). It rejects incomplete membership and records container image IDs, repository digests when available, CPU quota/period, configured memory limits, and sampled aggregate CPU/memory. Docker stats percentages use 100% per core; memory is Docker-reported sampled usage, not RSS or measured peak. The observed stack sample sum is not a proof of host exclusivity, cgroup enforcement or matched topology. Initial inventory and final membership checks have separate bounded command timeouts; an external wall deadline is still recommended. CI captures a real disposable PG container alongside pgbench as a diagnostic. Do not rank any platform until topology, resource accounting, workload alignment and runtime pins are verified.
