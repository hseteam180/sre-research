#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/clients/yandex_sre/driver.py" "$@"
