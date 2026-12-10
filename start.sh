#!/bin/sh
# Container entrypoint. After a dashboard update, watch the new version for 60 s
# and put the previous version back if it does not stay up.
cd /app
if [ -f .just_updated ]; then
  rm -f .just_updated
  python run.py &
  PID=$!
  trap 'kill -TERM $PID 2>/dev/null' TERM INT
  sleep 60
  if ! kill -0 $PID 2>/dev/null; then
    echo "New version did not start, rolling back." >&2
    if [ -d .previous ]; then cp -a .previous/. /app/ && touch .rolled_back; fi
    exit 1
  fi
  wait $PID
  exit $?
fi
exec python run.py
