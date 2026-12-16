#!/usr/bin/env bash
# One role-reversal diagnostic cycle, run from the operator's machine:
# pre scan, clean restart, fresh admission, warm-up, trial, post scan, evidence.
#
#   SUT_SSH=.. GEN_SSH=.. SUT_IP=.. GEN_IP=.. SUT_PUBLIC_IP=.. run_cycle.sh a|b
#
# Each cycle runs once. Runs are limited by reversal_trial.py's one-shot ledger.
set -uo pipefail

: "${SUT_SSH:?}" "${GEN_SSH:?}" "${SUT_IP:?}" "${GEN_IP:?}" "${SUT_PUBLIC_IP:?}"
readonly CYCLE=${1:?usage: run_cycle.sh a|b}
[[ $CYCLE == a || $CYCLE == b ]] || { echo "cycle must be a or b"; exit 2; }
readonly PROJECT=${PROJECT:-rbbench-489bc61cc7de}
read -r -a SSH_OPTS <<<"${SSH_OPTS:--o BatchMode=yes -o ControlMaster=auto -o ControlPath=c-%h -o ControlPersist=900}"

# Expanded on the remote hosts.
readonly R='$HOME/rb-exec'
readonly CHECKOUT='$HOME/rb-exec/role-reversal/checkout'
readonly C="$R/role-reversal/run/$CYCLE"
# Kept on separate lines: joined with && it would be backgrounded together with
# a following nohup command and hold the SSH session open until that finished.
readonly PY="cd $CHECKOUT || exit 1
export PATH=\$HOME/.local/bin:\$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$CHECKOUT
"
readonly CODE="$CHECKOUT/diagnostics/role_reversal"
readonly COMPOSE="cd $R/deployment-20261216 && docker compose -p $PROJECT --env-file .env -f compose.json -f ../resource-plan-20261216/resource.override.yml"

sut() { ssh "${SSH_OPTS[@]}" "$SUT_SSH" "$@"; }
gen() { ssh "${SSH_OPTS[@]}" "$GEN_SSH" "$@"; }
die() { echo "STOP: $*"; exit 1; }
hex32() { python3 -c 'import secrets; print(secrets.token_hex(16))'; }
# Copy a remote file between the hosts without keeping it on this machine.
sut_to_gen() { sut "cat $1" </dev/null | gen "umask 077; set -C; cat > $2 && test -s $2"; }
gen_to_sut() { gen "cat $1" </dev/null | sut "umask 077; set -C; cat > $2 && test -s $2"; }

W=$(hex32); T=$(hex32); NONCE=$(hex32)
VUS=10; [[ $CYCLE == b ]] && VUS=100
echo "cycle $CYCLE warmup=$W trial=$T nonce=$NONCE"

sut "umask 077; mkdir -p $R/role-reversal/run && mkdir $C $C/warmup $C/trial" </dev/null || die "cycle $CYCLE already ran"
gen "umask 077; mkdir -p $R/role-reversal/run && mkdir $C $C/warmup $C/trial" </dev/null || die "cycle $CYCLE already ran"

echo "1. pre scan                          $(date -u +%T)"
sut "$PY cd $C && python3 $CODE/fixture_scan.py pre --checkout $CHECKOUT --dataset \$HOME/rb-data/medium --admin-env $R/admin.env --users $R/seed-out/users.local.json --api-host $SUT_IP --project $PROJECT --trial-id $W --trial-id $T --out-dir ." </dev/null || die "pre scan failed"
for id in $W $T; do sut_to_gen "$C/pre-$id.json" "$C/pre-$id.json" || die "pre scan copy"; done
sut "$PY python3 $CODE/mint_user_token.py --checkout $CHECKOUT --users $R/seed-out/users.local.json --api-host $SUT_IP" </dev/null |
  gen "umask 077; set -C; cat > $C/user.token && test -s $C/user.token" || die "ordinary-user token"

