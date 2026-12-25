// This script runs only in the terminal's separate origin. Neither login data
// nor keystrokes cross the frame boundary. Hiding the pane keeps its PTY open.
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const gh = location.port === '18081';
  const parentOrigin = gh ? 'http://127.0.0.1:18080' : 'http://127.0.0.1:8080';
  document.querySelectorAll('.host').forEach(el => {
    el.textContent = gh ? 'GH200' : 'x86-64';
  });
  const announce = state => {
    if (parent !== window) parent.postMessage({ type: 'yang-terminal', state }, parentOrigin);
  };
  const password = $('password');
  const encoder = new TextEncoder();
  let active;
  let request;

  function reveal(visible) {
    password.type = visible ? 'text' : 'password';
    $('reveal').setAttribute('aria-pressed', String(visible));
    $('reveal').setAttribute('aria-label', visible ? 'Hide password' : 'Show password');
  }
  $('reveal').addEventListener('click', () => {
    reveal(password.type === 'password');
    password.focus();
  });
  function feedback(text, error = false) {
    $('feedback').classList.toggle('error', error);
    $('feedback').textContent = text;
  }
  function busy(loading) {
    for (const el of $('signin').elements) el.disabled = loading;
    $('connect').querySelector('span').textContent = loading ? 'Connecting…' : 'Connect to terminal';
  }
  function end(text, error = false) {
    const state = active;
    active = null;
    request?.abort();
    request = null;
    if (state) {
      clearTimeout(state.timer);
      state.resize?.disconnect();
      state.visibility?.disconnect();
      cancelAnimationFrame(state.frame);
      state.socket.close();
      state.term?.dispose();
    }
    $('screen').replaceChildren();
    $('shell').hidden = true;
    $('login').hidden = false;
    $('signin').reset();
    password.value = '';
    reveal(false);
    feedback(text, error);
    busy(false);
    announce('disconnected');
  }
  $('disconnect').addEventListener('click', () => end('Disconnected. Sign in again to start a new shell.'));
  window.addEventListener('focus', () => {
    if (document.activeElement === document.body) active?.term?.focus();
  });
  window.addEventListener('pagehide', () => end('Terminal closed.'));
  window.addEventListener('pageshow', e => { if (e.persisted) announce('ready'); });

  function openShell(token) {
    const socket = new WebSocket('ws://' + location.host + '/ws', ['tty', 'session.' + token]);
    socket.binaryType = 'arraybuffer';
    const state = active = { socket };
    const fail = () => {
      if (active === state) end('Could not open a shell. Check your SSH window and close any other terminal tab.', true);
    };
    state.timer = setTimeout(fail, 12000);
    const send = bytes => {
      if (active === state && socket.readyState === WebSocket.OPEN) socket.send(bytes);
    };
    socket.onclose = () => {
      if (active !== state) return;
      if (!state.term) return fail();
      end('Shell closed. Sign in again to reconnect.');
    };
    socket.onopen = () => {
      if (active !== state) return;
      clearTimeout(state.timer);
      try {
        $('login').hidden = true;
        $('shell').hidden = false;
        const screen = $('screen');
        const term = state.term = new window.Terminal({
          cursorBlink: true, scrollback: 4000, fontSize: 13, lineHeight: 1.25,
          fontFamily: '"SFMono-Regular", "SF Mono", Menlo, Monaco, "DejaVu Sans Mono", monospace',
          theme: {
            background: '#18181b', foreground: '#eeeaf9', cursor: '#c8b6ff',
            blue: '#8aaafa', brightBlue: '#aec7ff', green: '#74d6b0',
            magenta: '#bd9bff', red: '#ff91a4', selectionBackground: '#6553a575'
          },
          linkHandler: { activate() {} }
        });
        const fit = new window.FitAddon.FitAddon();
        term.loadAddon(fit);
        term.open(screen);
        function size() {
          $('size').textContent = term.cols + ' × ' + term.rows;
          return { columns: term.cols, rows: term.rows };
        }
        function adjust() {
          if (active !== state) return;
          if (!screen.clientWidth || !screen.clientHeight) return;
          fit.fit();
          // A hidden iframe may keep document focus while its textarea loses
          // focus. Restore only inside the active frame, never while editing chat.
          if (document.hasFocus() && document.activeElement === document.body) term.focus();
        }
        adjust();
        send(encoder.encode(JSON.stringify({ AuthToken: '', ...size() })));
        term.onResize(() => send(encoder.encode('1' + JSON.stringify(size()))));
        term.onData(text => send(encoder.encode('0' + text)));
        term.onBinary(bytes => send(Uint8Array.from('0' + bytes, c => c.charCodeAt(0))));
        const scheduleFit = () => {
          cancelAnimationFrame(state.frame);
          state.frame = requestAnimationFrame(adjust);
        };
        state.visibility = new IntersectionObserver(scheduleFit);
        state.visibility.observe(screen);
        state.resize = new ResizeObserver(scheduleFit);
        state.resize.observe(screen);
        term.focus();
        announce('connected');
      } catch { fail(); }
    };
    // ttyd sends binary frames prefixed with a command byte. Render output
    // only. Ignore title and preference messages from the remote process.
    let pending = 0;
    let paused = false;
    socket.onmessage = event => {
      if (active !== state || !state.term) return;
      const data = new Uint8Array(event.data);
      if (data[0] !== 48 || data.length === 1) return;
      pending += data.length;
      if (!paused && pending >= 512 * 1024) {
        paused = true;
        send(encoder.encode('2'));
      }
      state.term.write(data.subarray(1), () => {
        pending -= data.length;
        if (paused && pending < 128 * 1024) {
          paused = false;
          send(encoder.encode('3'));
        }
      });
    };
  }

  $('signin').addEventListener('submit', async event => {
    event.preventDefault();
    if (active || request) return;
    const user = $('user').value.trim();
    if (!user || user.includes(':')) {
      feedback('Enter the username from the SSH window.', true);
      $('user').focus();
      return;
    }
    const auth = 'Basic ' + btoa(String.fromCharCode(...encoder.encode(user + ':' + password.value)));
    password.value = '';
    reveal(false);
    feedback('');
    busy(true);
    const attempt = request = new AbortController();
    const timer = setTimeout(() => attempt.abort(), 12000);
    try {
      const response = await fetch('/session', {
        method: 'POST', mode: 'same-origin', redirect: 'error', credentials: 'omit',
        cache: 'no-store', referrerPolicy: 'no-referrer', signal: attempt.signal,
        headers: { Authorization: auth }
      });
      if (request !== attempt) return;
      if (response.status === 401 || response.status === 403) {
        feedback('Check the username and temporary password in your SSH window.', true);
      } else if (response.ok) {
        const { token } = await response.json();
        if (request !== attempt) return;
        if (typeof token !== 'string' || !/^[A-Za-z0-9_-]{16,256}$/.test(token)) throw new Error();
        openShell(token);
      } else {
        feedback('The terminal service is unavailable. Check your SSH window.', true);
      }
    } catch {
      if (request === attempt) feedback('Could not connect. Keep the SSH terminal window open and try again.', true);
    } finally {
      clearTimeout(timer);
      if (request === attempt) {
        request = null;
        if (!active) {
          busy(false);
          password.focus();
        }
      }
    }
  });
  announce('ready');
})();
