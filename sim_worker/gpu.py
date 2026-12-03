"""GPU requests of the simulation service: the cost rules of the owner.

The agent cannot reach the cloud GPU (no network, no key). It writes a request, gpu_requests/<name>.json:
  {"files": ["job/run.sh", "job/sim.py"], "command": "bash job/run.sh",
   "est_cny": 4.6, "est_hours": 1.4, "basis": "7.56 M cells x 32500 steps x 157 ms/step (measured, XAB 3614328)"}
This module decides what happens to it:
  budget = est_cny x margin (1.2). The platform timeout of the job is set from the budget, so the job cannot cost more.
  A conversation may commit up to auto_limit_cny (30) of budget without approval. A request that would pass this limit,
  or the monthly cap of the whole service, waits for the owner (Admin tab of the site): state 'needs_approval'.
The decision is written next to the request (<name>.state.json, for the agent) and to ~/.wako_sim/ledger.json (the truth).

Stage 1: the job is built but not submitted ('dry_run'); nothing is spent. Submission, monitoring and the pull of the
results from the NAS are stage 2 (gpu.live), after a paid smoke test approved by the owner."""
import glob, json, os, re, time

DEFAULTS = {'live': False, 'price_cny_h': 3.25, 'auto_limit_cny': 30.0, 'monthly_cap_cny': 300.0, 'margin': 1.2,
            'max_job_bytes': 3000000}
COUNTED = ('dry_run', 'submitted', 'running', 'done')     # states whose budget counts as committed


def _path(conf): return os.path.join(conf['conf_dir'], 'ledger.json')


def load(conf):
    try:
        with open(_path(conf)) as f: return json.load(f)
    except (OSError, ValueError): return {'threads': {}, 'jobs': {}}


def save(conf, L):
    tmp = _path(conf) + '.tmp'
    with open(tmp, 'w') as f: json.dump(L, f, indent=1)
    os.replace(tmp, _path(conf))


def month(): return time.strftime('%Y-%m')


def committed(L, thread=None, mon=None):
    """Budget committed by a conversation (or, with mon, by the whole service in that month); a finished job counts its real cost."""
    s = 0.0
    for j in L['jobs'].values():
        if j['state'] not in COUNTED: continue
        if thread is not None and j['thread'] != thread: continue
        if mon is not None and j.get('month') != mon: continue
        s += j['actual_cny'] if j['state'] == 'done' and j.get('actual_cny') is not None else j['budget_cny']
    return round(s, 2)


def validate(req, ws, g, roots=None):
    """Returns the list of problems of a request (empty when it is acceptable). Files are relative to the first of
    `roots` (the project folder when the conversation may write it, else the conversation folder) or absolute, and
    must lie inside one of the roots."""
    roots = [os.path.realpath(r) for r in (roots or [ws])]
    bad = []
    try: est = float(req.get('est_cny'))
    except (TypeError, ValueError): est = -1
    if not 0 < est <= 2000: bad.append('est_cny must be a number between 0 and 2000')
    if not isinstance(req.get('basis'), str) or len(req['basis'].strip()) < 10: bad.append('basis (how the estimate was obtained) is missing')
    cmd = req.get('command')
    if not isinstance(cmd, str) or not cmd.strip() or len(cmd) > 500 or '\n' in cmd: bad.append('command must be one line of at most 500 characters')
    files = req.get('files')
    if not isinstance(files, list) or not files or len(files) > 40: bad.append('files must list 1 to 40 files of the project')
    else:
        total = 0
        for f in files:
            p = os.path.realpath(os.path.join(roots[0], str(f)))
            if not any(p.startswith(r + os.sep) for r in roots) or not os.path.isfile(p):
                bad.append('file not found in the project folder: %s' % f); continue
            total += os.path.getsize(p)
        if total > g['max_job_bytes']: bad.append('the files are larger than %d bytes in total' % g['max_job_bytes'])
    return bad