echo "2. remove containers, keep volumes   $(date -u +%T)"
sut "$COMPOSE down 2>&1 | tail -1; test \$(docker ps -aq | wc -l) -eq 0" </dev/null || die "containers remain on the SUT"
gen "test \$(docker ps -aq | wc -l) -eq 0" </dev/null || die "containers on the Generator; the original deployment must be down"
sleep 20

echo "3. fresh host receipts               $(date -u +%T)"
sut "$PY python3 host_admission.py capture --role sut --nonce $NONCE --data-dir $R --out $C/fresh-sut.json --confirm-disposable >/dev/null" </dev/null &
gen "$PY python3 host_admission.py capture --role generator --nonce $NONCE --data-dir $R --out $C/fresh-generator.json --confirm-disposable >/dev/null" </dev/null &
wait
sut_to_gen "$C/fresh-sut.json" "$C/fresh-sut.json" || die "SUT receipt copy"
gen_to_sut "$C/fresh-generator.json" "$C/fresh-generator.json" || die "Generator receipt copy"
# The official pair is expected to refuse this SUT. Record its answer unchanged.
gen "$PY python3 host_admission.py pair --sut $C/fresh-sut.json --generator $C/fresh-generator.json --out $C/official-pair.json > $C/official-pair.txt 2>&1; echo exit=\$? >> $C/official-pair.txt; cat $C/official-pair.txt | tail -2" </dev/null

