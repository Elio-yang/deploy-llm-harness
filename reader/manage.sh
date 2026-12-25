#!/usr/bin/env bash
# Run separately from the model. No inference or terminal restart is needed.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$(readlink -f -- "$0")")"
name=qwen-reader-gh01
endpoint=http://127.0.0.1:18083/ready
check() {
    curl --noproxy '*' --connect-timeout 2 --max-time 4 -fsS \
        -H 'Origin: http://127.0.0.1:18080' "$endpoint" | grep -Fq '"reader":1'
}
pid_for_reader() {
    local pid
    pid=$(tmux display-message -p -t "=$name:reader.0" '#{pane_pid}') || return 1
    [[ "$pid" =~ ^[0-9]+$ && -O "/proc/$pid" && "/proc/$pid/exe" -ef /usr/bin/python3 ]] || return 1
    grep -zFxq -- "$PWD/server.py" "/proc/$pid/cmdline" || return 1
    printf '%s\n' "$pid"
}
case "${1:-status}" in
    run)
        ulimit -c 0
        for tool in /usr/bin/{python3,setpriv,bwrap,pdftotext};do test -x "$tool";done
        exec /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -IBS "$PWD/server.py" >/dev/null 2>&1
        ;;
    start)
        if ! tmux has-session -t "=$name" 2>/dev/null; then
            if [[ -n "$(ss -H -ltn 'sport = :18083')" ]];then echo "Port 18083 already in use." >&2;exit 1;fi
            tmux new-session -d -s "$name" -n reader -c "$PWD" "$PWD/manage.sh" run
        fi
        for _ in {1..30};do
            if pid_for_reader >/dev/null 2>&1 && check 2>/dev/null;then exec "$PWD/manage.sh" status; fi
            sleep 0.5
        done
        echo "Reader did not become ready. Check manage.sh run and your installation." >&2;exit 1
        ;;
    status)
        pid=$(pid_for_reader) || { echo "No managed reader process.";exit 1; }
        check
        echo "Reader ready on GH loopback port 18083, PID $pid."
        ;;
    stop)
        pid=$(pid_for_reader) || { echo "No managed reader process.";exit 1; }
        kill -TERM "$pid"
        ;;
    *) echo "Usage: reader/manage.sh start|status|stop|run" >&2;exit 2 ;;
esac
