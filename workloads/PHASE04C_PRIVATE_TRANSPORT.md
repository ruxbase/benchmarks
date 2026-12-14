# Phase 04C.1 — bounded private remote read/query transport

This is operator-only diagnostic plumbing, not a competitive runner or permission to expose a service. Keep the local CLI loopback-only. The new launcher accepts only an explicit RFC1918 SUT address, distinct generator address, port 1024–65535, clean exact checkout, fresh same-session two-host receipts and both raw passing private link receipts. The ephemeral link key rebinds the exact pair of addresses; the route is checked before and after each trial. The fingerprint is not a signature or proof of application identity. The operator must independently verify the SUT API endpoint, source/runtime identity, exclusive private firewall, and encrypted/trusted network before sending any credential. No firewall or binding changes are automated; HTTP itself is plaintext. Never use production or real customer tokens.

After the separate host/link procedure in LINK_ADMISSION.md succeeds, run from the generator with ordinary synthetic credentials in the environment and the same verified medium fixture:
```sh
timeout 90s python3 remote_transport.py --platform ruxbase --mode read \
  --local GENERATOR_PRIVATE_IP --peer SUT_PRIVATE_IP --port 18090 \
  --sut /private/sut.json --generator /private/generator.json \
  --target-receipt /private/link-sut.json --probe-receipt /private/link-generator.json \
  --key-file /private/link.key --dataset /private/medium --out /private/remote-read \
  --confirm-disposable --confirm-trusted-private-network
```
Use the actual approved native API/gateway port for each stack. For Supabase use the normal gateway path, not direct REST; provide only the ordinary user token and anon key. Appwrite requires ordinary JWT and project. Repeat separately with query mode if desired. Exactly one 10 RPS / 10-second trial per invocation, with existing k6 scheduler, canonical semantic validation and three positive/foreign/anonymous checks before and after. No proxy variables forwarded, redirects disabled. Route/receipt changes or missing checks fail closed. Keep private plan and raw evidence local; plan contains the private IP, never upload it. No link key is passed to k6. New receipt kinds are deliberately not accepted by the old local report extractor. No write/mixed, realtime, storage, ranked measurements, remote resource collection or competitive runner here. Actual two-host execution and endpoint identity/transport admission remain open; no claim of physical independence or cryptographic identity. Fresh CI required. 120-minute competitive measurement ceiling unchanged.
