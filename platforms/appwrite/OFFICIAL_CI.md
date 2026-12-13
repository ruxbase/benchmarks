# Official Appwrite full-stack diagnostic

The dedicated GitHub-hosted runner starts with no existing containers. The official 2.8.0 installer generates the installation files in a new private directory using its source-supported noninteractive/no-start mode, PostgreSQL backend, combined topology, and loopback ports. DO_NOT_TRACK=1 disables installer reporting. Validate the generated production configuration and all published ports, then start the complete generated Compose service set without removing services or disabling security controls.

The console API creates a fresh synthetic admin account, team, project and setup key with explicit minimal data/health/platform scopes, registers localhost, then closes the console session. Reuse seed_appwrite.py for real ordinary-user login/JWT, persisted canonical values and ACL/read/query/denial checks. No raw logs, passwords, API keys or private configuration are published. The project and volumes are removed only inside the dedicated runner. No production or cloud access.

The 15-minute CI limit includes installer image download, full stack image pulls/startup, provisioning, 300-second seed deadline and cleanup; there is no timed load in this job. No official image digest lock or competitive resource budget asserted. If GitHub runner resources or installation/API contracts fail, retain the sanitized stage receipt and keep live Appwrite unverified; do not weaken topology or controls to obtain a pass.

Source: Appwrite 2.8.0 commit 24e14b4b584fcd0c765b469f4d6b605fe260b316, src/Appwrite/Platform/Tasks/Install.php, tests/e2e/Scopes/ProjectCustom.php, app/config/scopes/project.php, src/Appwrite/Platform/Modules/Project/Http/Project/Platforms/Web/Create.php. Official install reference: https://appwrite.io/docs/advanced/self-hosting/installation.

## Installer output ownership remediation

Run 49096584123 failed with PermissionError during official installer generation before any service started. The installer runs as container root and writes into the private bind mount; host-side chmod/read of generated files was a likely cause, not yet independently confirmed. The new step validates the private directory and four expected regular, single-link files, then uses runner-local noninteractive sudo to transfer ownership of only root-owned outputs to the runner UID/GID. Preserve executable bits, restrict .env to 0600, reject symlinks/hardlinks/unexpected ownership, and record the sanitized stage and errno. No recursive chown, permission relaxation, socket change, service omission or production access. Live rerun required.

## Compose validation follow-up

Run 49097518681 confirmed all four installer files transferred ownership and .env mode 0600; next failure was a ValueError in generated Compose validation, before startup. Pinned Install.php reads _APP_VERSION from its process environment before falling back to APP_VERSION_STABLE; explicitly pass the already selected 2.8.0 release to the official installer (no service or security change). Record each validation predicate as a boolean and only allowlisted assertion names, not raw environment or Compose. Normalize numeric/string port representations while retaining exact loopback binding and expected ports. This is a bounded correction; the exact failing predicate in the previous run was not preserved, and live rerun is required.
