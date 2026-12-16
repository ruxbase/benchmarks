#!/usr/bin/env bash
# One role-reversal diagnostic cycle, run from the operator's machine:
# pre scan, clean restart, fresh admission, warm-up, trial, post scan, evidence.
#
#   SUT_SSH=.. GEN_SSH=.. SUT_IP=.. GEN_IP=.. SUT_PUBLIC_IP=.. AUTHORIZED_COMMIT=.. run_cycle.sh a|b
#
# Each cycle runs once. Fail closed: a run is followed by another only after
# reversal_gate.py has passed it, and cycle b starts only after cycle a has been
# recorded complete. Any stop is recorded in the ledger and ends the campaign.
# After a stop no further load is sent; the fixture scan and server logs of what
# did run are still collected.
set -uo pipefail

: "${SUT_SSH:?}" "${GEN_SSH:?}" "${SUT_IP:?}" "${GEN_IP:?}" "${SUT_PUBLIC_IP:?}" "${AUTHORIZED_COMMIT:?}"
# The reviewed revision both hosts must run; the campaign is bound to it.
[[ $AUTHORIZED_COMMIT =~ ^[a-f0-9]{40}$ ]] || { echo "AUTHORIZED_COMMIT must be a full commit id"; exit 2; }
readonly CYCLE=${1:?usage: run_cycle.sh a|b}
[[ $CYCLE == a || $CYCLE == b ]] || { echo "cycle must be a or b"; exit 2; }
readonly PROJECT=${PROJECT:-rbbench-489bc61cc7de}
# The images verified during migration.
readonly APP_IMAGE=sha256:ad3fe46976bb1b843bd435688a402fc416ffd03c3610e9b7f76160805c6cf108
readonly PG_IMAGE=sha256:ab49524d18df7200b74ac9a475e1db6297fc1eb57da4c214c63d10ecc4b754fa
read -r -a SSH_OPTS <<<"${SSH_OPTS:--o BatchMode=yes -o ControlMaster=auto -o ControlPath=c-%h -o ControlPersist=900}"

# Expanded on the remote hosts.
readonly R='$HOME/rb-exec'
readonly CHECKOUT='$HOME/rb-exec/role-reversal/checkout'
# The first campaign (role-reversal/ledger) stopped before any load and stays as it is.
readonly CAMPAIGN=campaign-2
readonly CAMPAIGN_DIR="$R/role-reversal/campaigns/$CAMPAIGN"
readonly C="$CAMPAIGN_DIR/run/$CYCLE"
# Kept on separate lines: joined with && it would be backgrounded together with
# a following nohup command and hold the SSH session open until that finished.
readonly PY="cd $CHECKOUT || exit 1
export PATH=\$HOME/.local/bin:\$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=$CHECKOUT
"
readonly CODE="$CHECKOUT/diagnostics/role_reversal"
readonly GATE="python3 $CODE/reversal_gate.py"
readonly L="$CAMPAIGN_DIR/ledger"
# Arguments both host-identity checks share.
readonly HIST="--historical-sut $R/trial-inputs/hist-sut.json --historical-generator $R/trial-inputs/hist-generator.json"
readonly COMPOSE="cd $R/deployment-20261216 && docker compose -p $PROJECT --env-file .env -f compose.json -f ../resource-plan-20261216/resource.override.yml"

sut() { ssh "${SSH_OPTS[@]}" "$SUT_SSH" "$@"; }
gen() { ssh "${SSH_OPTS[@]}" "$GEN_SSH" "$@"; }
FAILURE=""; STARTED=0; COMPLETE=0; RAN=""
# Every stop and passed check is also kept on the Generator.
record() {
  ((STARTED)) || return 0
  echo "$(date -u +%FT%TZ) $*" | gen "umask 077; cat >> $C/gates.log" || echo "WARNING: not recorded: $*"
}
fail() { FAILURE=${FAILURE:-$*}; echo "STOP: $*"; record "STOP: $*"; }
die() { fail "$@"; exit 1; }
hex32() { python3 -c 'import secrets; print(secrets.token_hex(16))'; }
# Copy a remote file between the hosts without keeping it on this machine.
sut_to_gen() { sut "cat $1" </dev/null | gen "umask 077; set -C; cat > $2 && test -s $2"; }
gen_to_sut() { gen "cat $1" </dev/null | sut "umask 077; set -C; cat > $2 && test -s $2"; }

