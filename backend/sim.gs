// Section "Simulation service" of the Apps Script backend, as pasted at the end of Code.gs (the rest of the backend is not in this repository).
// doPost routes every action that starts with sim_ to sim_(req); login_ also returns sim: simAllowed_(username).

// ---------------------------------------------------------------------------
// Simulation service. A conversation is a JSON file in the Drive folder _sim. The page sends messages (sim_send)
// and polls (sim_get); the worker on the Mac mini claims a waiting conversation (sim_claim), runs one turn of the
// agent in the simulation folder and reports the reply with its figures (sim_report). The worker is recognised by
// the Script Property SIM_WORKER_SECRET. Accounts allowed: administrators and those listed in SIM_USERS (comma
// separated, * for all). A GPU request above the owner's limit waits (sim_approvals) for an administrator (sim_approve).
// ---------------------------------------------------------------------------
const SIM_MAX_TEXT = 8000;
const SIM_STALE_MS = 45 * 60 * 1000;      // a turn that never reported back

function sim_(req) {
  const a = req.action;
  if (a === 'sim_send') return simSend_(req);
  if (a === 'sim_get') return simGet_(req);
  if (a === 'sim_list') return simList_(req);
  if (a === 'sim_file') return simFileGet_(req);
  if (a === 'sim_admin') return simAdmin_(req);
  if (a === 'sim_approve') return simApprove_(req);
  if (a === 'sim_claim') return simClaim_(req);
  if (a === 'sim_progress') return simProgress_(req);
  if (a === 'sim_report') return simReport_(req);
  if (a === 'sim_gpu') return simGpu_(req);
  throw new Error('Unknown action');
}

function simFolder_(name) {
  const root = DriveApp.getFolderById(PROPS.getProperty('FOLDER_ID'));
  let it = root.getFoldersByName('_sim');
  const f = it.hasNext() ? it.next() : root.createFolder('_sim');
  if (!name) return f;
  it = f.getFoldersByName(name);
  return it.hasNext() ? it.next() : f.createFolder(name);
}

function simAllowed_(user) {
  if (ADMIN_USERS.indexOf(user) >= 0) return true;
  const list = String(PROPS.getProperty('SIM_USERS') || '').split(',').map(function (s) { return s.trim(); });
  return list.indexOf('*') >= 0 || list.indexOf(user) >= 0;
}

function simUser_(req) {
  const u = verifyToken_(req.token);
  if (!simAllowed_(u)) throw new Error('Simulation is not enabled for this account.');
  return u;
}

function simWorker_(req) {
  const s = String(PROPS.getProperty('SIM_WORKER_SECRET') || '');
  if (s.length < 32 || String(req.worker || '') !== s) throw new Error('Not allowed');
  // Every call of the worker shows that it is alive, also the progress reports during a long turn.
  CacheService.getScriptCache().put('sim_worker', String(Date.now()), 21600);
}

function simProp_(key) {
  try { const v = JSON.parse(PROPS.getProperty(key) || '[]'); return Array.isArray(v) ? v : []; } catch (e) { return []; }
}

function simLocked_(fn) {
  const lock = LockService.getScriptLock();
  lock.waitLock(25000);
  try { return fn(); } finally { lock.releaseLock(); }
}

function simFile_(id) {
  if (!/^[\w-]{36}$/.test(String(id))) throw new Error('Conversation not found');
  const it = simFolder_().getFilesByName(id + '.json');
  if (!it.hasNext()) throw new Error('Conversation not found');
  return it.next();
}

function simLoad_(file) { return JSON.parse(file.getBlob().getDataAsString()); }

/** The summary used by the list is kept in the file description, so that listing does not read every file. */
function simSave_(file, t) {
  t.updated = Date.now();
  file.setContent(JSON.stringify(t));
  file.setDescription(JSON.stringify({ u: t.username, t: t.title, s: t.state, at: t.updated, usd: t.usd || 0, b: t.base || '' }));
}

function simMine_(t, user) {
  if (t.username !== user && ADMIN_USERS.indexOf(user) < 0) throw new Error('Conversation not found');
}

