#!/bin/sh
# One interactive Mac window. Retain SSH diagnostics only when explicitly requested.
set -eu
umask 077
diagnose=no
reconnect=no
route=direct
if [ -n "${QWEN_JUMP:-}" ]; then route=portal; fi
for opt in "$@"; do
    case "$opt" in
        --diagnose) diagnose=yes ;;
        --reconnect) reconnect=yes ;;
        --direct) route=direct ;;
        -h|--help)
            echo 'Usage: qwen [--direct] [--diagnose] [--reconnect]'
            echo 'Set QWEN_REMOTE=user@host, QWEN_UID and QWEN_ROOT. QWEN_JUMP=user@gateway is optional.'
            echo 'Use --direct to skip the configured jump host.'
            exit 0 ;;
        *) echo 'Usage: qwen [--direct] [--diagnose] [--reconnect]' >&2; exit 2 ;;
    esac
done

# SSH executes the proxy and remote commands using a shell. Accept only
# simple host names or SSH aliases and an absolute path without spaces.
case ${QWEN_REMOTE:-} in ''|-*|*[!a-zA-Z0-9_.@-]*) echo 'Set QWEN_REMOTE to user@host.' >&2; exit 2 ;; esac
case ${QWEN_JUMP:-} in -*|*[!a-zA-Z0-9_.@-]*) echo 'Invalid QWEN_JUMP.' >&2; exit 2 ;; esac
case ${QWEN_UID:-} in ''|0|*[!0-9]*) echo 'Set QWEN_UID to your remote numeric user ID.' >&2; exit 2 ;; esac
case ${QWEN_ROOT:-} in /*[!a-zA-Z0-9_./-]*|/|[!/]*) echo 'Set QWEN_ROOT to an absolute checkout path without spaces.' >&2; exit 2 ;; esac
: "${QWEN_ROOT:?Set the absolute remote checkout path}"

if [ "$diagnose" = yes ]; then
    logs="$HOME/Library/Logs/Qwen"
    mkdir -p "$logs"
    dir=$(mktemp -d "$logs/$(date +%Y%m%d-%H%M%S)-XXXXXXXX")
    printf 'Private SSH diagnostics: %s\n' "$dir"
fi
if [ "$route" = direct ]; then
    echo 'Connecting directly to the inference host.'
fi

connect() {
    proxy='/usr/bin/ssh -a -S none -o BatchMode=yes -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3'
    set -- -t -a -S none -o BatchMode=yes -o ExitOnForwardFailure=yes \
        -o ConnectTimeout=15 -o ServerAliveInterval=15 -o ServerAliveCountMax=3
    if [ "$diagnose" = yes ]; then
        proxy="$proxy"' -vv -E "$QWEN_DIAG/portal.log"'
        set -- "$@" -vv -E "$QWEN_DIAG/gh200.log"
    fi
    if [ "$route" = direct ]; then
        # Override a jump host inherited from a wildcard or host-specific SSH config.
        set -- "$@" -o ProxyCommand=none
    else
        set -- "$@" -o "ProxyCommand=$proxy -W %h:%p $QWEN_JUMP"
    fi
    /usr/bin/ssh "$@" \
        -L 127.0.0.1:18080:127.0.0.1:8080 \
        -L 127.0.0.1:18081:/run/user/${QWEN_UID}/qwen-terminal/terminal.sock \
        -L 127.0.0.1:18083:127.0.0.1:18083 \
        -L 127.0.0.1:18084:/run/user/${QWEN_UID}/qwen-workspace/api.sock \
        "$QWEN_REMOTE" "$QWEN_ROOT/tools/qwen-all"
}

stamp() { date '+%Y-%m-%d %H:%M:%S %Z (%z)'; }
transient='Connection reset by peer|Broken pipe|Connection timed out|Timeout, server .*not responding|Connection to .* closed by remote host|Network is unreachable|Operation timed out'
permanent='Permission denied|Authentication failed|Host key verification failed|REMOTE HOST IDENTIFICATION HAS CHANGED|Address already in use|Could not request local forwarding|Bad configuration option'

# Browser tabs routinely close forwarded channels. A channel-level broken
# pipe is not a failure of the SSH transport and must never trigger a retry.
transport_errors() {
    grep -Eiv '(^|[[:space:]])(debug[123]:|channel [0-9]+:)' |
        grep -Ei "$transient|$permanent|Connection closed|Forwarding failed|Connection refused" || true
}

trap 'exit 130' INT
trap 'exit 143' TERM HUP
attempt=1
while :; do
    status=0
    network=no
    if [ "$diagnose" = yes ]; then
        QWEN_DIAG="$dir/attempt-$attempt"
        mkdir "$QWEN_DIAG"
        export QWEN_DIAG
        start=$(date +%s)
        printf 'Route %s\nStart %s\n' "$route" "$(stamp)" >"$QWEN_DIAG/times.txt"
    fi
    if [ "$diagnose" = yes ] || [ "$reconnect" = yes ]; then
        # OpenSSH may write the actual reset to stderr even with -E.
        # The remote PTY, including both sign-in codes, goes straight to the terminal.
        exec 3>&1
        errors=$(connect 2>&1 1>&3 3>&-) || status=$?
        exec 3>&-
        if [ -n "$errors" ]; then printf '%s\n' "$errors" >&2; fi
        if [ "$diagnose" = yes ]; then
            printf 'End %s, SSH status %s, elapsed %ss\n' "$(stamp)" "$status" "$(( $(date +%s) - start ))" >>"$QWEN_DIAG/times.txt"
        fi
        if [ "$status" -ne 0 ]; then
            signals=$(printf '%s\n' "$errors" | transport_errors)
            if [ "$diagnose" = yes ]; then
                for hop in portal gh200; do
                    file="$QWEN_DIAG/$hop.log"
                    [ -s "$file" ] || continue
                    lines=$(transport_errors <"$file")
                    [ -n "$lines" ] || continue
                    printf '%s SSH diagnostics\n' "$hop" >&2
                    printf '%s\n' "$lines" | tail -5 >&2
                    signals=$(printf '%s\n%s\n' "$signals" "$lines")
                done
            fi
            reason=unclassified
            if printf '%s\n' "$signals" | grep -Eiq "$permanent"; then
                reason=setup-error
            elif printf '%s\n' "$signals" | grep -Eiq "$transient"; then
                network=yes
                reason=transport-error
                if [ "$route" = portal ] && printf '%s\n' "$signals" | grep -Fiq "Read from remote host ${QWEN_JUMP##*@}: Connection reset by peer"; then
                    reason=portal-connection-reset
                elif [ "$route" = direct ] && printf '%s\n' "$signals" | grep -Fiq 'Connection reset by peer'; then
                    reason=direct-connection-reset
                fi
            fi
            if [ "$diagnose" = yes ]; then
                printf 'Observed %s\n' "$reason" >>"$QWEN_DIAG/times.txt"
                cat "$QWEN_DIAG/times.txt" >&2
            fi
        fi
    else
        connect || status=$?
    fi
    if [ "$status" -ne 255 ] || [ "$reconnect" != yes ] || [ "$network" != yes ] || [ "$attempt" -ge 4 ]; then
        exit "$status"
    fi
    delay=$((5 << (attempt - 1)))
    printf 'Tunnel dropped. Reconnecting in %s seconds. Use the new browser codes.\n' "$delay" >&2
    sleep "$delay"
    attempt=$((attempt + 1))
done
