#!/bin/sh
# Container entrypoint. launch.py starts the newest code (image or dashboard update)
# and rolls back an update that does not stay up.
cd /app
exec python launch.py "$@"