function simWorkerSeen_() { return Number(CacheService.getScriptCache().get('sim_worker') || 0); }

function simView_(t) {
  return { id: t.id, username: t.username, title: t.title, state: t.state, updated: t.updated, usd: t.usd || 0, folder: t.folder || '', base: t.base || '',
           progress: t.state === 'running' ? (CacheService.getScriptCache().get('simp_' + t.id) || t.progress || 'Working') : (t.progress || ''),
           messages: t.messages, gpu: t.gpu || [] };
}

function simQueue_(id) {
  const q = simProp_('sim_queue');
  if (q.indexOf(id) < 0) { q.push(id); PROPS.setProperty('sim_queue', JSON.stringify(q)); }
}

/** The projects of the simulation library and their runs, as the worker reports them (names only). */
function simLibrarySave_(list) {
  const clean = list.slice(0, 20).map(function (p) {
    return { name: String((p && p.name) || '').slice(0, 80),
             runs: (p && Array.isArray(p.runs) ? p.runs : []).slice(0, 60).map(function (r) { return String(r).slice(0, 80); }) };
  }).filter(function (p) { return /^[^\/\\]+$/.test(p.name); });
  let s = JSON.stringify(clean);
  while (s.length > 8500 && clean.some(function (p) { return p.runs.length; })) {      // a Script Property holds 9 kB
    clean.forEach(function (p) { p.runs = p.runs.slice(0, Math.floor(p.runs.length / 2)); });
    s = JSON.stringify(clean);
  }
  if (s !== PROPS.getProperty('sim_library')) PROPS.setProperty('sim_library', s);
}

/** A starting point sent by the page: a project of the library or one of its runs; anything else is dropped. */
function simBase_(base) {
  const b = String(base || ''), lib = simProp_('sim_library');
  for (let i = 0; i < lib.length; i++) {
    if (b === lib[i].name) return b;
    for (let k = 0; k < lib[i].runs.length; k++) if (b === lib[i].name + '/runs/' + lib[i].runs[k]) return b;
  }
  return '';
}

function simSend_(req) {
  const user = simUser_(req);
  const text = String(req.text || '').trim();
  if (!text) throw new Error('The message is empty');
  if (text.length > SIM_MAX_TEXT) throw new Error('Message too long (limit ' + SIM_MAX_TEXT + ' characters)');
  const quota = getQuota_(user);
  if (quota.used >= quota.limit) throw new Error('Monthly quota used up. Contact the administrator.');
  return simLocked_(function () {
    let file, t;
    if (req.threadId) {
      file = simFile_(req.threadId); t = simLoad_(file); simMine_(t, user);
    } else {
      const id = Utilities.getUuid();
      t = { id: id, username: user, title: text.replace(/\s+/g, ' ').slice(0, 60), created: Date.now(), state: 'idle', sessionId: '',
            progress: '', inbox: [], messages: [], gpu: [], usd: 0, folder: '', base: simBase_(req.base) };
      file = simFolder_().createFile(id + '.json', '{}', MimeType.PLAIN_TEXT);
    }
    if (t.messages.length >= 400) throw new Error('This conversation is full. Start a new one.');
    t.messages.push({ role: 'user', text: text, at: Date.now(), by: user });
    t.inbox.push(text);
    if (t.state !== 'running') { t.state = 'pending'; t.progress = 'Queued'; simQueue_(t.id); }
    simSave_(file, t);
    return { ok: true, thread: simView_(t), worker: simWorkerSeen_() };
  });
}

function simGet_(req) {
  const user = simUser_(req);
  const file = simFile_(req.threadId);
  let t = simLoad_(file); simMine_(t, user);
  if (t.state === 'running' && Date.now() - (t.claimed || 0) > SIM_STALE_MS) {
    t = simLocked_(function () {
      const x = simLoad_(file);
      if (x.state !== 'running' || Date.now() - (x.claimed || 0) <= SIM_STALE_MS) return x;
      x.messages.push({ role: 'assistant', text: 'No reply arrived from the simulation computer for this turn. Files written so far are kept; send a message to continue.', at: Date.now(), error: true });
      x.progress = '';
      if (x.inbox.length) { x.state = 'pending'; x.progress = 'Queued'; simQueue_(x.id); } else x.state = 'idle';
      simSave_(file, x);
      return x;
    });
  }
  return { ok: true, thread: simView_(t), worker: simWorkerSeen_() };
}

