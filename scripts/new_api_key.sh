#!/usr/bin/env bash
# Add an API key to .env. Older keys keep working until you delete them or they
# expire, so clients can switch without downtime.
#
#   scripts/new_api_key.sh service payments US+GB 90
#   scripts/new_api_key.sh admin alice "" 30
set -euo pipefail
cd "$(dirname "$0")/.."

if [ $# -lt 2 ] || { [ "$1" != admin ] && [ "$1" != service ]; }; then
  echo "usage: $0 admin|service name [JUR+JUR] [days_valid]" >&2
  exit 1
fi
role="$1" name="$2" jurisdictions="${3:-}" days="${4:-90}"
[[ "$name" =~ ^[A-Za-z0-9_.-]+$ ]] || { echo "invalid name" >&2; exit 1; }
[[ "$jurisdictions" =~ ^[A-Za-z+]*$ ]] || { echo "invalid jurisdictions" >&2; exit 1; }
[[ "$days" =~ ^[0-9]+$ ]] || { echo "invalid number of days" >&2; exit 1; }

# GNU date, then BSD date (macOS)
expires="$(date -d "+${days} days" +%F 2>/dev/null || date -v "+${days}d" +%F)"
key="$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')"
entry="${name}:${key}:${jurisdictions}:${expires}"
variable="$(echo "$role" | tr '[:lower:]' '[:upper:]')_API_KEYS"

tmp="$(mktemp)"
awk -v var="$variable" -v entry="$entry" '
  index($0, var "=") == 1 {
    found = 1
    sep = (length($0) > length(var) + 1) ? "," : ""
    print $0 sep entry
    next
  }
  { print }
  END { if (!found) print var "=" entry }
' .env > "$tmp"
cat "$tmp" > .env
rm -f "$tmp"

echo "Added $role key for $name, valid until $expires. It is shown only here:"
echo "$key"
echo "Restart to apply: docker compose up -d api"
