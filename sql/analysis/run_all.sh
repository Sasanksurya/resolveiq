#!/usr/bin/env bash
# Run every analysis query in sql/analysis/ against the resolveiq-db container.
# Output for each query is printed and saved to sql/analysis/output/<name>.txt.
# Stops at the first SQL error.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
container="${DB_CONTAINER:-resolveiq-db}"
mkdir -p "$here/output"

for f in "$here"/[0-9][0-9]_*.sql; do
    name="$(basename "$f" .sql)"
    echo "===== $name ====="
    docker exec -i "$container" sh -c \
        'psql -X -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
        < "$f" | tee "$here/output/$name.txt"
done
echo "All queries ran."
