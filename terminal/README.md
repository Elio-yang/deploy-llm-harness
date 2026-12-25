# Authenticated browser terminal

The terminal runs an interactive Bash shell as your SSH account. Enable it only for your own session on a trusted laptop. The chat sidebar embeds the terminal login page from a separate origin. Enter the temporary credentials only there.

## One-time setup on the Linux host

From the repository root, install the pinned ttyd and Caddy builds into the ignored runtime directory. The second script installs the terminal UI assets. Both scripts check download hashes. The optional smoke test exercises a real shell under a disposable home through private Unix sockets.

```bash
./terminal/install.sh
./terminal/vendor-web.sh
python3 -B terminal/smoke.py
id -u
pwd
```

Record your Linux UID and the absolute checkout path. The host needs a private `/run/user/UID` directory owned by your account, an interactive SSH session, and permission for local stream socket forwarding.

## Start from your laptop

Set the destination, numeric remote UID and absolute path. Use an install path without spaces in this example. Close an existing tunnel on the same laptop port before running the combined command.

```bash
REMOTE=user@your-host
REMOTE_UID=1000
PROJECT=/home/user/deploy-llm-harness
CHAT=18080
TERM_PORT=18081
ssh -t -o ExitOnForwardFailure=yes -o ServerAliveInterval=60 \
  -L "127.0.0.1:$CHAT:127.0.0.1:8080" \
  -L "127.0.0.1:$TERM_PORT:/run/user/$REMOTE_UID/qwen-terminal/terminal.sock" \
  "$REMOTE" "$PROJECT/terminal/start.sh"
```

Use `CHAT=8080` and `TERM_PORT=18082` for x86-64. Keep the SSH window open. Visit the chat URL using `127.0.0.1`, click **Terminal**, and sign in as **terminal** with the temporary password printed in that SSH window. Do not save the password.

The shell starts in `~/qwen-work`. Run one terminal tab per host. Type `exit` to leave the shell and press Enter or Ctrl+C in the SSH window to close forwarding and remove both sockets. This leaves the inference service running.

## Boundaries

The reverse proxy checks the Host, Origin and password. It passes the authenticated identity to ttyd over a second private socket. Both sockets have mode 0600 in a mode 0700 directory. The Linux terminal service opens no TCP listener. Never forward the laptop ports to a public interface. An administrator or key policy can prohibit Unix socket forwarding even when ordinary SSH works.
