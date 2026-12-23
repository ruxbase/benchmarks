# First-trial investigation harness (diagnostic only)

For issue 69: the first exploratory trial ended `FAILED_RECORDED` (14 of 1,000
offers dropped). This harness repeats that workload with a different k6
preallocated VU count and records more evidence. **It is not a competitive or
exploratory workload contract and its results never replace the first trial.**

## What differs from the merged path

Admission, containment, resource capture, network counters, thresholds and the
receipt are the merged code. `diag_trial.py` calls `exploratory_trial.run`
with its `workload_fn` parameter and changes only the k6 command:

- script `diagnostic-read.js` (the merged `point-read.js`, imported, with
  `preAllocatedVUs` set to 10 or 100; `maxVUs` stays 1000);
- raw samples (`--out json`), a k6 log, and an iteration tag on each request.

Scope is enforced: Ruxbase, read, 100 RPS. The receipt is relabelled
`DIAGNOSTIC_VU_VARIANT_TRIAL` (the original is kept as
`exploratory-receipt.as-run.json`), so `reconcile` refuses it.

## Cycle, identical for every variant

1. `fixture_scan.py pre` (logins and GETs only), before the restart so it
   does not warm the new database.
2. Remove the containers, keep the volumes; fresh host receipts and pair.
3. Restore the deployment.
4. Warm-up: the same command at 10 preallocated VUs, `--purpose warmup`. One
   pass over the 1,000 records the trial reads, with its own receipts.
5. Trial: `--purpose trial` at the variant's VU count.
6. `fixture_scan.py post`, then `server_log.py` and `analyze.py`.

Each run also has `sample_host.py` on both hosts (4 Hz) and a 5 Hz ping from
generator to SUT.

## Limitations

- Raw output and tagging cost generator CPU (about 0.5 s of CPU over a 10 s
  run in a stub rehearsal).
- PostgreSQL sampling adds one `psql` backend in the database container; its
  own queries show in `xact_commit` and `blks_hit`. `pg_stat_database` lags.
- Server time is the application's `execTime`; it excludes time queued before
  the request reaches the application's handler.
- Client and server clocks agree only within the declared NTP bound.
- Percentiles from `analyze.py` are nearest-rank, unlike k6's summary.
- One run per variant: differences are not statistically established.