on_exit() {
  ((STARTED)) || return 0
  gen "rm -f $C/user.token" </dev/null || echo "WARNING: the user token may remain on the Generator"
  ((COMPLETE)) && return 0
  gen "$PY $GATE stop --ledger $L --reason $(printf '%q' "cycle $CYCLE: ${FAILURE:-interrupted}") --log $C/gates.log" </dev/null ||
    echo "WARNING: stop not recorded; cycle b still requires a completed cycle a"
}
trap on_exit EXIT
# ssh catches an interrupt or quit and exits 255, so without this bash would carry on.
trap 'fail "interrupted by operator"; exit 130' INT QUIT TERM HUP

# Containment, exclusivity and identity, proven again before every run.
check_hosts() { # label
  local listeners serving public code found images host
  listeners=$(sut "ss -Hltn | awk '{print \$4}' | grep -E ':(18090|5432)\$' | tr '\n' ' '" </dev/null)
  [[ $listeners == "$SUT_IP:18090 " ]] || { fail "unexpected listeners on the SUT: $listeners"; return 1; }
  serving=$(gen "ss -Hltn" </dev/null) || { fail "cannot list listeners on the Generator"; return 1; }
  grep -qE ':18090([^0-9]|$)' <<<"$serving" && { fail "the Generator still serves the benchmark API"; return 1; }
  # The address must be the SUT's own, and both probes must be unable to connect
  # (curl 7 refused, 28 timed out). Any other result proves nothing.
  public=$(sut "ip -4 -o addr show" </dev/null) || { fail "cannot read the SUT addresses"; return 1; }
  grep -qF " $SUT_PUBLIC_IP/" <<<"$public" || { fail "SUT_PUBLIC_IP is not an address of the SUT"; return 1; }
  curl --noproxy '*' -s -o /dev/null -m 5 "http://$SUT_PUBLIC_IP:18090/api/health"; code=$?
  [[ $code == 7 || $code == 28 ]] || { fail "public access from outside not refused (curl $code)"; return 1; }
  code=$(gen "curl --noproxy '*' -s -o /dev/null -m 5 http://$SUT_PUBLIC_IP:18090/api/health; echo \$?" </dev/null)
  [[ $code == 7 || $code == 28 ]] || { fail "public access from the Generator not refused (curl $code)"; return 1; }
  for host in sut gen; do
    found=$($host "pgrep -a -x 'k6|ping'; x=\$?; pgrep -af '[o]pencode|[d]ocker (stats|events)|[s]ample_host|[n]etwork_counters'; y=\$?; [ \$x -le 1 ] && [ \$y -le 1 ] && echo checked" </dev/null)
    [[ $found == checked ]] || { fail "unrelated or leftover process on $host: $found"; return 1; }
  done
  images=$(sut "docker inspect --format '{{.Image}}' $PROJECT-app-1 $PROJECT-postgres-1" </dev/null | tr '\n' ' ')
  [[ $images == "$APP_IMAGE $PG_IMAGE " ]] || { fail "running images differ from the verified ones"; return 1; }
  record "$1: containment, exclusivity and image checks passed"
}

check_clocks() { # label
  local label=$1 host
  for host in sut gen; do
    $host "chronyc -c tracking 2>&1; echo exit=\$?" </dev/null |
      gen "umask 077; set -C; cat > $C/clock-$label-$host.txt" || { fail "clock evidence not stored ($label)"; return 1; }
  done
  gen "$PY $GATE clock --sut $C/clock-$label-sut.txt --generator $C/clock-$label-gen.txt --log $C/gates.log" </dev/null ||
    { fail "clock check failed ($label)"; return 1; }
}

