#!/usr/bin/env bash

set -euo pipefail

readonly MIN_CONSUMERS=1
readonly MAX_CONSUMERS=8

usage() {
  echo "Usage: $0 [--no-deps] <consumer-count>" >&2
  echo "consumer-count must be an integer between ${MIN_CONSUMERS} and ${MAX_CONSUMERS}." >&2
}

scale_command=(docker compose up -d)
if [[ ${1:-} == --no-deps ]]; then
  scale_command+=(--no-deps)
  shift
fi

if [[ $# -ne 1 ]]; then
  usage
  exit 2
fi

requested_count=$1
if [[ ! $requested_count =~ ^[0-9]+$ ]]; then
  echo "Error: consumer count must be an integer." >&2
  usage
  exit 2
fi

if [[ ${#requested_count} -ne 1 ]] || ((
  requested_count < MIN_CONSUMERS || requested_count > MAX_CONSUMERS
)); then
  echo "Error: consumer count must be between ${MIN_CONSUMERS} and ${MAX_CONSUMERS}." >&2
  exit 2
fi
consumer_count=$requested_count

echo "Scaling analytics-consumer to ${consumer_count} instance(s)..."
"${scale_command[@]}" \
  --scale "analytics-consumer=${consumer_count}" \
  analytics-consumer

echo
echo "Active analytics consumers:"
docker compose ps --status running analytics-consumer
