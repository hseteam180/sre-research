#!/usr/bin/env bash
# Run once on the management server as the owner of the release.
set -euo pipefail
umask 077
R="$HOME/.local/share/sre-research"
V="$R/releases/r1"
mkdir -p "$R/secure" "$R/private" "$R/secure/providers"
chmod 700 "$R/secure" "$R/private"
cd "$R/secure"
python3 - <<'PY'
from pathlib import Path
import secrets,os
def create(name,content):
    if not Path(name).exists():
        with open(name,"x") as f: f.write(content)
if not Path('db.password').exists() and Path('worker.env').exists():
    raise SystemExit("Missing database password file")
create("db.password",secrets.token_urlsafe(36))
password=Path("db.password").read_text()
create("admin-password",secrets.token_urlsafe(24))
for name in ("research","preview"):
    url=f"DATABASE_URL=postgresql+psycopg://research:{password}@127.0.0.1:55432/{name}\n"
    if name=="research": create("worker.env",url)
    create(name+".env",url+"JWT_SECRET="+secrets.token_urlsafe(42)+"\n")
PY
if ! docker container inspect sre-research-r1-db >/dev/null 2>&1; then
  docker run -d --name sre-research-r1-db --restart unless-stopped \
    -e POSTGRES_DB=research -e POSTGRES_USER=research -e POSTGRES_PASSWORD_FILE=/run/secrets/db \
    --mount type=bind,src="$R/secure/db.password",dst=/run/secrets/db,readonly \
    -v sre-research-r1-data:/var/lib/postgresql/data -p 127.0.0.1:55432:5432 postgres:16-alpine
fi
for i in {1..30}; do
  if docker exec sre-research-r1-db pg_isready -h 127.0.0.1 -U research >/dev/null; then break; fi
  sleep 2
done
docker exec sre-research-r1-db psql -U research -Atc "select 1 from pg_database where datname='preview'" | grep -q 1 || docker exec sre-research-r1-db createdb -U research preview
docker exec sre-research-r1-db pg_isready -h 127.0.0.1 -U research
