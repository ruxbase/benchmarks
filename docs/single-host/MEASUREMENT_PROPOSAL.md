# Live validation package (RUN 2026-12-22, partially)

**Outcome:** the revised authorization moved it to one VPS. Quick on the baseline passed and was
VERIFIED (`20261222T195218Z-b009fbbe`). The matched comparison ran reduced (concurrency 10,
3 repetitions), passed and was VERIFIED (`20261222T201502Z-ecdf740f`); every cell was UNSTABLE, so
no regression or improvement is established. Standard: NOT_RUN. The write stall was not reproduced
or diagnosed. The budget is used; further runs need new authorization. Raw evidence is kept by the
owner, not in git. The text below is the plan as approved.

One combined package on one owner-designated Linux host (address kept out of the repository).
It does not use the EXTREME or LAN measurement reserves. The owner approved it on 2026-12-22 with
these changes, which replace any conflicting text below:

- The candidate is `d3698deea645acf9d1e43f276f13eff0527bcd05`.
- Total wall time is capped at 60 minutes, including builds, seeding, restores and cleanup.
- Order: preflight, Quick, comparison (at least three runs), then Standard if it is projected to
  fit. Otherwise a bounded subset runs, labelled incomplete Standard validation.
- Extended is not run.

| Item | Command | Trials | Measured | Warm-up |
|---|---|---|---|---|
| Quick | `./ruxbench quick` | 12 | 60 s | 24 s |
| Standard | `./ruxbench standard` | 72 | 576 s | 144 s |
| Matched comparison | see below | 72 | 360 s | 144 s |
| **Total** | | **156** | **996 s** | **312 s** |

```sh
./ruxbench compare --profile extended --scenario read_one,list,create,patch --concurrency 10,50,100 --duration 5 --runs 3 --max-measured-seconds 600 --baseline 45184bc3ee5eb05ea30e58bac8374c1bd958febf --candidate d3698deea645acf9d1e43f276f13eff0527bcd05
```

The baseline is the locked revision. The comparison plans 360 measured seconds; its cap is 600 so
that one hung trial (charged its real time) does not leave later trials unrun.

## Preparation and wall time (estimates, not measured on the target host)

Observed on a macOS arm64 Docker VM with the `dev` profile at 10,000 posts: provisioning about 2 minutes,
reset plus restart about 2 to 4 s per trial, a cold 8-trial run 3 min 6 s with a warm build cache.
Nothing has been observed at 100,000 posts or on a spinning disk.

| Item | Preparation | Expected total wall time |
|---|---|---|
| Quick | cold image build, 10,000-post seed, 12 resets | 8 to 20 min |
| Standard | 200,700-row API seed (tens of minutes), snapshot, 72 resets | 1 to 3 h |
| Comparison | two builds, 10,000-post seed per revision, 72 resets | 20 to 45 min |

The 2 to 5 and 12 to 20 minute targets for warm Quick and Standard runs are **not** demonstrated.
Every trial now starts from a restored database, which on an HDD may dominate Standard wall time.

## What approval covers

Install nothing on the host beyond what `./ruxbench doctor` reports missing (ask first), run the three
items once, `./ruxbench verify` each, `./ruxbench cleanup`, and report times, failures and limitations.
No ranking, publication or performance claim follows from it.

## Acceptance checks

`COMPLETE` and `PASS`; `verify` succeeds; effective limits and zero swap confirmed from cgroups; all
resource figures present or explicitly `NOT_MEASURED`; no generator-saturated trial counted as valid;
disk type recorded.
