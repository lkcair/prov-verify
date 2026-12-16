#!/usr/bin/env bash
# Credentials of the gold databases (PostgreSQL per site, Neo4j) in /opt/lab-lab/provdist.env, mode 600.
# Leaves an existing file alone. Prints only the keys.
set -euo pipefail
ENV=/opt/lab-lab/provdist.env
umask 077
if [ ! -f "$ENV" ]; then
  pg=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 28)
  neo=$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 28)
  {
    echo "POSTGRES_USER=provdist"
    echo "POSTGRES_PASSWORD=$pg"
    echo "PROVDIST_PG_DSN=host=labterminal-lab-pg port=5432 user=provdist password=$pg dbname=postgres"
    echo "PROVDIST_NEO4J_PASSWORD=$neo"
    echo "NEO4J_AUTH=neo4j/$neo"
  } > "$ENV"
fi
sed 's/=.*/=<set>/' "$ENV"
