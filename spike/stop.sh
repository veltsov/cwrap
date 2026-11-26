#!/bin/bash
# Spike: stop the host xpra client and the instance (by recorded PIDs, no pattern matching).
RUN=$XDG_RUNTIME_DIR/cwrap-spike
[ -f "$RUN/client.pid" ] && kill "$(cat "$RUN/client.pid")" 2>/dev/null
if [ -f "$RUN/info.json" ]; then
  P=$(python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['child-pid'])" "$RUN/info.json")
  kill -KILL "$P" 2>/dev/null   # pid 1 of the sandbox ignores TERM; KILL tears down the whole pid ns
fi
rm -f "$RUN/xpra.sock" "$RUN/client.pid"
