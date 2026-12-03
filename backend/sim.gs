// Section "Simulation service" of the Apps Script backend, as pasted at the end of Code.gs (the rest of the backend is not in this repository).
// doPost routes every action that starts with sim_ to sim_(req); login_ also returns sim: simAllowed_(username).

// ---------------------------------------------------------------------------
// Simulation platform, organised by project. A project is a top-level folder of the simulation library on the Mac
// mini (session-notes.md, PROJECT_SUMMARY.html); the worker there reports the projects with their progress
// (sim_library). Each account has one conversation per project, a JSON file in the Drive folder _sim. The page sends
// messages (sim_send) and polls (sim_get); the worker claims a waiting conversation (sim_claim), runs one turn of the
// agent for its project and reports the reply with its figures and pages (sim_report). The worker is recognised by the
// Script Property SIM_WORKER_SECRET. Only the accounts in SIM_ACCOUNTS see and use the platform (Wako's decision,
// 2026-12-03). The agent writes into a project for its owner (sim_owners: projects created through the platform) and
// for administrators; others would only read it. A GPU request above the owner's limit waits (sim_approvals) for an
// administrator (sim_approve).
// ---------------------------------------------------------------------------
const SIM_ACCOUNTS = ['Wako'];
const SIM_MAX_TEXT = 8000;
const SIM_STALE_MS = 45 * 60 * 1000;      // a turn that never reported back
const SIM_PROJECT_RE = /^[A-Za-z][A-Za-z0-9_-]{2,39}$/;
const SIM_KEEP_MESSAGES = 300;           // older messages of a conversation move to the folder _sim/archive

function sim_(req) {
  const a = req.action;
  if (a === 'sim_send') return simSend_(req);
  if (a === 'sim_get') return simGet_(req);
  if (a === 'sim_list') return simList_(req);
  if (a === 'sim_file') return simFileGet_(req);
  if (a === 'sim_summary') return simSummary_(req);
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

function simAllowed_(user) { return SIM_ACCOUNTS.indexOf(user) >= 0; }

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

function simObj_(key) {
  try { const v = JSON.parse(PROPS.getProperty(key) || '{}'); return v && typeof v === 'object' && !Array.isArray(v) ? v : {}; } catch (e) { return {}; }
}

function simIsAdmin_(user) { return ADMIN_USERS.indexOf(user) >= 0; }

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
  file.setDescription(JSON.stringify({ u: t.username, t: t.title, s: t.state, at: t.updated, usd: t.usd || 0, p: t.project || '' }));
}

function simMine_(t, user) {
  if (t.username !== user && ADMIN_USERS.indexOf(user) < 0) throw new Error('Conversation not found');
}

function simWorkerSeen_() { return Number(CacheService.getScriptCache().get('sim_worker') || 0); }
function simWorkerHost_() { return CacheService.getScriptCache().get('sim_host') || ''; }

function simView_(t) {
  return { id: t.id, username: t.username, title: t.title, state: t.state, updated: t.updated, usd: t.usd || 0, folder: t.folder || '',
           project: t.project || '', archived: t.archived || 0,
           progress: t.state === 'running' ? (CacheService.getScriptCache().get('simp_' + t.id) || t.progress || 'Working') : (t.progress || ''),
           messages: t.messages, gpu: t.gpu || [] };
}

function simQueue_(id) {
  const q = simProp_('sim_queue');
  if (q.indexOf(id) < 0) { q.push(id); PROPS.setProperty('sim_queue', JSON.stringify(q)); }
}

/** The projects of the library as the worker reports them: name, title, overall figure and progress lines of their
 * PROJECT_SUMMARY.html, its Drive id, whether notes exist; and the all-projects briefing. Kept in a Script Property (9 kB). */
function simLibrarySave_(lib) {
  if (!lib || !Array.isArray(lib.projects)) return;
  const id = function (v) { return /^[\w-]{20,80}$/.test(String(v || '')) ? String(v) : ''; };
  const projects = lib.projects.slice(0, 20).filter(function (p) { return p && SIM_PROJECT_RE.test(String(p.name)); }).map(function (p) {
    return { name: String(p.name), title: String(p.title || '').slice(0, 120), overall: String(p.overall || '').slice(0, 60),
             progress: (Array.isArray(p.progress) ? p.progress : []).slice(0, 6).map(function (x) { return String(x).slice(0, 90); }),
             updated: Number(p.updated) || 0, sid: id(p.sid), notes: !!p.notes };
  });
  const b = lib.briefing || {};
  const out = { projects: projects, briefing: { sid: id(b.sid), updated: Number(b.updated) || 0 } };
  let s = JSON.stringify(out);
  while (s.length > 8500 && projects.some(function (p) { return p.progress.length; })) { projects.forEach(function (p) { p.progress.pop(); }); s = JSON.stringify(out); }
  while (s.length > 8500 && projects.length) { projects.pop(); s = JSON.stringify(out); }
  if (s !== PROPS.getProperty('sim_library')) PROPS.setProperty('sim_library', s);
}

