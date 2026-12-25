// The workspace has its own origin. Explicit agent steps, tool results and
// connection state cross the frame boundary. Authentication stays inside.
(() => {
  'use strict';
  const ORIGIN = 'http://127.0.0.1:18080';
  const TYPE = 'qwen-workspace';
  const UUID = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  const MiB = 1048576;
  const encoder = new TextEncoder();
  const $ = id => document.getElementById(id);
  const on = (id, fn) => $(id).addEventListener('click', fn);
  const say = (event, payload = {}) => {
    if (parent !== window) parent.postMessage({ type: TYPE, event, ...payload }, ORIGIN);
  };
  const bytes = n => n < 1024 ? n + ' B' : n < MiB ? (n / 1024).toFixed(1) + ' KiB' : (n / MiB).toFixed(1) + ' MiB';
  const errors = {
    expired: 'Workspace authorization expired. Connect again to continue.',
    denied: 'Access denied by the workspace permission policy.',
    approval_required: 'This action needs a new approval.',
    unsaved_changes: 'Save or discard your unfinished change before retrying.',
    unauthorized: 'Sign in with the current workspace passcode from your SSH window.',
    not_found: 'File or project unavailable. Refresh the list and try again.',
    invalid_path: 'Use a relative file path, such as src/main.py. Avoid empty directories, . and ..',
    invalid_project: 'Open the current chat again and retry.',
    busy: 'Workspace busy. Please retry after the current operation finishes.',
    no_match: 'No matching text. Read the latest file before proposing another edit.',
    ambiguous: 'The proposed text appears more than once. Use a more specific block.',
    binary_file: 'This file is not UTF-8 text.',
    conflict: 'The file changed since you opened it. Cancel and reopen the file to see its current contents.',
    exists: 'That path is already in use.',
    unsafe: 'The project contains an unsupported file or link.',
    storage: 'Storage unavailable. Check the SSH connection and disk space.',
    quota: 'Project limit reached. Check file sizes, file count and the number of projects.',
    too_large: 'Files must be at most 8 MiB.',
    timeout: 'Request timed out. Check your workspace connection.',
    cancelled: 'Action canceled.',
    offline: 'Workspace unavailable. Check the private SSH connection and try again.'
  };
  let chat = null, token = '', connected = false, listing = null;
  let panel = 'locked', edit = null, operation = null;
  let current = null, permittedRun = null, queued = null;
  let capability = '', policy = 'ask', engine = 'native';
  let agentRun = null, pendingStep = null;
  const policies = {
    ask: 'Approve every request, including listing and reading files.',
    read: 'Qwen may list and read files automatically. Changes and commands are blocked.',
    changes: 'Qwen may list and read files automatically. Approve each change or command.'
  };
  const seen = new Set();
  let changes = new Set();

  function inform(text = '', error = false) {
    $('notice').textContent = text;
    $('notice').classList.toggle('error', error);
  }
  function show(id) {
    panel = id;
    $('contents').disabled = !!operation;
    $('path').disabled = !!operation;
    for (const el of document.querySelectorAll('main')) el.hidden = el.id !== id;
    $(id).scrollTop = 0;
    inform();
  }
  function permissions() {
    $('tab-models').disabled = !!(operation || current || queued);
    $('manager').classList.toggle('connected', connected);
    $('permission-label').textContent = connected ? 'Connected to this chat' : 'Qwen disconnected';
    $('permission-text').textContent = permittedRun
      ? 'Commands and writes are allowed for the current response.'
      : policies[connected ? policy : $('policy').value];
    $('policy').disabled = connected || !!(current || operation);
    $('engine').disabled = $('policy').disabled;
    $('engine-note').hidden = (connected ? engine : $('engine').value) !== 'opencode';
    $('revoke').hidden = !permittedRun;
    $('connect').hidden = connected || !listing?.exists;
    $('disconnect').hidden = !connected;
    $('delete-project').hidden = !listing?.exists || connected;
    for (const el of document.querySelectorAll('#manager button:not(#done,#disconnect,#revoke,#signout,#workspace-tabs button,#studio button), #editor button, #signin button')) {
      el.disabled = !!(current || operation);
    }
  }
  $('policy').addEventListener('change', permissions);
  $('engine').addEventListener('change', permissions);
  function reportState() {
    say('state', connected ? {chat,connected,mode:policy,engine} : {chat,connected});
  }
  function release(owner, secret, bearer) {
    if (!owner || !secret || !bearer) return;
    // Capture the old secrets before clearing local access. Keepalive allows
    // revocation to finish across pagehide without any persistent credential.
    fetch('/permission', {
      method:'POST',mode:'cors',cache:'no-store',credentials:'omit',
      redirect:'error',referrerPolicy:'no-referrer',keepalive:true,
      headers:{'Content-Type':'application/json',Authorization:'Bearer '+bearer},
      body:JSON.stringify({chat:owner,grant:secret,mode:'off'})
    }).catch(() => {});
  }
  function grant(enabled) {
    if (!enabled) {
      cancelAgent();
      release(chat,capability,token);
      capability = '';
      policy = 'ask';
      $('policy').value = 'ask';
      engine = 'native';
      $('engine').value = 'native';
    }
    connected = enabled;
    permittedRun = null;
    permissions();
    reportState();
  }
  function resetEdit() {
    edit = null;
    $('upload').value = $('path').value = $('contents').value = $('preview').textContent = '';
    $('editor-info').textContent = $('editor-hint').textContent = '';
  }
  function clear() {
    clearStudio();
    queued = null;
    operation?.abort();
    operation = null;
    cancelTool();
    grant(false);
    seen.clear();
    listing = null;
    latestPatch = null;
    changes.clear();
    $('blocks').replaceChildren();
    $('last-patch').replaceChildren();
    $('last-patch').hidden = !latestPatch || !changes.has(latestPatch.path);
    if (!$('last-patch').hidden) WorkspaceDiff.render($('last-patch'),latestPatch);
    $('changed').replaceChildren();
    $('rows').replaceChildren();
    $('existing').hidden = $('new-project').hidden = true;
    $('code').value = $('proposed').textContent = $('action-location').textContent = '';
    resetEdit();
  }
  function signOut() {
    clear();
    token = '';
    show('locked');
  }

  async function post(route, body, control) {
    const headers = {'Content-Type': 'application/json'};
    if (route !== '/login') headers.Authorization = 'Bearer ' + token;
    const timeout = AbortSignal.timeout(route === '/tool' ? 75000 : 20000);
    let response, data;
    try {
      response = await fetch(route, {
        method:'POST', mode:'cors', cache:'no-store', credentials:'omit',
        redirect:'error', referrerPolicy:'no-referrer', headers,
        body:JSON.stringify(body), signal:AbortSignal.any([control.signal, timeout])
      });
      data = await response.json();
    } catch {
      throw new Error(timeout.aborted ? 'timeout' : 'offline');
    }
    if (!response.ok || data.error) {
      const code = typeof data.error === 'string' && /^[a-z_]{1,40}$/.test(data.error) ? data.error : 'request';
      throw new Error(code);
    }
    return data;
  }

  // Ignore responses for abandoned views, especially when changing chats.
  async function operate(action) {
    if (operation || current) return;
    const op = operation = new AbortController();
    inform();
    permissions();
    try { await action(op); }
    catch (error) {
      if (operation !== op) return;
      if (error.message === 'unauthorized' && token) signOut();
      inform(errors[error.message] || 'Could not complete the operation.', true);
    } finally {
      if (operation === op) {
        operation = null;
        if (queued) {
          const next = queued;
          queued = null;
          receiveTool(next);
        }
      }
      permissions();
    }
  }
  const byName = new Intl.Collator(undefined, {numeric:true, sensitivity:'base'});
  function renderTree(files) {
    const rows = $('rows');
    // The previous tree belongs to this chat. clear() removes it on chat switch or sign-out.
    const collapsed = new Set(Array.from(rows.querySelectorAll('details:not([open])'), el => el.dataset.path));
    const directory = () => ({folders:new Map(), files:[]});
    const root = directory();
    for (const file of files) {
      const parts = file.path.split('/');
      const name = parts.pop();
      let parent = root;
      for (const part of parts) {
        if (!parent.folders.has(part)) parent.folders.set(part,directory());
        parent = parent.folders.get(part);
      }
      parent.files.push({name,file});
    }

    function appendDirectory(node, parentList, prefix) {
      for (const name of Array.from(node.folders.keys()).sort(byName.compare)) {
        const path = prefix + name;
        const group = document.createElement('li');
        group.className = 'directory';
        const folder = document.createElement('details');
        folder.dataset.path = path;
        folder.open = !collapsed.has(path);
        const summary = document.createElement('summary');
        summary.title = path;
        const label = document.createElement('span');
        label.textContent = name;
        summary.append(document.querySelector('#manager header svg').cloneNode(true), label);
        const items = document.createElement('ul');
        appendDirectory(node.folders.get(name), items, path + '/');
        folder.append(summary, items);
        group.append(folder);
        parentList.append(group);
      }
      for (const {name,file} of node.files.sort((a,b) => byName.compare(a.name,b.name))) {
        const row = $('file-row').content.cloneNode(true);
        row.querySelector('.filename span').textContent = name;
        if (changes.has(file.path)) row.querySelector('li').classList.add('changed');
        row.querySelector('small').textContent = bytes(file.size);
        for (const button of row.querySelectorAll('button')) {
          const action = button.dataset.action;
          button.title = action[0].toUpperCase() + action.slice(1) + ' ' + file.path;
          button.setAttribute('aria-label',button.title);
          button.onclick = () => fileAction(action,file);
        }
        parentList.append(row);
      }
    }
    const tree = document.createDocumentFragment();
    appendDirectory(root, tree, '');
    rows.replaceChildren(tree);
  }

  function render(files) {
    listing = files;
    resetEdit();
    show('manager');
    $('new-project').hidden = files.exists;
    $('existing').hidden = !files.exists;
    if (!files.exists && connected) grant(false);
    permissions();
    renderTree(files.files);
    $('changes').hidden = !changes.size;
    $('changes').open = false;
    $('changes').querySelector('summary').textContent = 'Last change · ' + changes.size + (changes.size === 1 ? ' file' : ' files');
    $('last-patch').replaceChildren();
    $('last-patch').hidden = !latestPatch || !changes.has(latestPatch.path);
    if (!$('last-patch').hidden) WorkspaceDiff.render($('last-patch'),latestPatch);
    $('changed').replaceChildren();
    const paths = new Set(files.files.map(f=>f.path));
    for (const path of changes) {
      const row = document.createElement('li');
      row.textContent = (paths.has(path) ? 'Saved ' : 'Removed ') + path;
      $('changed').append(row);
    }
    $('file-count').textContent = 'Files · ' + files.files.length;
    $('usage').textContent = bytes(files.bytes) + ' of 16 MiB';
    document.querySelector('progress').value = files.bytes;
    $('empty').hidden = files.files.length !== 0;
  }
  function refresh() {
    if (!token || panel === 'editor' || current || operation || studio.model) return;
    show('manager');
    if (!chat) {
      inform('Start a chat first to use its project.');
      permissions();
      return;
    }
    operate(async op => {
      op.listing = true;
      const data = await post('/files', {chat}, op);
      if (operation === op) render(data);
    });
  }

  $('signin').onsubmit = event => {
    event.preventDefault();
    if (operation || current) return;
    const code = $('code').value.trim();
    $('code').value = '';
    operate(async op => {
      const data = await post('/login', {code}, op);
      if (operation !== op) return;
      if (!data.token || typeof data.token !== 'string') throw new Error('unauthorized');
      token = data.token;
      operation = null;
      if (studio.requested && studio.requested.chat === chat) {
        const request = studio.requested;
        studio.requested = null;
        openModel(request.model, request.prompt, request.params);
      }
      else refresh();
    });
  };
  on('close-login', () => {
    signOut();
    say('hide', {chat});
  });
  on('signout', signOut);
  on('refresh', refresh);
  on('create', () => operate(async op => {
    const data = await post('/create', {chat}, op);
    if (operation === op) render(data);
  }));
  on('connect', () => {
    if (!token || !chat || !listing?.exists || current || operation || studio.model) return;
    if (connected) return;
    const mode = $('policy').value;
    const selected = $('engine').value;
    if (!Object.hasOwn(policies,mode) || !['native','opencode'].includes(selected)) return;
    const owner = chat, bearer = token;
    operate(async op => {
      const permission = {chat:owner,mode};
      if (selected === 'opencode') permission.engine = selected;
      const data = await post('/permission',permission,op);
      if (typeof data.grant !== 'string' || !data.grant) throw new Error('denied');
      if (operation !== op || owner !== chat || token !== bearer) {
        release(owner,data.grant,bearer);
        return;
      }
      capability = data.grant;
      policy = mode;
      engine = selected;
      grant(true);
      say('connected',{chat,mode,engine});
    });
  });
  on('done', () => say('hide', {chat}));
  on('revoke', () => { permittedRun = null; permissions(); });
  on('disconnect', () => {
    if (current) {
      const ids = current.ids;
      cancelTool();
      say('result', {...ids, result:{error:'cancelled'}});
    }
    grant(false);
  });

  function encode(buffer) {
    const data = new Uint8Array(buffer);
    let s = '';
    for (let i = 0; i < data.length; i += 16384) s += String.fromCharCode(...data.subarray(i,i+16384));
    return btoa(s);
  }
  function decode(data) {
    const s = atob(data);
    const output = new Uint8Array(s.length);
    for (let i=0; i<s.length; i++) output[i] = s.charCodeAt(i);
    return output;
  }
  function download(file, data) {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([data],{type:'application/octet-stream'}));
    link.download = file.path.split('/').pop();
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),1000);
  }

  function editor(action, file, title, info, save, hint) {
    show('editor');
    edit = {action, file};
    $('editor-title').textContent = title;
    $('editor-info').textContent = info;
    $('editor-hint').textContent = hint;
    $('save').textContent = save;
    $('save').className = ['delete','destroy'].includes(action) ? 'destructive' : 'primary';
    $('back').textContent = action === 'preview' ? 'Back to files' : 'Cancel';
    $('edit-text').hidden = true;
    $('contents').hidden = action !== 'edit' && action !== 'new';
    $('preview').hidden = action !== 'preview';
    $('path-label').hidden = $('path').hidden = action !== 'upload' && action !== 'rename' && action !== 'new';
    if (!$('path').hidden) {
      $('path').value = action === 'new' ? '' : action === 'upload' ? file.name : file.path;
      $('path').focus();
    }
  }
  function fileAction(action, file) {
    if (current || operation) return;
    if (action === 'delete') {
      editor('delete',file,'Delete file?',file.path,'Delete file','This permanently removes the file from this project.');
    } else if (action === 'rename') {
      editor('rename',file,'Rename file',file.path,'Rename','Enter a relative path to rename or move this file.');
    } else {
      operate(async op => {
        const reply = await post('/get', {chat,path:file.path}, op);
        if (operation !== op) return;
        const data = decode(reply.data);
        if (action === 'download') return download(file,data);
        preview(file, data);
      });
    }
  }
  function preview(file, data) {
    editor('preview',file,'File preview',file.path,'Download',bytes(data.length));
    edit.data = data;
    const sample = data.slice(0,65536);
    try {
      if (sample.includes(0)) throw new Error();
      const cut = sample.length !== data.length;
      const contents = new TextDecoder('utf-8',{fatal:true}).decode(sample,{stream:cut});
      $('preview').textContent = contents || '(Empty file)';
      if (!cut) {
        edit.text = contents;
        $('edit-text').hidden = false;
      }
      if (cut) $('editor-hint').textContent += ' · Showing the first 64 KiB';
    } catch {
      $('preview').textContent = 'Preview is available for UTF-8 text files. Download to view this file.';
    }
  }
  // A tool can run with a preview open. Changes to that file must be
  // reread, while edits still in progress in the browser must stay intact.
  async function refreshAfterTool(job) {
    const open = edit?.action === 'preview' ? edit : null;
    const listing = await post('/files',{chat},job.control);
    if (current !== job) return;
    render(listing);
    if (!open) return;
    const file = listing.files.find(row => row.path === open.file.path);
    if (!file) {
      inform('The open file was removed from the project.');
      return;
    }
    if (changes.has(file.path)) {
      const reply = await post('/get',{chat,path:file.path},job.control);
      if (current !== job) return;
      preview(file,decode(reply.data));
      inform('Updated by Qwen · Showing the latest file');
    } else {
      preview(file,open.data);
      inform('Qwen changed other project files.');
    }
  }
  function encodedText() {
    const text = $('contents').value;
    const content = edit.crlf ? text.replace(/\n/g,'\r\n') : text;
    return encoder.encode(edit.bom ? '\uFEFF'+content : content);
  }
  function textSize() {
    if (!edit || !['edit','new'].includes(edit.action)) return;
    edit.confirmDiscard = false;
    $('back').textContent = 'Cancel';
    $('editor-hint').textContent = bytes(encodedText().length) + ' of 64 KiB · UTF-8 · ' + (edit.crlf?'CRLF':'LF');
  }
  $('contents').oninput = textSize;
  on('edit-text', () => {
    if (edit?.action !== 'preview' || edit.text === undefined) return;
    const {file,data,text} = edit;
    editor('edit',file,'Edit text',file.path,'Save changes','');
    edit.data = data;
    edit.bom = data[0]===239 && data[1]===187 && data[2]===191;
    edit.crlf = text.includes('\r\n') && !/[\r\n]/.test(text.replace(/\r\n/g,''));
    $('contents').value = text;
    edit.original = $('contents').value;
    textSize();
    $('contents').focus();
  });
  on('new-text', () => {
    editor('new',null,'New text file','Enter a relative path, such as src/main.py.','Create file','');
    $('contents').value = '';
    edit.original = '';
    textSize();
  });
  function uploadHint() {
    const replace = listing.files.some(f=>f.path === $('path').value);
    $('save').textContent = replace ? 'Replace file' : 'Upload';
    $('editor-hint').textContent = replace ? 'Uploading will replace the existing file.' : 'Enter a relative path, such as data/input.csv.';
  }
  on('pick-file', () => $('upload').click());
  $('upload').onchange = () => {
    const file = $('upload').files[0];
    $('upload').value = '';
    if (!file || !listing?.exists || current || operation) return;
    if (file.size > 8*MiB) return inform(errors.too_large, true);
    editor('upload',file,'Upload file',file.name+' · '+bytes(file.size),'Upload','');
    uploadHint();
  };
  $('path').oninput = () => { if (edit?.action === 'upload') uploadHint(); };
  on('delete-project', () => {
    if (connected) return;
    editor('destroy',null,'Delete this project?', 'The server will permanently delete every file in the project for this chat.',
      'Delete project','Your chat will remain in this browser.');
  });
  on('back', () => {
    if (edit && ['edit','new'].includes(edit.action) && $('contents').value !== edit.original && !edit.confirmDiscard) {
      edit.confirmDiscard = true;
      $('back').textContent = 'Discard changes';
      return;
    }
    render(listing);
  });
  on('save', () => {
    if (!edit || operation || current) return;
    const {action,file,data} = edit;
    if (action === 'preview') return download(file,data);
    const path = $('path').value;
    if (['new','upload','rename'].includes(action) && !validPath(path)) return inform(errors.invalid_path,true);
    operate(async op => {
      let route, body;
      if (action === 'new' || action === 'edit') {
        const target = action === 'new' ? path : file.path;
        const encoded = encodedText();
        if (encoded.length>65536) return inform('The text editor supports up to 64 KiB. Upload a file for larger changes.',true);
        if (action === 'new') {
          if (listing.files.some(item=>item.path===target)) return inform(errors.exists,true);
        } else {
          const latest = await post('/get',{chat,path:target},op);
          if (operation !== op) return;
          if (latest.data !== encode(data)) return inform(errors.conflict,true);
        }
        route = '/put'; body = {chat,path:target,data:encode(encoded)};
      } else if (action === 'upload') {
        const encoded = encode(await file.arrayBuffer());
        if (operation !== op) return;
        route = '/put'; body = {chat,path,data:encoded};
      } else if (action === 'rename') {
        route = '/rename'; body = {chat,path:file.path,to:path};
      } else if (action === 'delete') {
        route = '/remove'; body = {chat,path:file.path};
      } else if (action === 'destroy' && !connected) {
        route = '/delete'; body = {chat};
      } else return;
      const reply = await post(route,body,op);
      if (operation === op) {
        latestPatch = null;
        changes = new Set(route === '/rename' ? [body.path,body.to] : body.path ? [body.path] : []);
        render(reply);
      }
    });
  });

  function validPath(path) {
    if (typeof path !== 'string' || /[\\\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(path) || encoder.encode(path).length>240) return false;
    const parts = path.split('/');
    return parts.length <= 16 && parts.every(p => p && p !== '.' && p !== '..');
  }
  function validTool(name,args) {
    if (!args || typeof args !== 'object' || Array.isArray(args)) return false;
    const count = Object.keys(args).length;
    if (name === 'list_files') return count === 0;
    if (name === 'read_file') return count === 1 && validPath(args.path);
    if (name === 'edit_file') {
      return count === 3 && validPath(args.path) && [args.old_text,args.new_text].every(t =>
        typeof t === 'string' && t.length <= 131072 && Array.from(t).length <= 65536 &&
        !/[\p{Cc}\p{Cf}\p{Cs}]/u.test(t.replace(/[\t\r\n]/g,''))) && !!args.old_text.trim();
    }
    const text = name === 'write_file' ? args.content : args.command;
    // An approval must show all of the request. Decline hidden control characters.
    if (typeof text !== 'string' || /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u.test(text.replace(/[\t\n]/g,''))) return false;
    if (name === 'write_file') return count === 2 && validPath(args.path) && text.length <= 262144;
    return name === 'run_command' && count === 1 && !!text.trim() && encoder.encode(text).length <= 16384;
  }
  function buttonLabel() {
    const verb = {list_files:'List', read_file:'Read', edit_file:'Edit', run_command:'Run', write_file:'Write'}[current?.name];
    if (verb) $('approve').textContent = verb + (current.allowMore && $('allow-run').checked ? ' and allow' : ' once');
  }
  $('allow-run').onchange = buttonLabel;
  let latestPatch;
  async function preparePatch(job) {
    const {path,old_text,new_text,content} = job.args;
    let original='';
    const entry = listing?.files.find(file => file.path === path);
    if (entry) {
      if (entry.size > 512*1024) return null;
      const prior = await post('/get',{chat,path},job.control);
      if (current !== job) return null;
      original = new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(decode(prior.data));
      if (original.includes('\0')) return null;
    }
    let updated=content;
    if (job.name === 'edit_file') {
      const offset=original.indexOf(old_text);
      if (offset<0 || original.indexOf(old_text,offset+1)>=0) return null;
      updated = original.slice(0,offset)+new_text+original.slice(offset+old_text.length);
    }
    return WorkspaceDiff.compare(path,original,updated);
  }
  function review(job) {
    const run = job.name === 'run_command';
    const editing = job.name === 'edit_file';
    const list = job.name === 'list_files';
    const read = job.name === 'read_file';
    job.waiting = true;
    $('approve').disabled = false;
    show('approval');
    $('action-icon').setAttribute('href',run ? '#terminal' : '#file');
    $('action-title').textContent = {
      run_command:'Run this command?', edit_file:'Edit this file?', write_file:'Write this file?',
      list_files:'List project files?', read_file:'Read this file?'
    }[job.name];
    $('action-location').textContent = (run || list) ? '/workspace' : '/workspace/' + job.args.path;
    $('blocks').hidden = true;
    $('proposed').hidden = false;
    $('proposed').textContent = list ? 'List file names and sizes in /workspace'
      : read ? 'Read /workspace/' + job.args.path
      : run ? job.args.command : editing ? 'Before\n' + job.args.old_text + '\n\nAfter\n' + job.args.new_text : job.args.content;
    $('proposed').scrollTop=0;
    if (editing || job.name==='write_file') {
      $('approve').disabled = true;
      preparePatch(job).then(patch => {
        if (!patch || !job.waiting || current !== job) return;
        job.patch=patch;
        WorkspaceDiff.render($('blocks'),patch);
        $('blocks').hidden = false;
        $('blocks').scrollTop=0;
        $('proposed').hidden=true;
      }).catch(()=>{}).finally(()=>{
        if (job.waiting && current===job) $('approve').disabled=false;
      });
    }
    $('impact').textContent = list ? 'Qwen will receive the file names and sizes in this project.'
      : read ? 'Qwen will receive the text in this file, up to 64,000 characters.'
      : run
      ? 'Runs in this project’s sandbox. A successful command can change or delete files. Only exit code 0 saves changes.'
      : editing ? 'Replace one matching block in this file. If the original text is missing or appears more than once, the edit will stop.'
      : 'Qwen will save ' + bytes(encoder.encode(job.args.content).length) + ' in this project, replacing the file if it exists.';
    $('trust').hidden = $('trust-note').hidden = !job.allowMore;
    $('allow-run').disabled = !job.allowMore;
    $('allow-run').checked = false;
    buttonLabel();
    say('approval', job.ids);
  }
  function dismiss() {
    if (!current?.waiting) return;
    current.waiting = false;
    $('blocks').replaceChildren();
    $('proposed').textContent = $('action-location').textContent = '';
    $('allow-run').checked = false;
    show(edit ? 'editor' : 'manager');
    say('dismiss', current.ids);
  }
  function cancelTool() {
    permittedRun = null;
    if (current) {
      current.control.abort();
      dismiss();
      current = null;
    }
    permissions();
  }
  function finish(job,result) {
    if (current !== job) return;
    dismiss();
    current = null;
    permissions();
    say('result', {...job.ids,result});
  }
  async function execute(job) {
    if (current !== job || !connected || job.ids.chat !== chat) return;
    dismiss();
    inform(job.name==='run_command' ? 'Running in the project sandbox…' : 'Accessing project files…');
    try {
      const spec = {chat,name:job.name,args:job.args,grant:capability};
      if (job.needsApproval) {
        const auth = await post('/authorize',spec,job.control);
        if (current !== job || !connected || capability !== spec.grant) return;
        if (typeof auth.approval !== 'string' || !auth.approval) throw new Error('approval_required');
        spec.approval = auth.approval;
      }
      const reply = await post('/tool',spec,job.control);
      if (current !== job) return;
      inform();
      if (job.writes && Array.isArray(reply.changed) && reply.changed.length) {
        latestPatch = job.patch;
        changes = new Set(reply.changed.filter(validPath));
        try {
          await refreshAfterTool(job);
        } catch {
          if (current !== job) return;
          inform('Change saved. Refresh to see the latest files.',true);
        }
      }
      const {output, exit_code, truncated, changed, rolled_back} = reply;
      const patch = job.patch && changed?.length && JSON.stringify(job.patch).length < 48000 ? job.patch : undefined;
      finish(job,{output,exit_code,truncated,changed,rolled_back,patch});
    } catch (err) {
      if (current !== job) return;
      finish(job,{error:err.message});
      if (err.message==='unauthorized') signOut();
      else if (err.message==='expired') grant(false);
      inform(errors[err.message] || 'Workspace tool failed.',true);
    }
  }
  on('deny', () => {
    if (current?.waiting) finish(current,{error:'denied'});
  });
  on('approve', () => {
    if (!current?.waiting) return;
    if (current.allowMore && policy === 'changes' && $('allow-run').checked) {
      permittedRun = current.ids.run;
      permissions();
    }
    execute(current);
  });

  function receiveTool(message) {
    const {chat:owner,id,run,name,args} = message;
    if (typeof id !== 'string' || !id || id.length>512 || typeof run !== 'string' || !run || run.length>512) return;
    const ids = {chat:owner,id,run};
    const fail = error => say('result', {...ids,result:{error}});
    if (!chat || chat !== owner || !connected || !token) return fail('disconnected');
    if (current || queued) return fail('busy');
    if (!validTool(name,args)) return fail('invalid_arguments');
    // Serialize behind any foreground file operation. A pending read of the
    // preview or a folder refresh must never turn into a spurious tool error.
    if (operation) {
      queued = message;
      return;
    }
    const writes = ['run_command','write_file','edit_file'].includes(name);
    if (policy === 'read' && writes) return fail('denied');
    if (writes && panel === 'editor' && edit?.action !== 'preview') {
      if (edit?.action === 'edit' && $('contents').value === edit.original) {
        preview(edit.file,edit.data);
      } else {
        permittedRun = null;
        inform('Qwen paused. Save or discard the unfinished change before retrying.',true);
        permissions();
        return fail('unsaved_changes');
      }
    }
    const key = JSON.stringify([run,id]);
    if (seen.has(key)) return fail('duplicate');
    seen.add(key);
    if (permittedRun !== run) permittedRun = null;
    const needsApproval = policy === 'ask' || writes;
    const allowMore = policy === 'changes' && writes;
    const job = current = {ids,name,args,writes,needsApproval,allowMore,control:new AbortController(),waiting:false};
    permissions();
    if (needsApproval && !(allowMore && permittedRun === run)) review(job);
    else execute(job);
  }

  // OpenCode is only a planner. Agent calls go back to the parent as data.
  // Running any proposed action still requires a separate tool message and
  // the same grants and approvals used by the built-in engine.
  function cancelAgent() {
    pendingStep?.abort();
    pendingStep = null;
    const run = agentRun;
    agentRun = null;
    if (!run || !capability || !token || !chat) return;
    fetch('/agent', {
      method:'POST', mode:'cors', credentials:'omit', cache:'no-store',
      referrerPolicy:'no-referrer', redirect:'error', keepalive:true,
      headers:{'Content-Type':'application/json', Authorization:'Bearer '+token},
      body:JSON.stringify({chat,grant:capability,run,action:'cancel'})
    }).catch(() => {});
  }

  function publicStep(data) {
    // Explicitly project the response schema, never forward server metadata.
    if (data.waiting === true) return {waiting:true};
    if (data.cancelled === true) return {cancelled:true};
    if (typeof data.answer === 'string') return {answer:data.answer};
    const call = data.call;
    if (call && typeof call.id === 'string' && call.id && validTool(call.name,call.args)) {
      return {call:{id:call.id,name:call.name,args:call.args}};
    }
    throw new Error('invalid_step');
  }

  async function receiveAgent(message) {
    const {chat:owner,run,id,action} = message;
    if (!chat || owner !== chat || ![run,id].every(x=>typeof x==='string' && x && x.length<=512)) return;
    const respond = step => say('step',{chat:owner,run,id,step});
    if (!connected || !token || !capability) return respond({error:'disconnected'});
    if (engine !== 'opencode') return respond({error:'denied'});
    if (!['start','poll','reply','cancel'].includes(action)) return respond({error:'invalid_arguments'});
    if (action === 'cancel') {
      if (agentRun === run) {
        pendingStep?.abort();
        pendingStep = null;
        agentRun = null;
      }
      if (queued?.run === run) queued = null;
      if (current?.ids.run === run) cancelTool();
      if (permittedRun === run) permittedRun = null;
      permissions();
    } else {
      if (pendingStep || (agentRun && (agentRun !== run || action === 'start'))) return respond({error:'busy'});
      if (action !== 'start' && agentRun !== run) return respond({error:'expired'});
      agentRun = run;
    }
    const request = {chat,grant:capability,run,action};
    for (const field of ['prompt','effort','call','result']) {
      if (message[field] !== undefined) request[field] = message[field];
    }
    const op = new AbortController();
    if (action !== 'cancel') pendingStep = op;
    try {
      const data = await post('/agent',request,op);
      if (op.signal.aborted || owner !== chat || request.grant !== capability) return;
      const step = publicStep(data);
      const encoded = JSON.stringify(step);
      if (encoded.includes(capability) || encoded.includes(token)) throw new Error('invalid_step');
      if (agentRun === run && (step.cancelled || typeof step.answer === 'string')) {
        agentRun = null;
        permittedRun = null;
        permissions();
      }
      respond(step);
    } catch (error) {
      if (op.signal.aborted || owner !== chat || request.grant !== capability) return;
      if (agentRun === run && action !== 'cancel') cancelAgent();
      respond({error:error.message});
      if (error.message === 'unauthorized') signOut();
      else if (error.message === 'expired') grant(false);
    } finally {
      if (pendingStep === op) pendingStep = null;
    }
  }

  // Private models share the workspace login, but never use a project grant
  // or send prompts, answers or job identifiers to the containing chat.
  const studio = {
    model: null, requested: null, checking: null, status: null, job: null, review: false,
    handoffUntil: 0, figure: false, options: null, opening: null,
    draft: {mistral:'', image:'', moss:''}, history: [], imageUrl: '',
    config: null, preferences: {}
  };
  const studioNames = {mistral:'Mistral 5 Nano', image:'Qwen-Image Omni', moss:'MOSS Image Uncensored Q8'};
  const imageModels = ['image','moss'];
  const isImage = model => imageModels.includes(model);
  // An incoming draft can precede sign-in and the authenticated options fetch.
  // Bound the pending message here, then enforce the chosen engine's own limit.
  const imageHandoffLimit = 16 * 1024;
  const studioReady = () => say('ready',{models:imageModels,imageHandoffLimit});
  const studioErrors = {
    busy: 'GPU busy. Refresh the status before starting another request.',
    expired: 'This job has expired. No new request was sent.',
    adapter_unavailable: 'Model runner unavailable. Check the workspace launcher and refresh status.',
    model_unavailable: 'Model unavailable. Check the workspace launcher and refresh status.',
    bad_response: 'No usable result returned. Check model status before trying again.',
    invalid_request: 'The model could not accept this prompt. Try a shorter one.',
    offline: 'Connection interrupted. Check the SSH window.',
    timeout: 'The model service did not respond in time.'
  };
  function studioNotice(text,state = '') {
    $('studio-status').textContent = text;
    $('studio-status').dataset.state = state;
  }
  // Loaded only when an authenticated user opens the image composer. A
  // late response cannot navigate a new chat or restore a discarded draft.
  function validConfig(o) {
    const number = n => Number.isSafeInteger(n) && n>0;
    return o?.aspects && Object.hasOwn(o.aspects,'1:1') && Object.hasOwn(o.aspects,o.figureAspect) &&
      Object.entries(o.aspects).every(([id,dimensions]) => /^\d+:\d+$/.test(id) &&
        Array.isArray(dimensions) && dimensions.length===2 && dimensions.every(number)) &&
      number(o.minSteps) && number(o.maxSteps) && Array.isArray(o.steps) &&
      o.steps.every(n => number(n) && n >= o.minSteps && n <= o.maxSteps) && o.steps.includes(o.defaultSteps) &&
      number(o.maxSeed) && number(o.maxPromptBytes);
  }
  async function openImage(model,prompt,params) {
    const control = studio.opening = new AbortController();
    inform('Loading image options…');
    try {
      const response = await fetch('/image-options.json',{
        credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',redirect:'error',
        signal:AbortSignal.any([control.signal, AbortSignal.timeout(10000)])
      });
      const config = await response.json();
      if (studio.opening !== control || !token) return;
      if (!response.ok || !validConfig(config)) throw new Error();
      studio.config = config;
      studio.opening = null;
      inform();
      openModel(model,prompt,params);
    } catch {
      if (studio.opening === control) inform(studioNames[model]+' options unavailable. Check the workspace connection and retry.',true);
    } finally {
      if (studio.opening === control) studio.opening = null;
    }
  }
  function defaults(figure) {
    return {aspect:figure ? studio.options.figureAspect : '1:1',steps:studio.options.defaultSteps,seed:null};
  }
  function validParams(p, o = studio.options) {
    return o && p && typeof p === 'object' && !Array.isArray(p) && Object.keys(p).length===3 &&
      typeof p.aspect === 'string' && Object.hasOwn(o.aspects,p.aspect) &&
      Number.isSafeInteger(p.steps) && p.steps >= o.minSteps && p.steps <= o.maxSteps &&
      (p.seed === null || (Number.isSafeInteger(p.seed) && p.seed>=0 && p.seed<=o.maxSeed));
  }
  function setParams(p) {
    $('studio-aspect').value = p.aspect;
    $('studio-steps').value = String(p.steps);
    $('studio-seed').value = p.seed ?? '';
  }
  // Keep prompts, even partially typed seeds, separate for each image engine.
  // Never carry a previous engine's rendered image into the new view.
  function saveDraft() {
    const model = studio.model;
    if (!model) return;
    studio.draft[model] = $('studio-prompt').value;
    if (isImage(model)) {
      studio.preferences[model] = {
        aspect: $('studio-aspect').value, steps: $('studio-steps').value, seed: $('studio-seed').value,
        figure: studio.figure, expanded: $('image-options').open
      };
    }
  }
  function configureImage(options, figureParams) {
    studio.options = options;
    $('studio-aspect').replaceChildren(...Object.keys(options.aspects).map(key => new Option(key,key)));
    const names = {20:'Draft',30:'Standard',40:'Detailed'};
    $('step-presets').replaceChildren(...options.steps.map(n => new Option(names[n] || 'Steps',String(n))));
    $('studio-steps').placeholder = options.minSteps+'–'+options.maxSteps;
    $('studio-steps').title = 'Type a whole number from '+options.minSteps+' to '+options.maxSteps;
    const saved = studio.preferences[studio.model];
    setParams(figureParams || saved || defaults(false));
    studio.figure = !!figureParams || !!saved?.figure;
    $('image-options').open = !!figureParams || (saved?.expanded ?? true);
  }
  function readImageFields() {
    const raw = $('studio-seed').value.trim();
    const count = $('studio-steps').value.trim();
    return {
      aspect:$('studio-aspect').value, steps:/^[0-9]+$/.test(count) ? Number(count) : NaN,
      seed:raw ? (/^[0-9]+$/.test(raw) ? Number(raw) : NaN) : null
    };
  }
  function imageParams() {
    const params = readImageFields();
    return validParams(params) ? params : null;
  }
  function describeParams(params) {
    const [w,h] = studio.options.aspects[params.aspect];
    return w+' × '+h+' · '+params.steps+' steps · Seed '+(params.seed ?? 'auto');
  }
  function syncImageSettings(image,busy) {
    $('image-options').hidden = !image;
    for (const id of ['studio-aspect','studio-steps','studio-seed']) $(id).disabled = busy;
    if (!image) return true;
    const params = readImageFields();
    const {minSteps,maxSteps,maxSeed} = studio.options;
    const stepsOK = Number.isSafeInteger(params.steps) && params.steps >= minSteps && params.steps <= maxSteps;
    const seedOK = params.seed === null || (Number.isSafeInteger(params.seed) && params.seed >= 0 && params.seed <= maxSeed);
    $('studio-steps').setAttribute('aria-invalid',String(!stepsOK));
    $('steps-error').hidden = stepsOK;
    $('steps-error').textContent = stepsOK ? '' : 'Steps must be a whole number from '+minSteps+' to '+maxSteps+'.';
    $('studio-seed').setAttribute('aria-invalid',String(!seedOK));
    $('seed-error').hidden = seedOK;
    $('seed-error').textContent = seedOK ? '' : 'Use a whole number from 0 to '+maxSeed+' or leave Seed blank.';
    const valid = validParams(params);
    $('image-summary').textContent = valid ? describeParams(params) : 'Check the settings below';
    return valid;
  }
  for (const id of ['studio-aspect','studio-steps','studio-seed']) {
    $(id).addEventListener('input', studioControls);
    $(id).addEventListener('change', studioControls);
  }
  function updatePromptSize(image) {
    const field = $('studio-prompt');
    const counter = $('prompt-size');
    const size = encoder.encode(field.value).length;
    const limit = image ? studio.options.maxPromptBytes : 64 * 1024;
    const over = size - limit;
    counter.textContent = over > 0
      ? over.toLocaleString() + (over === 1 ? ' byte' : ' bytes') + ' over ' + limit/1024 + ' KiB'
      : image ? size.toLocaleString() + ' / ' + limit.toLocaleString() + ' bytes' : '';
    counter.classList.toggle('over', over > 0);
    field.setAttribute('aria-invalid', String(over > 0));
    return over <= 0;
  }
  function studioControls() {
    const image = isImage(studio.model);
    const busy = !!studio.job;
    const review = studio.review;
    const allowed = studio.status?.models?.[studio.model]?.ready === true && !studio.status?.busy;
    $('tab-files').disabled = busy;
    $('studio-prompt').disabled = $('studio-effort').disabled = busy || review;
    const withinLimit = updatePromptSize(image);
    const valid = syncImageSettings(image,busy || review) && withinLimit;
    $('figure-note').hidden = !image || !studio.figure;
    $('studio-privacy').textContent = image ? 'Save PNG before switching views. Images are not stored on the server.'
      : 'No project tools. Clears on chat switch or sign out.';
    $('studio-send').hidden = busy || review;
    $('studio-send').disabled = busy || review || !allowed || !valid || !$('studio-prompt').value.trim();
    $('studio-refresh').disabled = busy || review || !!studio.checking;
    $('studio-clear').disabled = busy;
    $('studio-cancel').hidden = !busy;
    $('studio-consent').classList.toggle('review',review);
    $('studio-decision').hidden = !review;
    $('studio-confirm').disabled = !review || busy || !allowed || !valid;
    $('model-moss').disabled = $('model-image').disabled = $('model-mistral').disabled = busy || review;
    $('selected-model').hidden = !review;
    $('selected-model').textContent = review ? studioNames[studio.model] : '';
    $('studio-empty').hidden = image ? !!studio.imageUrl : !!studio.history.length;
    $('studio-figure').hidden = !image || !studio.imageUrl;
    $('studio-text').hidden = image;
    $('studio-effort-label').hidden = $('studio-effort').hidden = image;
  }
  function revokeImage() {
    $('studio-image').removeAttribute('src');
    $('image-result').hidden = true;
    $('image-result').textContent = '';
    if (studio.imageUrl) URL.revokeObjectURL(studio.imageUrl);
    studio.imageUrl = $('studio-caption').textContent = '';
  }
  function queueCancel(id,bearer) {
    if (!id || !bearer) return;
    fetch('/studio/cancel',{
      method:'POST',mode:'cors',credentials:'omit',cache:'no-store',referrerPolicy:'no-referrer',
      redirect:'error',keepalive:true,
      headers:{'Content-Type':'application/json', Authorization:'Bearer '+bearer},
      body:JSON.stringify({id})
    }).catch(()=>{});
  }
  function stopStudio() {
    const job = studio.job;
    if (!job) return;
    studio.job = null;
    clearTimeout(job.timer);
    // Let a pending start return its id, then cancel it using its original bearer.
    if (job.id) {
      job.controller.abort();
      queueCancel(job.id,job.bearer);
    }
    studio.status = null;
    studioNotice('Stop requested. Refresh status before starting another job.');
    studioControls();
  }
  function clearStudio() {
    stopStudio();
    studio.opening?.abort();
    studio.opening = null;
    studio.checking?.abort();
    studio.model = studio.requested = studio.checking = studio.status = null;
    studio.review = false;
    studio.history = [];
    studio.draft = {mistral:'', image:'', moss:''};
    studio.preferences = {};
    studio.config = null;
    $('selected-model').hidden = true;
    $('selected-model').textContent = '';
    $('studio-prompt').value = '';
    $('prompt-size').textContent = '';
    studio.handoffUntil = 0;
    studio.figure = false;
    if (studio.options) setParams(defaults(false));
    studio.options = null;
    $('image-summary').textContent = '';
    $('figure-note').hidden = true;
    $('studio-effort').value = 'high';
    $('studio-text').replaceChildren();
    revokeImage();
    studioNotice('');
    studioTabs(false);
  }
  function studioTabs(open) {
    $('manager').classList.toggle('in-studio',open);
    $('manager-title').textContent = open ? 'Private models' : 'Project files';
    $('manager-symbol').setAttribute('href',open ? '#modelsIcon' : '#folder');
    $('studio').hidden = !open;
    $('tab-files').setAttribute('aria-pressed',String(!open));
    $('tab-models').setAttribute('aria-pressed',String(open));
  }
  function studioError(err) {
    if (err.message === 'unauthorized') {
      signOut();
      inform(errors.unauthorized,true);
      return;
    }
    studio.status = null;
    studioNotice(studioErrors[err.message] || 'Request failed. Refresh status to check availability.','error');
    studioControls();
  }
  async function checkStudio() {
    if (!studio.model || !token || studio.checking || studio.job || studio.review) return;
    const op = studio.checking = new AbortController();
    studio.status = null;
    studioNotice('Checking model availability…');
    studioControls();
    try {
      const status = await post('/studio/status',{},op);
      if (studio.checking !== op) return;
      studio.status = status;
      const model = status.models?.[studio.model];
      if (status.busy) studioNotice(studioErrors.busy);
      else if (model?.ready !== true) {
        const reason = typeof model?.detail === 'string' ? model.detail.trim() : '';
        studioNotice(studioNames[studio.model] + ' unavailable. ' +
          (reason || 'Check the workspace launcher, then refresh status.'),'error');
      }
      else studioNotice('Ready · Private session','ready');
    } catch (err) {
      if (studio.checking === op) studioError(err);
    } finally {
      if (studio.checking === op) {
        studio.checking = null;
        studioControls();
      }
    }
  }
  function openModel(model, prompt, params) {
    if (typeof model !== 'string' || !Object.hasOwn(studioNames,model)) return;
    const figure = prompt !== undefined;
    if (studio.review || studio.job) {
      if (figure) inform('Finish the current model request before opening a figure draft.',true);
      return;
    }
    if (figure) {
      const draft = studio.model === model ? $('studio-prompt').value : studio.draft[model];
      if (draft || studio.requested?.prompt || studio.opening) {
        inform('Kept your existing image draft. Clear it before handing off another figure.',true);
        return;
      }
    }
    if (!token) {
      if (figure || studio.requested?.model !== model) studio.requested = {chat,model,prompt,params};
      return;
    }
    if (current || operation || queued || agentRun || pendingStep || permittedRun ||
        panel === 'editor' || panel === 'approval') {
      inform('Finish the current project action or close the editor before switching to Models.',true);
      return;
    }
    studio.opening?.abort();
    studio.opening = null;
    const image = isImage(model);
    const options = model === 'moss' ? studio.config?.moss : studio.config;
    if (image) {
      if (!studio.config) {
        if (panel === 'locked') show('manager');
        return openImage(model,prompt,params);
      }
      if (!validConfig(options)) {
        studio.config = null;
        inform(studioNames[model] + ' settings unavailable. Restart the workspace helper and retry.',true);
        return;
      }
      if (figure && (encoder.encode(prompt).length>options.maxPromptBytes ||
          (params !== undefined && !validParams(params,options)))) {
        inform('The figure settings are invalid. Request a new draft.',true);
        return;
      }
    }
    if (connected) grant(false);
    studio.checking?.abort();
    studio.checking = null;
    studio.requested = null;
    saveDraft();
    if (model !== studio.model) revokeImage();
    studio.model = model;
    studio.review = false;
    show('manager');
    studioTabs(true);
    for (const key of Object.keys(studioNames)) $('model-'+key).setAttribute('aria-pressed',String(key===model));
    $('studio-name').textContent = studioNames[model];
    $('studio-symbol').setAttribute('href', model === 'moss' ? '#mossIcon' : image ? '#imageIcon' : '#chatIcon');
    $('studio-description').textContent = image
      ? 'Describe an image and save the generated PNG locally.'
      : 'Spellbreaker · Ask a question with up to eight recent turns for context.';
    $('studio-prompt').placeholder = image ? 'Describe an image…' : 'Message Mistral…';
    if (image) {
      studio.options = options;
      if (figure) studio.draft[model] = prompt;
      configureImage(options,figure ? params ?? defaults(true) : null);
    }
    $('studio-prompt').value = studio.draft[model];
    $('studio-send').textContent = image ? 'Generate' : 'Send';
    checkStudio();
    if (figure) {
      const input = $('studio-prompt');
      input.setSelectionRange(0,0);
      input.scrollTop = 0;
      input.focus({preventScroll:true});
    }
  }
  function recentMessages(prompt) {
    const next = [{role:'user',content:prompt}];
    let size = encoder.encode(prompt).length;
    for (let i = studio.history.length-2; i >= 0; i -= 2) {
      const question = studio.history[i], answer = studio.history[i+1];
      size += encoder.encode(question.content).length + encoder.encode(answer.content).length;
      if (size > 65536) break;
      next.unshift(question,answer);
    }
    return next;
  }
  function displayAnswer(prompt,text) {
    if (typeof text !== 'string' || !text.trim() || encoder.encode(text).length>256*1024) throw new Error('bad_response');
    studio.history.push({role:'user',content:prompt},{role:'assistant',content:text});
    studio.history = studio.history.slice(-16);
    const rows = studio.history.map(message => {
      const el = document.createElement('article');
      el.className = message.role;
      el.setAttribute('aria-label',message.role === 'user' ? 'You' : studioNames.mistral);
      el.textContent = message.content;
      return el;
    });
    $('studio-text').replaceChildren(...rows);
  }
  function displayImage(prompt,encoded) {
    if (typeof encoded !== 'string' || encoded.length>16*MiB) throw new Error('bad_response');
    const png = decode(encoded);
    if (![137,80,78,71,13,10,26,10].every((byte,i)=>png[i]===byte)) throw new Error('bad_response');
    revokeImage();
    studio.imageUrl = URL.createObjectURL(new Blob([png],{type:'image/png'}));
    $('studio-image').src = studio.imageUrl;
    $('studio-caption').textContent = prompt;
  }
  function queuePoll(job,delay) {
    job.timer = setTimeout(async () => {
      if (studio.job !== job) return;
      try {
        const step = await post('/studio/poll',{id:job.id},job.controller);
        if (studio.job !== job) return;
        if (['queued','running'].includes(step.state)) {
          studioNotice(step.detail || (step.state === 'queued' ? 'Queued…' : 'Generating…'),'running');
          queuePoll(job,2000);
          return;
        }
        if (step.state === 'done') {
          job.id = null;
          if (isImage(job.model)) {
            displayImage(job.prompt,step.png);
            studio.figure = false;
            const detail = typeof step.detail === 'string' && step.detail.trim() ? step.detail.trim() : '';
            $('image-result').textContent = detail;
            $('image-result').hidden = !detail;
            $('image-options').open = false;
            setParams(defaults(false));
          }
          else displayAnswer(job.prompt,step.text);
          $('studio-prompt').value = studio.draft[job.model] = '';
          studioNotice('Complete · Private session','ready');
        } else if (step.state === 'cancelled') studioNotice('Stopped.');
        else {
          studio.status = null;
          studioNotice(step.detail || 'Generation failed. Refresh status before trying again.','error');
        }
        studio.job = null;
        studioControls();
        if (step.state === 'done') {
          const output = $('studio-output');
          output.scrollTop = isImage(job.model) ? 0 : output.scrollHeight;
          $('studio-prompt').focus({preventScroll:true});
        }
      } catch (err) {
        if (studio.job !== job) return;
        if (err.message === 'expired') studio.job = null;
        else stopStudio();
        studioError(err);
      }
    },delay);
  }
  function reviewPrompt() {
    if (!studio.model || studio.review || studio.job || $('studio-send').disabled) return;
    const text = $('studio-prompt').value;
    if (!text.trim() || /[\0\p{Cs}]/u.test(text)) {
      studioNotice('Enter a valid text prompt.','error');
      return;
    }
    const image = isImage(studio.model);
    if (!updatePromptSize(image)) return;
    if (image) $('image-options').open = false;
    studio.review = true;
    studioControls();
    $('studio-back').focus();
  }
  async function startStudio() {
    if (!studio.model || !token || connected || current || agentRun || studio.job || !studio.review || $('studio-confirm').disabled) return;
    const prompt = $('studio-prompt').value;
    const model = studio.model;
    if (studio.status?.models?.[model]?.ready !== true || studio.status?.busy) return;
    const request = isImage(model) ? {model,prompt}
      : {model,messages:recentMessages(prompt),effort:$('studio-effort').value};
    if (isImage(model)) {
      const params = imageParams();
      if (!params || !prompt.trim() || encoder.encode(prompt).length>studio.options.maxPromptBytes) return;
      request.aspect = params.aspect;
      request.steps = params.steps;
      if (params.seed !== null) request.seed = params.seed;
    }
    const job = studio.job = {model,prompt,bearer:token,controller:new AbortController()};
    studio.review = false;
    studioNotice('Starting…','running');
    studioControls();
    try {
      const data = await post('/studio/start',request,job.controller);
      if (!data.id || typeof data.id !== 'string') throw new Error('bad_response');
      if (studio.job !== job) return queueCancel(data.id,job.bearer);
      job.id = data.id;
      queuePoll(job,1000);
    } catch (err) {
      if (studio.job !== job) return;
      studio.job = null;
      studioError(err);
    }
  }
  on('tab-models', () => openModel(studio.model || 'mistral'));
  on('tab-files', () => {
    if (studio.opening) {
      studio.opening.abort();
      studio.opening = null;
      inform();
      return refresh();
    }
    if (studio.job || !studio.model) return;
    saveDraft();
    revokeImage();
    studio.checking?.abort();
    studio.checking = studio.model = null;
    studio.review = false;
    studioTabs(false);
    refresh();
  });
  on('model-mistral', () => openModel('mistral'));
  on('model-image', () => openModel('image'));
  on('model-moss', () => openModel('moss'));
  on('studio-refresh', checkStudio);
  on('studio-send', reviewPrompt);
  on('studio-confirm', startStudio);
  on('studio-cancel', stopStudio);
  on('studio-back', () => {
    studio.review = false;
    if (isImage(studio.model)) $('image-options').open = true;
    studioControls();
    $('studio-prompt').focus();
  });
  on('studio-clear', () => {
    if (!studio.model || studio.job) return;
    if (isImage(studio.model)) {
      revokeImage();
      studio.figure = false;
      setParams(defaults(false));
      $('image-options').open = true;
    }
    else {
      studio.history = [];
      $('studio-text').replaceChildren();
    }
    $('studio-prompt').value = studio.draft[studio.model] = '';
    studio.review = false;
    studioControls();
  });
  on('save-image', () => {
    if (!studio.imageUrl) return;
    const a = document.createElement('a');
    a.href = studio.imageUrl;
    a.download = studio.model === 'moss' ? 'moss-image.png' : 'qwen-image.png';
    a.click();
  });
  $('studio-prompt').addEventListener('input', studioControls);
  $('studio-prompt').addEventListener('keydown',event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      if (!event.repeat) reviewPrompt();
    }
  });

  addEventListener('message', event => {
    if (parent === window || event.source !== parent || event.origin !== ORIGIN || event.data?.type !== TYPE) return;
    const m = event.data;
    switch (m.event) {
      case 'select':
        if (m.chat !== null && (typeof m.chat !== 'string' || !UUID.test(m.chat))) return;
        // A slow script load must never allow the browser's native form
        // submission or let a late initial selection erase a typed passcode.
        $('code').disabled = false;
        if (chat !== m.chat) {
          clear();
          chat = m.chat;
          $('chat-label').textContent = chat ? 'Chat ' + chat.slice(0,8) + ' · Private SSH' : 'Private SSH';
          show(token ? 'manager' : 'locked');
          if (token) refresh();
        }
        permissions();
        reportState();
        break;
      case 'studio':
        if (typeof m.chat !== 'string' || m.chat !== chat || !UUID.test(m.chat) ||
            typeof m.model !== 'string' || !Object.hasOwn(studioNames,m.model)) return;
        // A handoff follows an explicit parent 'show'. Consume that intent
        // once, including malformed requests. A new chat or sign-out clears it.
        const armed = performance.now() < studio.handoffUntil;
        studio.handoffUntil = 0;
        const draft = Object.hasOwn(m,'prompt');
        if (draft && (!armed || !isImage(m.model) || typeof m.prompt !== 'string' ||
            !m.prompt.trim() || m.prompt.length > imageHandoffLimit || /[\0\p{Cs}]/u.test(m.prompt) ||
            encoder.encode(m.prompt).length > imageHandoffLimit)) return;
        // Opening a new chat starts a listing refresh. A validated deep link
        // can supersede that read, but never a mutation, approval or editor.
        if (operation?.listing && !current && !queued) {
          operation.abort();
          operation = null;
          permissions();
        }
        if (Object.hasOwn(m,'params') && (!draft || !m.params || typeof m.params !== 'object' || Array.isArray(m.params))) return;
        openModel(m.model,draft ? m.prompt : undefined,m.params);
        break;
      case 'show':
        if (!chat || m.chat !== chat) return;
        studio.handoffUntil = performance.now() + 5000;
        if (token && panel === 'manager' && !studio.model) refresh();
        break;
      case 'tool':
        receiveTool(m);
        break;
      case 'agent':
        receiveAgent(m);
        break;
      case 'cancel':
      case 'end':
        if (m.chat !== chat) return;
        // A canceled tool can still receive an explicit denial in the next
        // planner turn. Only ending the response cancels the planner itself.
        if (m.event === 'end' && agentRun && agentRun === m.run) cancelAgent();
        if (queued?.run === m.run && (m.event === 'end' || queued.id === m.id)) queued = null;
        if (permittedRun === m.run) permittedRun = null;
        if (current && current.ids.run === m.run && (m.event === 'end' || current.ids.id === m.id)) {
          cancelTool();
          inform('Action canceled.');
        }
        permissions();
        break;
    }
  });
  window.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || event.isComposing) return;
    event.preventDefault();
    if (studio.review) $('studio-back').click();
    else if (panel === 'approval') $('deny').click();
    else if (panel === 'editor') $('back').click();
    else if (panel === 'manager') $('done').click();
    else $('close-login').click();
  });
  window.addEventListener('pagehide', signOut);
  window.addEventListener('pageshow', e => { if (e.persisted) studioReady(); });
  $('policy').value = 'ask';
  $('engine').value = 'native';
  studioReady();
})();
