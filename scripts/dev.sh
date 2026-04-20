#!/usr/bin/env bash
# scripts/dev.sh — Start the full local stack with live logs
set -euo pipefail

echo "🚀  Starting full local stack..."
docker-compose up --build "$@"