function simLibrary_() {
  const v = simObj_('sim_library');
  return { projects: Array.isArray(v.projects) ? v.projects : [], briefing: v.briefing || {} };
}

/** Projects created through the platform, name -> account. A project of the library without an entry belongs to the administrators. */
function simOwners_() { return simObj_('sim_owners'); }
function simVisible_(user, name, owners) { return simIsAdmin_(user) || !owners[name] || owners[name] === user; }
function simCanWrite_(user, name, owners) { return simIsAdmin_(user) || owners[name] === user; }

/** The projects an account sees: those of the library, and its own new projects that the worker has not reported yet. */
function simProjects_(user) {
  const lib = simLibrary_(), owners = simOwners_(), seen = {}, out = [];
  lib.projects.forEach(function (p) {
    if (!simVisible_(user, p.name, owners)) return;
    seen[p.name.toLowerCase()] = 1;
    out.push({ name: p.name, title: p.title, overall: p.overall, progress: p.progress, updated: p.updated, summary: !!p.sid,
               owner: owners[p.name] || '', write: simCanWrite_(user, p.name, owners) });
  });
  Object.keys(owners).forEach(function (n) {
    if (seen[n.toLowerCase()] || !simVisible_(user, n, owners)) return;
    out.push({ name: n, title: '', overall: '', progress: [], updated: 0, summary: false, owner: owners[n], write: simCanWrite_(user, n, owners), pending: true });
  });
  return out;
}

/** The conversations of an account (all accounts for an administrator asking for them), from the file descriptions. */
function simThreads_(user, all) {
  const out = [], it = simFolder_().getFiles();
  while (it.hasNext()) {
    const f = it.next(), name = f.getName();
    if (!/^[\w-]{36}\.json$/.test(name)) continue;
    let d = null;
    try { d = JSON.parse(f.getDescription() || 'null'); } catch (e) {}
    if (!d || (d.u !== user && !all)) continue;
    out.push({ id: name.slice(0, 36), username: d.u, title: d.t, state: d.s, updated: d.at, usd: d.usd || 0, project: d.p || '' });
  }
  out.sort(function (x, y) { return y.updated - x.updated; });
  return out;
}

