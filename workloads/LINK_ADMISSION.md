# Phase 03C.2 — Private link and generator capacity (proposal)

Run only on two explicitly disposable, owner-controlled hosts with fresh passing host-preflight receipts from the same checkout/session. No public IP, DNS, proxy, redirect, scanning, application target, privileged operation, or firewall change. Use an owner-approved private network/firewall allowing only the intended generator to TCP 18491 on the SUT; HTTP is intentionally synthetic plaintext, not proof of encrypted private transport. Do not expose the endpoint publicly. Transfer the same ephemeral 32-byte hex key in a mode-0600 file through a secure operator channel, never commit or print it. Use explicit RFC1918 addresses and verify actual private route independently. Tool requires Linux iproute2, Go for the synthetic target build, and k6 2.4.0 on generator. No dependencies added to any BaaS.

Build on SUT from exact clean checkout:
```sh
go build -trimpath -o /tmp/rb-link-target workloads/link-target.go
```
Generate key once (on owner-controlled host; copy securely):
```sh
(umask 077; python3 -c 'import secrets; print(secrets.token_hex(32))' > /tmp/rb-link.key)
```
With BOTH preflight receipts available on each machine, replace addresses and paths. Start SUT first, then generator promptly. Target stops automatically after 150 seconds; only the exact peer and key can retrieve the fixed 1 KiB payload. It will not serve more than 70,000 accepted requests.
```sh
python3 link_admission.py serve --local SUT_PRIVATE_IP --peer GENERATOR_PRIVATE_IP --key-file /tmp/rb-link.key --sut /tmp/rb-sut-preflight.json --generator /tmp/rb-generator-preflight.json --binary /tmp/rb-link-target --out /tmp/rb-link-sut.json --confirm-disposable
python3 link_admission.py probe --local GENERATOR_PRIVATE_IP --peer SUT_PRIVATE_IP --key-file /tmp/rb-link.key --sut /tmp/rb-sut-preflight.json --generator /tmp/rb-generator-preflight.json --out /tmp/rb-link-generator.json --confirm-disposable
```
Proposed thresholds: 20 exact HTTP probes p95 <=5ms (nearest rank), 100/1000/5000 offered RPS for 10s each, every offered iteration accounted (nominal or +1 terminal tick), zero invalid/dropped, synthetic HTTP p95 <=10ms, generator host busy <=75%, steal <=2%, iowait <=5%, >=2 GiB memory headroom. No automatic retry. Generator samples cover short load windows; not continuous proof of headroom. A failed test is not proof that generator specifically caused it; target/network can also limit it. SUT target counters and generator receipts must be compared and independently reviewed; automated cross-receipt binding is still pending. No private addresses or key in receipts. Clean up the key and temporary target after receipt transfer; retain failed receipts. No sustained throughput claim. Hosted CI runs only loopback at 100/500 RPS; generator headroom not assessed on shared hardware. Physical independence, actual remote topology, network security, VPS envelope, and owner approval remain open. No ranking.
