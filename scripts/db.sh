#!/usr/bin/env bash
# scripts/db.sh — Quick DB inspection shortcuts
set -euo pipefail

CMD="${1:-runs}"

case "$CMD" in
  runs)
    echo "📋  Recent runs:"
    docker-compose exec db psql -U agent -d agentdb -c \
      "SELECT id::text, ticket_key, status, attempt, run_cost_usd, created_at FROM runs ORDER BY created_at DESC LIMIT 20;"
    ;;
  events)
    RUN_ID="${2:-}"
    if [ -z "$RUN_ID" ]; then
      echo "Usage: ./scripts/db.sh events <run_id>"
      exit 1
    fi
    docker-compose exec db psql -U agent -d agentdb -c \
      "SELECT event_type, payload, created_at FROM run_events WHERE run_id='$RUN_ID' ORDER BY created_at;"
    ;;
  costs)
    echo "💰  Model call costs:"
    docker-compose exec db psql -U agent -d agentdb -c \
      "SELECT role, model, SUM(input_tokens) as input_t, SUM(output_tokens) as output_t, SUM(cost_usd)::numeric(8,4) as cost_usd FROM model_calls GROUP BY role, model ORDER BY cost_usd DESC;"
    ;;
  reset)
    echo "⚠️   Resetting all runs (dev only)..."
    docker-compose exec db psql -U agent -d agentdb -c \
      "TRUNCATE run_events, model_calls, runs CASCADE;"
    echo "✅  Done"
    ;;
  *)
    echo "Usage: ./scripts/db.sh [runs|events <run_id>|costs|reset]"
    ;;
esac
