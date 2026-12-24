#!/bin/bash
set -e
cd "$(dirname "$0")"
exec .venv/bin/python3 -m fuji_lut "$@"