# SUT capture, samplers, interface counters and ping. No load is sent here.
start_observers() { # purpose trial_id
  local purpose=$1 id=$2 ready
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
  [[ $ready == READY ]] || { fail "$purpose capture: $ready (no workload started)"; return 1; }

  echo "   $purpose: counters and samplers      $(date -u +%T)"
  sut "$PY nohup sh -c \"python3 network_counters.py --trial-id $id --host sut --interface eth1 --private-ip $SUT_IP --peer $GEN_IP --clock-offset-ms 0 --seconds 70 --out $D/net-sut.jsonl; echo \\\$? > $D/net.exit\" > $D/net.log 2>&1 < /dev/null &
nohup sh -c \"python3 $CODE/sample_host.py --out $D/sample-sut.jsonl --seconds 40 --cgroup /sys/fs/cgroup/rbbenchbudget.slice --pg-container $PROJECT-postgres-1; echo \\\$? > $D/sample.exit\" > $D/sample.log 2>&1 < /dev/null &" </dev/null || { fail "$purpose SUT observers not started (no workload started)"; return 1; }
  gen "$PY nohup sh -c \"python3 network_counters.py --trial-id $id --host generator --interface eth1 --private-ip $GEN_IP --peer $SUT_IP --clock-offset-ms 0 --seconds 70 --out $D/net-generator.jsonl; echo \\\$? > $D/net.exit\" > $D/net.log 2>&1 < /dev/null &
nohup sh -c \"python3 $CODE/sample_host.py --out $D/sample-generator.jsonl --seconds 40 --process k6; echo \\\$? > $D/sample.exit\" > $D/sample.log 2>&1 < /dev/null &
nohup sh -c \"ping -D -n -i 0.2 -w 40 $SUT_IP > $D/ping.txt; echo \\\$? > $D/ping.exit\" > /dev/null 2>&1 < /dev/null &" </dev/null || { fail "$purpose Generator observers not started (no workload started)"; return 1; }

  sut_to_gen "$D/before-observation.json" "$D/before-observation.json" ||
    { fail "$purpose before observation not delivered (no workload started)"; return 1; }
}

# The only place load is sent. Its outcome is judged from the evidence it leaves.
send_workload() { # purpose trial_id preallocated_vus
  local purpose=$1 id=$2 vus=$3
  local D="$C/$purpose"
  RAN="$RAN $purpose:$id:$(date +%s)"
  echo "   $purpose: workload ($vus VUs)         $(date -u +%T)"
  gen "bash -s" <<REMOTE
$PY
BENCH_USER_TOKEN="\$(cat $C/user.token)" python3 $CODE/reversal_trial.py run --platform ruxbase --mode read --rate 100 --cycle $CYCLE --purpose $purpose --local $GEN_IP --peer $SUT_IP --port 18090 --sut $C/fresh-sut.json --generator $C/fresh-generator.json --target-receipt $R/trial-inputs/link-sut.json --probe-receipt $R/trial-inputs/link-generator.json --historical-sut $R/trial-inputs/hist-sut.json --historical-generator $R/trial-inputs/hist-generator.json --dataset \$HOME/rb-data/medium --envelope $R/role-reversal/envelope.json --resource-before $D/before-observation.json --fixture-verification-pre $C/pre-$id.json --trial-id $id --ledger $L --clock-offset-ms 0 --clock-uncertainty-ms 20 --out $D/run --confirm-disposable --confirm-role-reversal --confirm-exclusive-workload --confirm-trusted-private-network --confirm-clock-bound > $D/run.stdout 2> $D/run.stderr
echo "      run exit=\$?"; cat $D/run.stdout
REMOTE
}

await() { # host dir files...
  local host=$1 dir=$2
  shift 2
  $host "for i in \$(seq 1 120); do all=1; for f in $*; do [ -f $dir/\$f ] || all=0; done; [ \$all = 1 ] && break; sleep 1; done
for f in $*; do echo \"      \$(hostname -s) \$f=\$(cat $dir/\$f 2>/dev/null || echo missing)\"; done" </dev/null
}

# Wait for every observer, then bring the SUT's files to the Generator. Nothing
# is judged here: the gate reports whatever is absent.
collect() { # purpose
  local D="$C/$1" name missing=""
  await sut "$D" capture.exit net.exit sample.exit
  await gen "$D" net.exit sample.exit ping.exit
  for name in capture.log capture.exit sut-capture.json net-sut.jsonl sample-sut.jsonl sample-sut.jsonl.pg; do
    sut_to_gen "$D/$name" "$D/$name" || missing="$missing $name"
  done
  for name in net sample; do
    sut_to_gen "$D/$name.exit" "$D/sut-$name.exit" || missing="$missing $name.exit"
  done
  [[ -z $missing ]] || { fail "$1 evidence did not arrive from the SUT:$missing"; return 1; }
}

