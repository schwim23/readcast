#!/bin/sh
set -e
# First start: fetch the speech model into the data volume (Kokoro ~350 MB, once).
python -m readcast.voices ensure
exec "$@"