def _write_state(ws, j):
    p = os.path.join(ws, 'gpu_requests', j['name'] + '.state.json')
    try:
        with open(p, 'w') as f: json.dump({k: j.get(k) for k in ('state', 'note', 'est_cny', 'budget_cny', 'task_id', 'actual_cny')}, f, indent=1)
    except OSError: pass


def launch(conf, ws, j):
    """Stage 1: nothing is submitted."""
    j['state'] = 'dry_run'
    j['note'] = 'Accepted. GPU submission is not switched on yet (dry run): nothing was submitted and nothing was spent.'


def view(j):
    return {k: j.get(k) for k in ('id', 'name', 'est_cny', 'budget_cny', 'state', 'note', 'task_id', 'actual_cny', 'basis')}


def scan(conf, ws, user, thread, roots=None):
    """Handles the new requests of a conversation. Returns {'jobs': all GPU jobs of the conversation, 'approvals': those waiting}."""
    g = conf['gpu']; L = load(conf); changed = False
    for f in sorted(glob.glob(os.path.join(ws, 'gpu_requests', '*.json'))):
        name = os.path.basename(f)[:-5]
        if name.endswith(('.state', '.job')) or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', name): continue
        jid = thread + ':' + name
        if jid in L['jobs']: continue                    # handled before: a changed request needs a new name
        try:
            with open(f) as fh: req = json.load(fh)
        except (OSError, ValueError): req = None
        j = {'id': jid, 'thread': thread, 'user': user, 'name': name, 'month': month(), 'created': int(time.time()), 'task_id': None, 'actual_cny': None}
        bad = ['the request is not a JSON object'] if not isinstance(req, dict) else validate(req, ws, g, roots)
        if bad:
            j.update(est_cny=None, budget_cny=0, state='invalid', note='; '.join(bad), basis='')
        else:
            est = round(float(req['est_cny']), 2); budget = round(est * g['margin'], 2)
            j.update(est_cny=est, budget_cny=budget, basis=req['basis'].strip()[:400], command=req['command'].strip(), files=[str(x) for x in req['files']])
            limit = L['threads'].get(thread, {}).get('limit', g['auto_limit_cny'])
            c = committed(L, thread=thread); m = committed(L, mon=month())
            if m + budget > g['monthly_cap_cny']:
                j['state'] = 'needs_approval'; j['note'] = 'Waits for the owner: the service has committed %.2f CNY this month and the monthly cap is %g CNY.' % (m, g['monthly_cap_cny'])
            elif c + budget > limit:
                j['state'] = 'needs_approval'; j['note'] = 'Waits for the owner: budget %.2f CNY on top of %.2f CNY already committed passes the limit of %g CNY for this conversation.' % (budget, c, limit)
            else: launch(conf, ws, j)
        L['jobs'][jid] = j; changed = True; _write_state(ws, j)
    if changed: save(conf, L)
    mine = [j for j in L['jobs'].values() if j['thread'] == thread]
    mine.sort(key=lambda j: j['created'])
    return {'jobs': [view(j) for j in mine], 'approvals': [view(j) for j in mine if j['state'] == 'needs_approval']}


def decide(conf, d, ws):
    """The owner approved or rejected a waiting request. d = {'id', 'ok'}. Approval raises the limit of the conversation by what is needed."""
    L = load(conf); j = L['jobs'].get(d.get('id'))
    if not j or j['state'] != 'needs_approval': return None
    if d.get('ok'):
        t = L['threads'].setdefault(j['thread'], {})
        t['limit'] = max(t.get('limit', conf['gpu']['auto_limit_cny']), round(committed(L, thread=j['thread']) + j['budget_cny'], 2))
        launch(conf, ws, j); j['note'] = 'Approved by the owner. ' + j['note']
    else:
        j['state'] = 'rejected'; j['note'] = 'Rejected by the owner.'
    save(conf, L); _write_state(ws, j)
    return view(j)
