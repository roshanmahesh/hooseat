#!/usr/bin/env bash
# End-to-end load test against the local docker compose stack.
# Usage: loadtests/run.sh [users] [spawn_rate] [duration] [ws_clients]
set -euo pipefail
cd "$(dirname "$0")/.."

USERS=${1:-2500}
SPAWN_RATE=${2:-250}
DURATION=${3:-3m}
WS_CLIENTS=${4:-60}
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.loadtest.yml"

echo "==> starting stack (4 API workers)"
$COMPOSE up -d --build postgres redis api
until curl -fsS localhost:8000/health >/dev/null 2>&1; do sleep 1; done

echo "==> seeding load-test data"
$COMPOSE exec -T api python loadtests/setup_data.py --users "$USERS" --seats 50
rm -f loadtests/results/*

# Duration in seconds for the WebSocket listeners: the Locust run plus margin.
secs=$(python3 -c "import re,sys; d='$DURATION'; n=int(re.match(r'\d+',d).group()); print(n*{'s':1,'m':60,'h':3600}[d[-1]] if d[-1] in 'smh' else n)")
echo "==> starting $WS_CLIENTS WebSocket listeners for $((secs + 30))s"
$COMPOSE exec -T api python loadtests/ws_listeners.py --clients "$WS_CLIENTS" --duration $((secs + 30)) \
  > loadtests/results/ws.log 2>&1 &
WS_PID=$!
sleep 5

echo "==> running locust: $USERS users, spawn rate $SPAWN_RATE/s, $DURATION"
# 4 load-generator processes: a single Locust process tops out at one core
# (~1,000 req/s here) and would measure its own queueing, not the API.
$COMPOSE run --rm -e HOOSEAT_PROCESSES=4 locust -f locustfile.py --headless --processes 4 \
  -u "$USERS" -r "$SPAWN_RATE" -t "$DURATION" --host http://api:8000 \
  --csv results/locust --html results/locust.html --only-summary || true

python3 - <<'PY'
import collections, glob, json
total = collections.Counter()
for path in glob.glob("loadtests/results/outcomes-*.json"):
    total.update(json.load(open(path)))
json.dump(dict(sorted(total.items())), open("loadtests/results/outcomes.json", "w"), indent=2)
print("outcomes:", json.dumps(dict(sorted(total.items()))))
PY

echo "==> waiting for WebSocket listeners"
wait $WS_PID || true
cat loadtests/results/ws.json

echo "==> integrity checks"
$COMPOSE exec -T postgres psql -U hooseat -d hooseat < loadtests/verify.sql | tee loadtests/results/verify.txt