run_one() { # purpose trial_id preallocated_vus
  local purpose=$1 id=$2 vus=$3
  local D="$C/$purpose"
  [[ -z $FAILURE ]] || { echo "   $purpose: not run after a stop"; return 1; }
  check_hosts "$purpose" || return 1
  check_clocks "$purpose-before" || return 1
  start_observers "$purpose" "$id" || return 1
  send_workload "$purpose" "$id" "$vus"
  collect "$purpose" || return 1
  check_clocks "$purpose-after" || return 1
  # A performance failure (drops, slow responses) is a result. Anything that
  # leaves the run unproven or returns invalid responses stops the experiment.
  gen "$PY $GATE run --run-dir $D --ledger $L --cycle $CYCLE --purpose $purpose --log $C/gates.log" </dev/null ||
    { fail "$purpose did not pass its evidence gate"; return 1; }
}

post_scan() {
  local id
  sut "$PY cd $C && python3 $CODE/fixture_scan.py post --checkout $CHECKOUT --dataset \$HOME/rb-data/medium --admin-env $R/admin.env --api-host $SUT_IP --project $PROJECT --trial-id $W --trial-id $T --pre-receipt pre-$T.json --out-dir ." </dev/null ||
    { fail "post scan"; return 1; }
  for id in $W $T; do
    sut_to_gen "$C/post-$id.json" "$C/post-$id.json" || { fail "post scan copy"; return 1; }
  done
}

post_run() { # purpose trial_id sent_epoch_seconds
  local purpose=$1 id=$2 sent=$3 start window before=2000 after=20000
  local D="$C/$purpose"
  start=$(gen "python3 -c \"import json,sys; print(json.load(open(sys.argv[1]))['scenario_start_ms'])\" $D/run/workload/trial-1.json" </dev/null)
  if ! [[ $start =~ ^[0-9]+$ ]]; then
    # No summary, yet load was sent: keep the logs over a wide window anyway.
    fail "$purpose wrote no measurement window"
    start=$((sent * 1000)); before=30000; after=180000
  fi
  window=$(python3 -c "import sys,time; s,b,a=map(int,sys.argv[1:]); f=lambda ms: time.strftime('%Y-%m-%d %H:%M:%S.000Z', time.gmtime(ms//1000)); print(f(s-b)+'|'+f(s+a))" "$start" "$before" "$after") ||
    { fail "$purpose has no log window"; return 1; }
  sut "$PY python3 $CODE/server_log.py --checkout $CHECKOUT --admin-env $R/admin.env --api-host $SUT_IP --since '${window%|*}' --until '${window#*|}' --out $D/server.jsonl" </dev/null ||
    { fail "$purpose server log"; return 1; }
  sut_to_gen "$D/server.jsonl" "$D/server.jsonl" || { fail "$purpose server log copy"; return 1; }
  gen "$PY cd $D && umask 077 && set -C && { [ -f network.jsonl ] || cat net-generator.jsonl net-sut.jsonl > network.jsonl; } && python3 $CODE/analyze.py --run-dir run --server-log server.jsonl --ping ping.txt > analysis.json && python3 $CODE/reversal_trial.py reconcile --trial-dir run --resource-capture sut-capture.json --fixture-verification-post $C/post-$id.json --network-observation network.jsonl --out reconciled.json" </dev/null || { fail "$purpose evidence did not reconcile"; return 1; }
  echo "      $purpose evidence reconciled"
}

W=$(hex32); T=$(hex32); NONCE=$(hex32)
VUS=10; [[ $CYCLE == b ]] && VUS=100
echo "cycle $CYCLE warmup=$W trial=$T nonce=$NONCE"

# Refused before anything changes: a stopped campaign, or b without a complete a.
echo "campaign $CAMPAIGN, authorized commit $AUTHORIZED_COMMIT"
gen "$PY $GATE start --ledger $L --cycle $CYCLE --commit $AUTHORIZED_COMMIT" </dev/null ||
  die "the campaign does not admit cycle $CYCLE"
sut "umask 077; mkdir -p $CAMPAIGN_DIR/run && mkdir $C $C/warmup $C/trial" </dev/null || die "cycle $CYCLE already ran"
gen "umask 077; mkdir -p $CAMPAIGN_DIR/run && mkdir $C $C/warmup $C/trial" </dev/null || die "cycle $CYCLE already ran"
STARTED=1

echo "1. pre scan                          $(date -u +%T)"
sut "$PY cd $C && python3 $CODE/fixture_scan.py pre --checkout $CHECKOUT --dataset \$HOME/rb-data/medium --admin-env $R/admin.env --users $R/seed-out/users.local.json --api-host $SUT_IP --project $PROJECT --trial-id $W --trial-id $T --out-dir ." </dev/null || die "pre scan failed"
for id in $W $T; do sut_to_gen "$C/pre-$id.json" "$C/pre-$id.json" || die "pre scan copy"; done
sut "$PY python3 $CODE/mint_user_token.py --checkout $CHECKOUT --users $R/seed-out/users.local.json --api-host $SUT_IP" </dev/null |
  gen "umask 077; set -C; cat > $C/user.token && test -s $C/user.token" || die "ordinary-user token"