function simList_(req) {
  const user = simUser_(req);
  const admin = ADMIN_USERS.indexOf(user) >= 0;
  const out = [];
  const it = simFolder_().getFiles();
  while (it.hasNext()) {
    const f = it.next();
    const name = f.getName();
    if (!/^[\w-]{36}\.json$/.test(name)) continue;
    let d = null;
    try { d = JSON.parse(f.getDescription() || 'null'); } catch (e) {}
    if (!d || (d.u !== user && !(admin && req.all))) continue;
    out.push({ id: name.slice(0, 36), username: d.u, title: d.t, state: d.s, updated: d.at, usd: d.usd || 0, base: d.b || '' });
  }
  out.sort(function (x, y) { return y.updated - x.updated; });
  return { ok: true, threads: out.slice(0, 200), worker: simWorkerSeen_(), admin: admin, library: simProp_('sim_library') };
}

/** One figure of a reply, as base64. Only files named in the conversation are served. */
function simFileGet_(req) {
  const user = simUser_(req);
  const t = simLoad_(simFile_(req.threadId)); simMine_(t, user);
  const id = String(req.id || '');
  const known = t.messages.some(function (m) { return (m.files || []).some(function (f) { return f.id === id; }); });
  if (!known) throw new Error('File not found');
  const blob = DriveApp.getFileById(id).getBlob();
  return { ok: true, data: Utilities.base64Encode(blob.getBytes()), type: blob.getContentType() };
}

// --- Worker ---

function simClaim_(req) {
  simWorker_(req);
  if (Array.isArray(req.library)) simLibrarySave_(req.library);
  const out = { ok: true, job: null, decisions: simProp_('sim_decisions') };
  if (!simProp_('sim_queue').length) return out;
  return simLocked_(function () {
    const q = simProp_('sim_queue');
    while (q.length && !out.job) {
      const id = q.shift();
      try {
        const file = simFile_(id), t = simLoad_(file);
        if (t.state !== 'pending' || !t.inbox.length) continue;
        out.job = { threadId: t.id, username: t.username, text: t.inbox.join('\n\n'), sessionId: t.sessionId || '', base: t.base || '' };
        t.inbox = []; t.state = 'running'; t.progress = 'Working'; t.claimed = Date.now();
        simSave_(file, t);
      } catch (e) {}
    }
    PROPS.setProperty('sim_queue', JSON.stringify(q));
    return out;
  });
}

function simProgress_(req) {
  simWorker_(req);
  if (/^[\w-]{36}$/.test(String(req.threadId))) CacheService.getScriptCache().put('simp_' + req.threadId, String(req.progress || '').slice(0, 120), 900);
  return { ok: true };
}

/** Requests waiting for the owner, of one conversation, replaced by what the worker reports; decisions it has applied are dropped. */
function simApprovals_(t, list, resolved) {
  const waiting = simProp_('sim_decisions').map(function (d) { return d.id; });
  let a = simProp_('sim_approvals').filter(function (x) { return x.threadId !== t.id; });
  (Array.isArray(list) ? list : []).slice(0, 5).forEach(function (j) {
    if (waiting.indexOf(String(j.id)) >= 0 && (resolved || []).indexOf(String(j.id)) < 0) return;      // decided, not yet applied
    a.push({ id: String(j.id).slice(0, 90), threadId: t.id, username: t.username, title: String(t.title).slice(0, 60), name: String(j.name).slice(0, 40),
             est_cny: Number(j.est_cny) || 0, budget_cny: Number(j.budget_cny) || 0, basis: String(j.basis || '').slice(0, 200),
             note: String(j.note || '').slice(0, 200), at: Date.now() });
  });
  a = a.slice(-10);
  try { PROPS.setProperty('sim_approvals', JSON.stringify(a)); } catch (e) { PROPS.setProperty('sim_approvals', JSON.stringify(a.slice(-4))); }
  if (resolved && resolved.length) {
    PROPS.setProperty('sim_decisions', JSON.stringify(simProp_('sim_decisions').filter(function (d) { return resolved.indexOf(d.id) < 0; })));
  }
}

