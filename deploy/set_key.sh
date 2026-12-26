#!/usr/bin/env bash
set -euo pipefail

name="${1:?usage: set_key.sh NAME}"
[[ "$name" =~ ^[A-Z_]+$ ]] || { echo "Bad name"; exit 2; }
cd "$(dirname "$0")/.."

IFS= read -rsp "$name (hidden): " value
echo
value="${value//[[:space:]]/}"
[[ -n "$value" ]] || { echo "Empty, nothing changed"; exit 1; }

umask 077
touch .env
new="$(mktemp .env.XXXXXX)"
trap 'rm -f "$new"' EXIT
grep -v "^$name=" .env > "$new" || true
[[ -z "$(tail -c1 "$new")" ]] || echo >> "$new"
printf '%s=%s\n' "$name" "$value" >> "$new"
mv "$new" .env

docker compose -f docker-compose.yml -f deploy/docker-compose.server.yml up -d --no-deps --no-build api
echo "Saved, the API is restarting"