echo "4. start the deployment              $(date -u +%T)"
sut "$COMPOSE up -d --no-build --pull never 2>&1 | tail -1
for i in \$(seq 1 60); do [ \"\$(curl -s -o /dev/null -w '%{http_code}' -m 2 http://$SUT_IP:18090/api/health)\" = 200 ] && break; sleep 2; done
curl -sf -o /dev/null -m 2 http://$SUT_IP:18090/api/health" </dev/null || die "not healthy"
listeners=$(sut "ss -Hltn | awk '{print \$4}' | grep -E ':(18090|5432)\$' | tr '\n' ' '" </dev/null)
[[ $listeners == "$SUT_IP:18090 " ]] || die "unexpected listeners on the SUT: $listeners"
curl -s -o /dev/null -m 5 "http://$SUT_PUBLIC_IP:18090/api/health" && die "API reachable on the public address from outside"
gen "curl -s -o /dev/null -m 5 http://$SUT_PUBLIC_IP:18090/api/health" </dev/null && die "API reachable on the public address from the Generator"
gen "! ss -Hltn | awk '{print \$4}' | grep -qE ':18090\$'" </dev/null || die "the Generator still serves the benchmark API"
for host in sut gen; do
  found=$($host "pgrep -a -x 'opencode|opencode-pty|k6|ping'; pgrep -af 'docker stats|sample_host|network_counters' | grep -v pgrep; true" </dev/null) || die "cannot inspect $host"
  [[ -z $found ]] || die "unrelated or leftover process on $host: $found"
done

clocks=$(for host in sut gen; do
  $host "chronyc tracking | awk -F': *' '/System time/{split(\$2,a,\" \");o=a[1]} /Root delay/{split(\$2,a,\" \");d=a[1]} /Root dispersion/{split(\$2,a,\" \");p=a[1]} END{printf \"%.3f\n\",(o+p+d/2)*1000}'" </dev/null
done)
python3 -c "import sys; v=[float(x) for x in sys.argv[1].split()]; print('   clock bounds ms', v); sys.exit(0 if len(v)==2 and sum(v)<=20 else 1)" "$clocks" || die "clock bound above the declared 20 ms"
sleep 15

run_one() { # purpose trial_id preallocated_vus
  local purpose=$1 id=$2 vus=$3 ready
  local D="$C/$purpose"
  echo "   $purpose: SUT capture               $(date -u +%T)"
  ready=$(sut "bash -s" <<REMOTE
$PY
nohup sh -c "python3 $CODE/reversal_capture.py --platform ruxbase --project $PROJECT --original $R/original.json --effective $R/effective.json --local $SUT_IP --peer $GEN_IP --api-port 18090 --sut $C/fresh-sut.json --generator $C/fresh-generator.json --target-receipt $R/trial-inputs/link-sut.json --probe-receipt $R/trial-inputs/link-generator.json --historical-sut $R/trial-inputs/hist-sut.json --historical-generator $R/trial-inputs/hist-generator.json --trial-id $id --before-out $D/before-observation.json --out $D/sut-capture.json --confirm-disposable --confirm-role-reversal --confirm-exclusive-workload --confirm-trusted-private-network; echo \\\$? > $D/capture.exit" > $D/capture.log 2>&1 < /dev/null &
for i in \$(seq 1 100); do
  grep -q "SUT sampler ready" $D/capture.log 2>/dev/null && { echo READY; exit; }
  [ -f $D/capture.exit ] && { echo EXITED_EARLY; cat $D/capture.log; exit; }
  sleep 0.3
done
echo NOT_READY_IN_30S
REMOTE
)
  [[ $ready == READY ]] || die "$purpose capture: $ready (no workload started)"

  echo "   $purpose: counters and samplers      $(date -u +%T)"
  sut "$PY nohup sh -c \"python3 network_counters.py --trial-id $id --host sut --interface eth1 --private-ip $SUT_IP --peer $GEN_IP --clock-offset-ms 0 --seconds 70 --out $D/net-sut.jsonl; echo \\\$? > $D/net.exit\" > $D/net.log 2>&1 < /dev/null &
nohup sh -c \"python3 $CODE/sample_host.py --out $D/sample-sut.jsonl --seconds 40 --cgroup /sys/fs/cgroup/rbbenchbudget.slice --pg-container $PROJECT-postgres-1; echo \\\$? > $D/sample.exit\" > $D/sample.log 2>&1 < /dev/null &" </dev/null
  gen "$PY nohup sh -c \"python3 network_counters.py --trial-id $id --host generator --interface eth1 --private-ip $GEN_IP --peer $SUT_IP --clock-offset-ms 0 --seconds 70 --out $D/net-generator.jsonl; echo \\\$? > $D/net.exit\" > $D/net.log 2>&1 < /dev/null &
nohup sh -c \"python3 $CODE/sample_host.py --out $D/sample-generator.jsonl --seconds 40 --process k6; echo \\\$? > $D/sample.exit\" > $D/sample.log 2>&1 < /dev/null &
nohup sh -c \"ping -D -n -i 0.2 -w 40 $SUT_IP > $D/ping.txt; echo \\\$? > $D/ping.exit\" > /dev/null 2>&1 < /dev/null &" </dev/null

  sut_to_gen "$D/before-observation.json" "$D/before-observation.json" || die "$purpose before observation not delivered (no workload started)"

  echo "   $purpose: workload ($vus VUs)         $(date -u +%T)"
  gen "bash -s" <<REMOTE
$PY
BENCH_USER_TOKEN="\$(cat $C/user.token)" python3 $CODE/reversal_trial.py run --platform ruxbase --mode read --rate 100 --cycle $CYCLE --purpose $purpose --local $GEN_IP --peer $SUT_IP --port 18090 --sut $C/fresh-sut.json --generator $C/fresh-generator.json --target-receipt $R/trial-inputs/link-sut.json --probe-receipt $R/trial-inputs/link-generator.json --historical-sut $R/trial-inputs/hist-sut.json --historical-generator $R/trial-inputs/hist-generator.json --dataset \$HOME/rb-data/medium --envelope $R/role-reversal/envelope.json --resource-before $D/before-observation.json --fixture-verification-pre $C/pre-$id.json --trial-id $id --ledger $R/role-reversal/ledger --clock-offset-ms 0 --clock-uncertainty-ms 20 --out $D/run --confirm-disposable --confirm-role-reversal --confirm-exclusive-workload --confirm-trusted-private-network --confirm-clock-bound > $D/run.stdout 2> $D/run.stderr
echo "      run exit=\$?"; cat $D/run.stdout
REMOTE
  for host in sut gen; do
    $host "for i in \$(seq 1 120); do [ -f $D/net.exit ] && [ -f $D/sample.exit ] && { [ ! -f $D/capture.log ] || [ -f $D/capture.exit ]; } && { [ ! -f $D/ping.txt ] || [ -f $D/ping.exit ]; } && break; sleep 1; done
echo \"      \$(hostname -s): capture=\$(cat $D/capture.exit 2>/dev/null || echo -) net=\$(cat $D/net.exit) sample=\$(cat $D/sample.exit) ping=\$(cat $D/ping.exit 2>/dev/null || echo -)\"" </dev/null
  done
  # A performance failure (drops, slow responses) is a result. Anything that
  # leaves the run unproven or returns invalid responses stops the experiment.
  gen "python3 - $D/run" <<'PYTHON' || die "$purpose failed a correctness or evidence gate"
import json, pathlib, sys
folder = pathlib.Path(sys.argv[1])
trial = json.loads((folder / "workload" / "receipt.json").read_text())["trials"][0]
counts = trial.get("counts", {})
print("     ", trial["status"], "counts", counts, "latency", trial.get("latency_ms"))
ok = trial["status"] in ("DIAGNOSTIC_PASS", "FAIL") and trial.get("private_route_rechecked") is True
sys.exit(0 if ok and counts.get("invalid") == 0 else 1)
PYTHON
}

run_one warmup "$W" 10
run_one trial "$T" "$VUS"
gen "rm -f $C/user.token" </dev/null

echo "5. post scan, server logs, analysis  $(date -u +%T)"
sut "$PY cd $C && python3 $CODE/fixture_scan.py post --checkout $CHECKOUT --dataset \$HOME/rb-data/medium --admin-env $R/admin.env --api-host $SUT_IP --project $PROJECT --trial-id $W --trial-id $T --pre-receipt pre-$T.json --out-dir ." </dev/null || die "post scan"
for id in $W $T; do sut_to_gen "$C/post-$id.json" "$C/post-$id.json" || die "post scan copy"; done
status=0
for spec in "warmup $W" "trial $T"; do
  read -r purpose id <<<"$spec"
  D="$C/$purpose"
  start=$(gen "python3 -c \"import json,sys; print(json.load(open(sys.argv[1]))['scenario_start_ms'])\" $D/run/workload/trial-1.json" </dev/null)
  window=$(python3 -c "import sys,time; s=int(sys.argv[1]); f=lambda ms: time.strftime('%Y-%m-%d %H:%M:%S.000Z', time.gmtime(ms//1000)); print(f(s-2000)+'|'+f(s+20000))" "$start") || die "no measurement window"
  sut "$PY python3 $CODE/server_log.py --checkout $CHECKOUT --admin-env $R/admin.env --api-host $SUT_IP --since '${window%|*}' --until '${window#*|}' --out $D/server.jsonl" </dev/null || die "server log"
  for f in sut-capture.json net-sut.jsonl sample-sut.jsonl sample-sut.jsonl.pg server.jsonl capture.log; do
    sut_to_gen "$D/$f" "$D/$f" || die "copy $f"
  done
  gen "$PY cd $D && umask 077 && set -C && cat net-generator.jsonl net-sut.jsonl > network.jsonl && python3 $CODE/analyze.py --run-dir run --server-log server.jsonl --ping ping.txt > analysis.json && python3 $CODE/reversal_trial.py reconcile --trial-dir run --resource-capture sut-capture.json --fixture-verification-post $C/post-$id.json --network-observation network.jsonl --out reconciled.json" </dev/null
  rc=$?
  echo "      $purpose reconcile exit=$rc"
  ((rc == 0)) || status=1
done
((status == 0)) || die "post-run evidence did not reconcile"
echo "cycle $CYCLE done                        $(date -u +%T)"