function simSend_(req) {
  const user = simUser_(req);
  const text = String(req.text || '').trim();
  if (!text) throw new Error('The message is empty');
  if (text.length > SIM_MAX_TEXT) throw new Error('Message too long (limit ' + SIM_MAX_TEXT + ' characters)');
  const quota = getQuota_(user);
  if (quota.used >= quota.limit) throw new Error('Monthly quota used up. Contact the administrator.');
  return simLocked_(function () {
    let file = null, t = null, project = '';
    if (req.threadId) {
      file = simFile_(req.threadId); t = simLoad_(file); simMine_(t, user);
    } else if (req.newProject) {
      // A new project: a folder of that name is created on the simulation computer at the first turn.
      project = String(req.newProject);
      if (!SIM_PROJECT_RE.test(project)) throw new Error('Project name: 3 to 40 letters, digits, _ or -, starting with a letter.');
      const owners = simOwners_(), low = project.toLowerCase();
      if (simLibrary_().projects.some(function (p) { return p.name.toLowerCase() === low; }) ||
          Object.keys(owners).some(function (n) { return n.toLowerCase() === low; })) throw new Error('A project with this name exists already.');
      owners[project] = user;
      PROPS.setProperty('sim_owners', JSON.stringify(owners));
    } else {
      // One conversation per account and project: the existing one continues.
      project = String(req.project || '');
      if (!simProjects_(user).some(function (p) { return p.name === project; })) throw new Error('Project not found.');
      const mine = simThreads_(user, false).filter(function (x) { return x.project === project; })[0];
      if (mine) { file = simFile_(mine.id); t = simLoad_(file); }
    }
    if (!t) {
      const id = Utilities.getUuid();
      t = { id: id, username: user, title: project, project: project, created: Date.now(), state: 'idle', sessionId: '',
            progress: '', inbox: [], messages: [], gpu: [], usd: 0, folder: '' };
      file = simFolder_().createFile(id + '.json', '{}', MimeType.PLAIN_TEXT);
    }
    if (t.messages.length >= SIM_KEEP_MESSAGES) {
      const old = t.messages.splice(0, 100);
      simFolder_('archive').createFile(t.id + '_' + Date.now() + '.json', JSON.stringify(old), MimeType.PLAIN_TEXT);
      t.archived = (t.archived || 0) + old.length;
    }
    t.messages.push({ role: 'user', text: text, at: Date.now(), by: user });
    t.inbox.push(text);
    if (t.state !== 'running') { t.state = 'pending'; t.progress = 'Queued'; simQueue_(t.id); }
    simSave_(file, t);
    return { ok: true, thread: simView_(t), worker: simWorkerSeen_(), host: simWorkerHost_() };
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
  return { ok: true, thread: simView_(t), worker: simWorkerSeen_(), host: simWorkerHost_() };
}

function simList_(req) {
  const user = simUser_(req);
  const admin = simIsAdmin_(user);
  return { ok: true, projects: simProjects_(user), threads: simThreads_(user, admin && !!req.all).slice(0, 200),
           briefing: !!simBriefingId_(simLibrary_()), worker: simWorkerSeen_(), host: simWorkerHost_(), admin: admin };
}

/** The briefing of all projects: its Drive id from the worker, else the file of that name beside the project folders. */
function simBriefingId_(lib) {
  if (lib.briefing && lib.briefing.sid) return lib.briefing.sid;
  const cache = CacheService.getScriptCache(), hit = cache.get('sim_brief_id');
  if (hit !== null) return hit;
  const p = lib.projects.filter(function (x) { return x.sid; })[0];
  if (!p) return '';                                    // no project reported yet: nothing to look beside
  let id = '';
  try {
    const it = DriveApp.getFileById(p.sid).getParents().next().getParents().next().getFilesByName('ALL_PROJECTS_BRIEFING.html');
    if (it.hasNext()) id = it.next().getId();
  } catch (e) {}
  cache.put('sim_brief_id', id, id ? 3600 : 300);       // a missing briefing is looked for again after 5 minutes
  return id;
}

/** The PROJECT_SUMMARY.html of a project (or the briefing of all projects), as text; html is null when there is none yet. */
function simSummary_(req) {
  const user = simUser_(req), lib = simLibrary_();
  let id;
  if (req.briefing) id = simBriefingId_(lib);
  else {
    const name = String(req.project || ''), p = lib.projects.filter(function (x) { return x.name === name; })[0];
    if (!simProjects_(user).some(function (x) { return x.name === name; })) throw new Error('Project not found.');
    id = p ? p.sid : '';
  }
  if (!id) return { ok: true, html: null };
  const f = DriveApp.getFileById(id);
  return { ok: true, html: f.getBlob().getDataAsString('UTF-8'), updated: f.getLastUpdated().getTime(), name: f.getName() };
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
  if (req.library) simLibrarySave_(req.library);
  if (req.host) CacheService.getScriptCache().put('sim_host', String(req.host).replace(/\.local$/, '').slice(0, 60), 21600);
  const out = { ok: true, job: null, decisions: simProp_('sim_decisions') };
  if (!simProp_('sim_queue').length) return out;
  return simLocked_(function () {
    const q = simProp_('sim_queue');
    while (q.length && !out.job) {
      const id = q.shift();
      try {
        const file = simFile_(id), t = simLoad_(file);
        if (t.state !== 'pending' || !t.inbox.length) continue;
        const owners = simOwners_(), pr = t.project || '';
        out.job = { threadId: t.id, username: t.username, text: t.inbox.join('\n\n'), sessionId: t.sessionId || '', project: pr,
                    write: !!pr && simCanWrite_(t.username, pr, owners), admin: simIsAdmin_(t.username), create: !!pr && owners[pr] === t.username };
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
      const type = /\.jpe?g$/i.test(name) ? 'image/jpeg' : /\.html?$/i.test(name) ? 'text/html' : 'image/png';
      const blob = Utilities.newBlob(Utilities.base64Decode(String(f.data || '')), type, t.id + '_' + name.replace(/\//g, '_'));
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
  return { ok: true, worker: simWorkerSeen_(), host: simWorkerHost_(), users: SIM_ACCOUNTS.join(', '),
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