echo "2. remove containers, keep volumes   $(date -u +%T)"
sut "$COMPOSE down 2>&1 | tail -1; left=\$(docker ps -aq) && [ -z \"\$left\" ]" </dev/null || die "containers remain on the SUT"
gen "left=\$(docker ps -aq) && [ -z \"\$left\" ]" </dev/null || die "containers on the Generator; the original deployment must be down"
sleep 20

echo "3. fresh host receipts               $(date -u +%T)"
sut "$PY python3 host_admission.py capture --role sut --nonce $NONCE --data-dir $R --out $C/fresh-sut.json --confirm-disposable >/dev/null" </dev/null &
sut_receipt=$!
gen "$PY python3 host_admission.py capture --role generator --nonce $NONCE --data-dir $R --out $C/fresh-generator.json --confirm-disposable >/dev/null" </dev/null &
generator_receipt=$!
wait "$sut_receipt"; sut_exit=$?
wait "$generator_receipt"; generator_exit=$?
echo "      capture exits: SUT $sut_exit, Generator $generator_exit"
record "host capture exits: SUT $sut_exit, Generator $generator_exit"
# The official capture refuses this SUT (exit 2). Any other answer, a transport
# failure included, stops here; the gates below then require the receipts to say why.
[[ $sut_exit == 2 ]] || die "SUT host capture exit $sut_exit, expected the official refusal (2)"
[[ $generator_exit == 0 ]] || die "Generator host capture exit $generator_exit, expected 0"
sut_to_gen "$C/fresh-sut.json" "$C/fresh-sut.json" || die "SUT receipt copy"
gen_to_sut "$C/fresh-generator.json" "$C/fresh-generator.json" || die "Generator receipt copy"
gen "$PY $GATE receipts --sut $C/fresh-sut.json --generator $C/fresh-generator.json --sut-exit $sut_exit --generator-exit $generator_exit --nonce $NONCE --commit $AUTHORIZED_COMMIT --log $C/gates.log" </dev/null ||
  die "host receipts not admitted"
sut "$PY $GATE host --role sut --receipt $C/fresh-sut.json $HIST --log $C/gates.log" </dev/null ||
  die "SUT identity does not match its receipt"
gen "$PY $GATE host --role generator --receipt $C/fresh-generator.json $HIST --log $C/gates.log" </dev/null ||
  die "Generator identity does not match its receipt"
# The official pair is expected to refuse this SUT. Record its answer unchanged.
gen "$PY python3 host_admission.py pair --sut $C/fresh-sut.json --generator $C/fresh-generator.json --out $C/official-pair.json > $C/official-pair.txt 2>&1; echo exit=\$? >> $C/official-pair.txt; cat $C/official-pair.txt | tail -2" </dev/null

echo "4. start the deployment              $(date -u +%T)"
sut "$COMPOSE up -d --no-build --pull never 2>&1 | tail -1
for i in \$(seq 1 60); do [ \"\$(curl -s -o /dev/null -w '%{http_code}' -m 2 http://$SUT_IP:18090/api/health)\" = 200 ] && break; sleep 2; done
curl -sf -o /dev/null -m 2 http://$SUT_IP:18090/api/health" </dev/null || die "not healthy"
sleep 15

run_one warmup "$W" 10
run_one trial "$T" "$VUS"
gen "rm -f $C/user.token" </dev/null

# After any load, stop or not: the fixture is rechecked and the server log kept.
if [[ -n $RAN ]]; then
  echo "5. post scan, server logs, analysis  $(date -u +%T)"
  post_scan
  for spec in $RAN; do
    IFS=: read -r purpose id sent <<<"$spec"
    post_run "$purpose" "$id" "$sent"
  done
fi
[[ -z $FAILURE ]] || exit 1
gen "$PY $GATE cycle --run-root $C --ledger $L --cycle $CYCLE --log $C/gates.log" </dev/null ||
  die "cycle $CYCLE could not be recorded complete"
COMPLETE=1
echo "cycle $CYCLE done                        $(date -u +%T)"
