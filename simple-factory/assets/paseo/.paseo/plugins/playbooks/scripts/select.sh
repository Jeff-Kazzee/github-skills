#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/factory.py" select-step
