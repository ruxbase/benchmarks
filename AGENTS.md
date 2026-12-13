# Agent instructions

- Preserve the owner-approved scope: Ruxbase, Supabase Self-Hosted, Appwrite Self-Hosted and TrailBase; PostgreSQL as separate reference. No PocketBase competitor or hosted SaaS results.
- Do not modify the Ruxbase engine, expand features or reopen engineering qualification. No soak, chaos, backup/restore or multi-day campaigns. Synthetic data and isolated disposable environments only; never production.
- Read METHODOLOGY.md and STATUS.md first. Implement small functional changes and regression tests. Do not claim a scenario is implemented, passed or comparable without exact evidence.
- Bound quick, standard and competitive measurements to 5, 25 and 120 minutes respectively (competitive cap covers four BaaS stacks; setup separately reported). Timeouts, failures and unavailable features must be explicit, never replaced with fabricated zeroes.
- No secrets, real customer data, privileged user requests during ranked runs, relaxed durability, selective service exclusion or cherry-picked trials. Record exact revisions/images and all trial evidence.
- Use a branch and PR after repository initialization. No direct pushes to main, self-approval, forced updates, release tags or bypasses. One independent review of methodology/results; owner retains final approval.
- Run `python3 -m unittest discover -s tests -v`; use local integration checks when available. CI smoke is not a VPS performance result. Report blockers, exact revision and tests actually run.
