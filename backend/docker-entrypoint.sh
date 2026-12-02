#!/bin/sh
set -e
# First start: fetch the Piper voice into the data volume (about 60 MB, once).
python -m readcast.voices ensure
exec "$@"
