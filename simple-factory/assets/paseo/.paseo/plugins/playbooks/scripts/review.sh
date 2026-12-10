#!/bin/sh
set -eu
exec python3 "$(dirname "$0")/factory.py" review-step
