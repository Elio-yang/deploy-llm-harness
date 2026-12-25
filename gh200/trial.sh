#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$(readlink -f "$0")")"
[[ $(uname -s) = Linux && $(uname -m) = aarch64 ]]
session=qwen4-gh01
case ${1:-status} in
    start)
        [[ ${CUDA_VISIBLE_DEVICES-0} = 0 ]] || { echo 'GPU 0 is not allocated to this shell'; exit 1; }
        if tmux has-session -t "=$session" 2>/dev/null; then echo "$session already exists"; exit 1; fi
        tmux new-session -d -s "$session" -n server -c "$PWD" 'exec ./serve.sh >/dev/null 2>&1'
        sleep 2
        tmux has-session -t "=$session" || { echo 'Startup failed. Check GPU availability and port 8080.' >&2; exit 1; }
        echo "Starting $session. Check readiness with ./trial.sh status"
        ;;
    status)
        tmux list-panes -t "=$session:server" -F '#{pane_pid} #{pane_current_command}'
        curl --noproxy '*' -fsS http://127.0.0.1:8080/health
        echo
        ;;
    stop)
        pid=$(tmux display-message -p -t "=$session:server.0" '#{pane_pid}')
        [[ $pid =~ ^[0-9]+$ && -O /proc/$pid && $(readlink "/proc/$pid/exe") = "$PWD/bin/llama-server" &&
           $(readlink "/proc/$pid/cwd") = "$PWD" ]] &&
            ss -H -lntp 'sport = :8080' | grep -Fq "pid=$pid," ||
            { echo 'Refusing to interrupt an unrecognized process'; exit 1; }
        python3 -IBS - <<'PY'
import http.client, json, sys
c = http.client.HTTPConnection('127.0.0.1', 8080, timeout=5)
c.request('GET', '/slots')
r = c.getresponse()
if r.status != 200:
    sys.exit('Could not verify idle slots')
slots = json.load(r)
if len(slots) != 2 or any(s.get('is_processing') is not False for s in slots):
    sys.exit('Refusing to interrupt busy or unexpected slots')
PY
        tmux send-keys -t "=$session:server.0" C-c
        ;;
    *) echo 'Usage: ./trial.sh start|status|stop'; exit 2 ;;
esac
