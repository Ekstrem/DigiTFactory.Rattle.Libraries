#!/usr/bin/env bash
# CI only. No network listener, no access to existing databases, no credentials.
set -euo pipefail
if [[ $# -lt 1 || $# -gt 2 || ! -x "$1" ]]; then echo 'Expected a hosted Rattle binary [reference checkout]' >&2; exit 2; fi
bin=$(pg_config --bindir)
# The distribution's client development package may be newer than its server.
if [[ ! -x "$bin/initdb" || ! -x "$bin/pg_ctl" ]]; then
    for candidate in /usr/lib/postgresql/*/bin; do
        if [[ -x "$candidate/initdb" && -x "$candidate/pg_ctl" ]]; then bin=$candidate; fi
    done
fi
for tool in initdb pg_ctl; do
    if [[ ! -x "$bin/$tool" ]]; then echo "PostgreSQL server tool missing: $bin/$tool" >&2; exit 1; fi
done
umask 077
work=$(mktemp -d /tmp/dtf-pg.XXXXXXXX)
data="$work/data"
"$bin/initdb" -D "$data" --username=dtf_ci --encoding=UTF8 --locale=C --auth-local=trust --auth-host=reject >/dev/null
trap '"$bin/pg_ctl" -D "$data" -m fast -w stop' EXIT
"$bin/pg_ctl" -D "$data" -o "-h '' -k $work -p 5432" -l "$work/server.log" -w start
env -i DTF_TEST_PG_SOCKET="$work" "$1" | tee "$work/check.log"
"$bin/pg_ctl" -D "$data" -m fast -o "-h '' -k $work -p 5432" -l "$work/server.log" -w restart
env -i DTF_TEST_PG_SOCKET="$work" "$1" recover | tee "$work/recovery.log"
python3 "$(dirname "$0")/../parity/live.py" "$work/check.log" "$work/recovery.log"
if [[ $# == 2 ]]; then
    python3 "$(dirname "$0")/../compat/postgres/verify.py" "$2" "$bin" "$work"
fi
