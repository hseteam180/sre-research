#!/usr/bin/env bash
set -euo pipefail
source /opt/sregym/.deployment/env.sh
cd /opt/sregym
exec uv run --frozen --no-dev python .deployment/pilot-status.py
