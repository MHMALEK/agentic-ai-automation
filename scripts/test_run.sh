#!/usr/bin/env bash
# scripts/test_run.sh — Fire a test run against the local stack
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
TICKET_KEY="${1:-}"

if [ -z "$TICKET_KEY" ]; then
  echo "Usage: ./scripts/test_run.sh ENG-123"
  exit 1
fi

echo "🎯  Submitting ticket: $TICKET_KEY"
echo ""

# Submit run
RESPONSE=$(curl -s -X POST "$BASE_URL/runs" \
  -H "Content-Type: application/json" \
  -d "{\"ticket_key\": \"$TICKET_KEY\"}")

echo "Response: $RESPONSE"
RUN_ID=$(echo "$RESPONSE" | python3 -c "import sys,json; print(json.load(sys.stdin)['run_id'])" 2>/dev/null || echo "")

if [ -z "$RUN_ID" ]; then
  echo "❌  Failed to parse run_id from response"
  exit 1
fi

echo ""
echo "✅  Run created: $RUN_ID"
echo ""
echo "📊  Polling status (Ctrl+C to stop)..."
echo ""

# Poll until terminal state
while true; do
  STATUS_RESP=$(curl -s "$BASE_URL/runs/$RUN_ID")
  STATUS=$(echo "$STATUS_RESP" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['status'])" 2>/dev/null || echo "unknown")
  MR_URL=$(echo "$STATUS_RESP" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('mr_url') or '')" 2>/dev/null || echo "")
  COST=$(echo "$STATUS_RESP" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('run_cost_usd') or 0)" 2>/dev/null || echo "0")
  ERROR=$(echo "$STATUS_RESP" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d.get('last_error') or '')" 2>/dev/null || echo "")

  printf "\r  Status: %-20s" "$STATUS"

  if [ "$STATUS" = "succeeded" ]; then
    echo ""
    echo ""
    echo "✅  Succeeded!"
    echo "   MR:   $MR_URL"
    echo "   Cost: \$$COST"
    break
  elif [ "$STATUS" = "failed" ]; then
    echo ""
    echo ""
    echo "❌  Failed!"
    echo "   Error: $ERROR"
    echo ""
    echo "   Retry: curl -X POST $BASE_URL/runs/$RUN_ID/retry"
    break
  fi

  sleep 3
done

echo ""
echo "📋  Events:"
curl -s "$BASE_URL/runs/$RUN_ID/events" | python3 -m json.tool