function simReport_(req) {
  simWorker_(req);
  const usd = Math.max(0, Number(req.usd) || 0);
  const user = simLocked_(function () {
    const file = simFile_(req.threadId), t = simLoad_(file);
    const files = (Array.isArray(req.files) ? req.files : []).slice(0, 8).map(function (f) {
      const name = String(f.name || 'figure.png').replace(/[^\w.\-\/]/g, '_').slice(-120);
      const blob = Utilities.newBlob(Utilities.base64Decode(String(f.data || '')), /\.jpe?g$/i.test(name) ? 'image/jpeg' : 'image/png',
                                     t.id + '_' + name.replace(/\//g, '_'));
      return { name: name, id: simFolder_('files').createFile(blob).getId() };
    });
    t.messages.push({ role: 'assistant', text: String(req.reply || '').slice(0, 60000), at: Date.now(), files: files,
                      outputs: (Array.isArray(req.outputs) ? req.outputs : []).slice(0, 40), usd: usd, seconds: Number(req.seconds) || 0, error: !!req.error });
    if (req.sessionId) t.sessionId = String(req.sessionId).slice(0, 80);
    if (req.folder) t.folder = String(req.folder).slice(0, 300);
    if (Array.isArray(req.gpu)) t.gpu = req.gpu.slice(0, 60);
    t.usd = Math.round(((t.usd || 0) + usd) * 10000) / 10000;
    t.progress = '';
    if (t.inbox.length) { t.state = 'pending'; t.progress = 'Queued'; simQueue_(t.id); } else t.state = 'idle';
    simSave_(file, t);
    simApprovals_(t, req.approvals, []);
    return t.username;
  });
  if (usd > 0) { try { addUsage_(user, usd); } catch (e) {} }      // counts toward the account's monthly Claude quota
  return { ok: true };
}

/** The worker applied a decision of the owner (or the state of a GPU job changed). */
function simGpu_(req) {
  simWorker_(req);
  return simLocked_(function () {
    const file = simFile_(req.threadId), t = simLoad_(file);
    if (Array.isArray(req.gpu)) t.gpu = req.gpu.slice(0, 60);
    if (req.note) t.messages.push({ role: 'assistant', text: String(req.note).slice(0, 2000), at: Date.now(), note: true });
    simSave_(file, t);
    simApprovals_(t, req.approvals, (Array.isArray(req.resolved) ? req.resolved : []).map(String));
    return { ok: true };
  });
}

// --- Administrator ---

function simAdminUser_(req) {
  const me = verifyToken_(req.token);
  if (ADMIN_USERS.indexOf(me) < 0) throw new Error('Not allowed');
  return me;
}

function simAdmin_(req) {
  simAdminUser_(req);
  const waiting = simProp_('sim_decisions').map(function (d) { return d.id; });
  return { ok: true, worker: simWorkerSeen_(), users: String(PROPS.getProperty('SIM_USERS') || ''),
           approvals: simProp_('sim_approvals').filter(function (a) { return waiting.indexOf(a.id) < 0; }), deciding: waiting.length };
}

function simApprove_(req) {
  simAdminUser_(req);
  return simLocked_(function () {
    const a = simProp_('sim_approvals');
    const x = a.filter(function (y) { return y.id === String(req.id); })[0];
    if (!x) throw new Error('This request is no longer waiting.');
    const d = simProp_('sim_decisions');
    d.push({ id: x.id, threadId: x.threadId, username: x.username, ok: !!req.approve, at: Date.now() });
    PROPS.setProperty('sim_decisions', JSON.stringify(d.slice(-20)));
    PROPS.setProperty('sim_approvals', JSON.stringify(a.filter(function (y) { return y.id !== x.id; })));
    return { ok: true };
  });
}
