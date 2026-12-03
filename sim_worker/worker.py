#!/usr/bin/env python3
"""Worker of the Wako205 simulation platform. Runs on the Mac mini (launchd); standard library only.

The platform is organised by project: every top-level folder of the simulation library (mumax_Sim_KM) is a project
with its session-notes.md and PROJECT_SUMMARY.html, and each account has one conversation per project.

Loop: report the projects (title and progress read from their summaries), ask the backend for the next message
(sim_claim), run one turn of Claude Code (headless, --bare) for that project, and send back the reply, its figures
and pages, and the state of any GPU request (sim_report).

The agent has one tool, Bash, and Bash runs inside the macOS sandbox of Claude Code: it reads the library, writes
its conversation folder and, when the account may (the administrator, or the owner of the project), the project
folder; it has no network. It never sees a key: the Anthropic key comes from the key helper, and the cloud GPU keys
are only read by gpu.py in this process.

Files: ~/.wako_sim/config.json (overrides DEFAULTS), ~/.wako_sim/worker_secret (shared with the backend, Script
Property SIM_WORKER_SECRET), ~/.wako_sim/ledger.json (GPU spending). Usage: worker.py [--once]"""
import base64, hashlib, html as htmlmod, json, os, re, socket, subprocess, sys, threading, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu

VERSION = '2'
HOME = os.path.expanduser('~')
HERE = os.path.dirname(os.path.abspath(__file__))
CONF_DIR = os.environ.get('WAKO_SIM_CONF') or os.path.join(HOME, '.wako_sim')

DEFAULTS = {
    'backend_url': '',                 # the /exec address of the Apps Script web app
    'sim_root': HOME + '/Library/CloudStorage/GoogleDrive-xmr.gsfs@gmail.com/My Drive/mumax_Sim_KM',
    'threads_dir': '_service/threads',  # under sim_root: <account>/<conversation>/, the only place the agent writes
    'claude_bin': HOME + '/.local/bin/claude',
    'key_helper': os.path.join(CONF_DIR, 'keyhelper.sh'),   # prints the Anthropic API key (never passed in the environment)
    'model': 'claude-opus-5-5',
    'turn_timeout_s': 1500,            # one turn of the agent
    'turn_budget_usd': 3.0,            # Claude cost limit of one turn (--max-budget-usd)
    'poll_s': 5, 'idle_poll_s': 15,    # idle_poll_s after 5 minutes without work
    'max_images': 6, 'max_image_bytes': 2000000, 'max_pages': 3, 'max_page_bytes': 3000000,
    'gpu': dict(gpu.DEFAULTS),
}


def load_conf():
    conf = json.loads(json.dumps(DEFAULTS))
    p = os.path.join(CONF_DIR, 'config.json')
    if os.path.exists(p):
        for k, v in json.loads(rd(p)).items():
            if isinstance(v, dict) and isinstance(conf.get(k), dict): conf[k].update(v)
            else: conf[k] = v
    conf['secret'] = rd(os.path.join(CONF_DIR, 'worker_secret')).strip()
    if len(conf['secret']) < 32: raise SystemExit('worker_secret is missing or too short')
    if not conf['backend_url'].startswith('https://'): raise SystemExit('backend_url is not set in config.json')
    conf['conf_dir'] = CONF_DIR
    return conf


def rd(p, mode='r'):
    with open(p, mode, **({} if 'b' in mode else {'encoding': 'utf-8'})) as f: return f.read()


def wr(p, text):
    with open(p, 'w', encoding='utf-8') as f: f.write(text)


def log(*a):
    print(time.strftime('%Y-%m-%d %H:%M:%S'), *a, flush=True)


def post(conf, body, timeout=120):
    """One request to the backend. The reply of an Apps Script web app arrives through a redirect, which urllib follows."""
    data = json.dumps(dict(body, worker=conf['secret'])).encode()
    req = urllib.request.Request(conf['backend_url'], data=data, headers={'Content-Type': 'text/plain;charset=utf-8'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        d = json.loads(r.read().decode('utf-8'))
    if not d.get('ok'): raise RuntimeError('backend: ' + str(d.get('error')))
    return d


def safe_name(s):
    """A folder name for an account or conversation: unchanged when it is already plain, else plain plus a short hash."""
    s = str(s)
    if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', s): return s
    return (re.sub(r'[^A-Za-z0-9_-]', '_', s)[:40] or 'x') + '-' + hashlib.sha256(s.encode()).hexdigest()[:8]


def workspace(conf, user, thread):
    ws = os.path.join(conf['sim_root'], conf['threads_dir'], safe_name(user), safe_name(thread))
    for d in ('', 'out', 'gpu_requests'): os.makedirs(os.path.join(ws, d), exist_ok=True)
    return ws


PROJECT_RE = re.compile(r'[A-Za-z][A-Za-z0-9_-]{2,39}')
NOTES_TEMPLATE = """# Session Notes
Last updated: {date}
## Current state
- {date}: Project created through the Wako205 simulation platform by the account "{user}".
## Decisions made
## Open questions
## Next steps
## Gotchas
"""


def project_dir(conf, name):
    """The folder of a project of the library, or '' when the name is not a plain top-level folder name."""
    name = str(name or '')
    if not PROJECT_RE.fullmatch(name): return ''
    root = os.path.realpath(conf['sim_root']); p = os.path.join(root, name)
    return p if os.path.dirname(os.path.realpath(p)) == root else ''


def agent_settings(conf, ws, ctx=None):
    """Settings of one turn. Everything the agent does goes through sandboxed Bash; the escape hatch is off.
    Reads: the library only. Writes: the working directory (the conversation folder), TMPDIR, and, when the account may,
    the project folder; the administrator also the two files at the root that describe all projects."""
    ctx = ctx or {}
    write = []
    if ctx.get('write') and ctx.get('pdir'): write.append(ctx['pdir'])
    if ctx.get('admin'): write += [os.path.join(conf['sim_root'], 'session-notes.md'), os.path.join(conf['sim_root'], 'ALL_PROJECTS_BRIEFING.html')]
    fs = {'denyRead': ['~/'], 'allowRead': [conf['sim_root']]}
    if write: fs['allowWrite'] = write
    return {
        'apiKeyHelper': conf['key_helper'],
        'permissions': {'allow': ['Bash'], 'deny': ['WebFetch', 'WebSearch']},
        'sandbox': {
            'enabled': True, 'failIfUnavailable': True, 'allowUnsandboxedCommands': False, 'autoAllowBashIfSandboxed': True,
            'filesystem': fs,
            'network': {'allowedDomains': []},
        },
    }


def guide(conf, ws, user, ctx=None):
    ctx = ctx or {}; g = conf['gpu']
    t = rd(os.path.join(HERE, 'AGENT_GUIDE.md'))
    mode = ('write: you work directly in the project folder' if ctx.get('write') else
            'read only: the project folder is read only for this account; you work in your conversation folder')
    for k, v in (('LIBRARY', conf['sim_root']), ('WORKSPACE', ws), ('ACCOUNT', user), ('PRICE', '%g' % g['price_cny_h']),
                 ('AUTO_LIMIT', '%g' % g['auto_limit_cny']), ('TURN_MIN', str(conf['turn_timeout_s'] // 60)),
                 ('PROJECT', ctx.get('project') or '(none)'), ('PROJECT_DIR', ctx.get('pdir') or '(none)'), ('MODE', mode),
                 ('SHOW', os.path.join(ws, 'out')), ('REQ', os.path.join(ws, 'gpu_requests'))):
        t = t.replace('{{' + k + '}}', v)
    return t


_cache = {}


def _drive_id(path):
    """The Google Drive id of a synced file (macOS File Provider attribute), or ''."""
    try:
        r = subprocess.run(['xattr', '-p', 'com.google.drivefs.item-id#S', path], capture_output=True, text=True, timeout=10)
        v = r.stdout.strip()
        return v if re.fullmatch(r'[A-Za-z0-9_-]{20,80}', v) else ''
    except Exception: return ''


def _html_text(path):
    """Text of an HTML file without its embedded images, cached by modification time and size."""
    try: st = os.stat(path)
    except OSError: return None, None
    key = ('t', path, st.st_mtime, st.st_size)
    if key not in _cache:
        try: s = rd(path)
        except Exception: s = ''
        _cache[key] = re.sub(r'data:[^"\')\s]+', '', s)
    return _cache[key], st


def _strip(x): return re.sub(r'\s+', ' ', htmlmod.unescape(re.sub(r'<[^>]+>', '', x))).strip()


def summary_info(path):
    """Title, progress lines ("CPU items: 9 of 9 = 100 %") and Drive id of a PROJECT_SUMMARY.html, or None."""
    s, st = _html_text(path)
    if s is None: return None
    key = ('i', path, st.st_mtime, st.st_size)
    if key not in _cache:
        t = re.search(r'<title>(.*?)</title>', s, re.S)
        prog = [_strip(m.group(1))[:90] for m in re.finditer(r'<h3[^>]*>(.*?)</h3>', s, re.S)]
        prog = [x for x in prog if re.search(r'[0-9.]+ of [0-9.]+ = [0-9.]+ ?%', x)]
        _cache[key] = {'title': _strip(t.group(1))[:120] if t else '', 'progress': prog[:6], 'updated': int(st.st_mtime * 1000),
                       'sid': _drive_id(path)}
    return _cache[key]


def library_index(conf):
    """The projects of the library for the Simulation tab: name, title and progress from PROJECT_SUMMARY.html, the
    overall figure from ALL_PROJECTS_BRIEFING.html ("1. JPCM_Review_Sims: 78 %"), and whether notes exist."""
    root = conf['sim_root']
    try: names = sorted(os.listdir(root))
    except OSError: return {'projects': [], 'briefing': {}}
    overall = {}
    bpath = os.path.join(root, 'ALL_PROJECTS_BRIEFING.html')
    b, bst = _html_text(bpath)
    if b:
        for m in re.finditer(r'<h2[^>]*>(.*?)</h2>', b, re.S):
            x = re.sub(r'^\d+\.\s*', '', _strip(m.group(1)))
            if ':' in x: overall[x.split(':', 1)[0].strip()] = x.split(':', 1)[1].strip()[:60]
    out = []
    for n in names:
        p = os.path.join(root, n)
        if n.startswith(('_', '.')) or not os.path.isdir(p) or not PROJECT_RE.fullmatch(n): continue
        info = summary_info(os.path.join(p, 'PROJECT_SUMMARY.html')) or {'title': '', 'progress': [], 'updated': 0, 'sid': ''}
        out.append(dict(info, name=n, overall=overall.get(n, ''), notes=os.path.exists(os.path.join(p, 'session-notes.md'))))
    brief = {}
    if bst is not None:
        k = ('id', bpath, bst.st_mtime, bst.st_size)
        if k not in _cache: _cache[k] = _drive_id(bpath)
        brief = {'sid': _cache[k], 'updated': int(bst.st_mtime * 1000)}
    return {'projects': out[:20], 'briefing': brief}


def run_agent(conf, ws, user, text, session, tick=None, ctx=None):
    """One turn of Claude Code in ws (the conversation folder). Returns {reply, session, usd, error}."""
    ctx = ctx or {}
    run = os.path.join(CONF_DIR, 'run'); os.makedirs(run, exist_ok=True)
    sp = os.path.join(run, 'settings.json'); wr(sp, json.dumps(agent_settings(conf, ws, ctx)))
    tmp = os.environ.get('TMPDIR') or '/tmp'
    # No secret in this environment: the sandboxed commands inherit it. Inside the sandbox the temporary directory is
    # /tmp/claude-<uid> (measured on the Mac mini, Claude Code 2.1.330): the matplotlib cache goes there.
    env = {'PATH': os.path.dirname(conf['claude_bin']) + ':/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': HOME,
           'TMPDIR': tmp, 'LANG': 'en_US.UTF-8', 'MPLBACKEND': 'Agg', 'MPLCONFIGDIR': '/tmp/claude-%d/mpl' % os.getuid(),
           'PYTHONDONTWRITEBYTECODE': '1', 'USER': os.environ.get('USER', '')}
    msg = '[Message from the account "%s" through the Wako205 simulation platform]\n' % user
    if ctx.get('project'):
        msg += '[Project "%s" (%s)%s]\n' % (ctx['project'], ctx['pdir'], ', created for this conversation' if ctx.get('created') else '')
    msg += text

    def once(sid):
        cmd = [conf['claude_bin'], '--bare', '-p', msg, '--output-format', 'json', '--permission-mode', 'dontAsk',
               '--tools', 'Bash', '--settings', sp, '--setting-sources', 'user', '--strict-mcp-config', '--model', conf['model'],
               '--max-budget-usd', str(conf['turn_budget_usd']), '--append-system-prompt', guide(conf, ws, user, ctx)]
        if sid: cmd += ['--resume', sid]
        t0 = time.time()
        p = subprocess.Popen(cmd, cwd=ws, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        while True:
            try:
                out, err = p.communicate(timeout=30); break
            except subprocess.TimeoutExpired:
                if time.time() - t0 > conf['turn_timeout_s']:
                    p.kill(); out, err = p.communicate()
                    return {'reply': 'The turn was stopped after %d minutes (time limit). Files written so far are kept; send a message to continue.'
                            % (conf['turn_timeout_s'] // 60), 'session': sid, 'usd': 0, 'error': True}
                if tick: tick(int(time.time() - t0))
        try:
            d = json.loads(out.strip().splitlines()[-1])
        except Exception:
            return {'reply': 'The agent returned no result (exit %s): %s' % (p.returncode, (err or out or '').strip()[-400:]),
                    'session': sid, 'usd': 0, 'error': True, 'nojson': True}
        reply = d.get('result') or ''
        if d.get('is_error') or not reply:
            reply = reply or 'The agent stopped without a reply (%s).' % (d.get('subtype') or 'unknown reason')
        return {'reply': reply, 'session': d.get('session_id') or sid, 'usd': float(d.get('total_cost_usd') or 0),
                'error': bool(d.get('is_error'))}

    # The agent can write into its folder, so settings files there must never be read (--setting-sources user) and are removed.
    for n in ('settings.json', 'settings.local.json'):
        try: os.remove(os.path.join(ws, '.claude', n))
        except OSError: pass
    r = once(session)
    if session and r.get('nojson'):     # the stored session cannot be resumed (for example after a reinstall): start a new one
        log('resume failed, new session'); r = once(None)
    return r


def collect(conf, ws, since):
    """Images and HTML pages written under out/ during this turn (shown in the chat), and the names of the other new files."""
    imgs, pages, others = [], [], []
    base = os.path.join(ws, 'out')
    for root, _, names in os.walk(base):
        for n in names:
            p = os.path.join(root, n)
            try: st = os.stat(p)
            except OSError: continue
            if st.st_mtime < since - 2 or n.startswith('.'): continue
            rel = os.path.relpath(p, ws)
            if n.lower().endswith(('.png', '.jpg', '.jpeg')) and st.st_size <= conf['max_image_bytes']: imgs.append((st.st_mtime, rel, p))
            elif n.lower().endswith(('.html', '.htm')) and st.st_size <= conf['max_page_bytes']: pages.append((st.st_mtime, rel, p))
            else: others.append({'name': rel, 'bytes': st.st_size})
    imgs.sort()
    keep = imgs[-conf['max_images']:]
    for _, rel, p in imgs[:-conf['max_images']] if len(imgs) > conf['max_images'] else []:
        others.append({'name': rel, 'bytes': os.path.getsize(p)})
    pages.sort()
    keep += pages[-conf['max_pages']:]
    for _, rel, p in pages[:-conf['max_pages']] if len(pages) > conf['max_pages'] else []:
        others.append({'name': rel, 'bytes': os.path.getsize(p)})
    files = [{'name': rel, 'data': base64.b64encode(rd(p, 'rb')).decode()} for _, rel, p in keep]
    return files, others[:40]


def hydrate_loop(conf):
    """Google Drive keeps some library files only in the cloud until they are read (on the Mac mini: 143 result files,
    1.7 GB, on 2026-12-03). A background thread reads them one by one, outside the sandbox, so that the agent finds them
    on disk; it looks again every 10 minutes. Only on macOS (find -flags); elsewhere it does nothing."""
    while True:
        try:
            out = subprocess.run(['find', conf['sim_root'], '-type', 'f', '-flags', '+dataless', '-size', '-1000M'],
                                 capture_output=True, text=True, timeout=120).stdout.splitlines()
        except Exception: out = []
        n = 0
        for p in out:
            try:
                subprocess.run(['head', '-c', '1', p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300); n += 1
            except Exception: pass
        if out: log('downloaded', n, 'of', len(out), 'cloud-only library files')
        time.sleep(600)


def project_context(conf, job, user):
    """Which project this turn works on, and how: {project, pdir, write, admin, created} or an error text.
    A project folder is created only for the account that owns the project (the backend says so with 'create')."""
    name = str(job.get('project') or '')
    if not name: return {}, ''
    pdir = project_dir(conf, name)
    if not pdir: return {}, 'The project name "%s" is not valid.' % name
    created = False
    if not os.path.isdir(pdir):
        if not job.get('create'): return {}, 'The project folder "%s" was not found in the simulation library.' % name
        os.makedirs(pdir)
        wr(os.path.join(pdir, 'session-notes.md'), NOTES_TEMPLATE.format(date=time.strftime('%Y-%m-%d'), user=user))
        created = True; log('project created', name, 'for', user)
    return {'project': name, 'pdir': pdir, 'write': bool(job.get('write')), 'admin': bool(job.get('admin')), 'created': created}, ''


def handle(conf, job):
    thread, user = str(job['threadId']), str(job['username'])
    ws = workspace(conf, user, thread)
    log('turn', user, thread, job.get('project') or '-', repr(job.get('text', ''))[:80])
    t0 = time.time()

    def tick(sec):
        try: post(conf, {'action': 'sim_progress', 'threadId': thread, 'progress': 'Working, %d min' % (sec // 60) if sec >= 60 else 'Working'}, 30)
        except Exception as e: log('progress failed', repr(e))

    try:
        ctx, err = project_context(conf, job, user)
        if err: res = {'reply': err, 'session': job.get('sessionId'), 'usd': 0, 'error': True}
        else: res = run_agent(conf, ws, user, job.get('text', ''), job.get('sessionId') or None, tick, ctx)
    except Exception as e:
        ctx = {}
        log('agent failed', repr(e)); res = {'reply': 'The simulation worker could not run this turn: %s' % e, 'session': job.get('sessionId'), 'usd': 0, 'error': True}
    files, others = collect(conf, ws, t0)
    try: g = gpu.scan(conf, ws, user, thread, [ctx['pdir'], ws] if ctx.get('write') else [ws])
    except Exception as e:
        log('gpu scan failed', repr(e)); g = {'jobs': [], 'approvals': []}
    body = {'action': 'sim_report', 'threadId': thread, 'reply': res['reply'], 'sessionId': res.get('session') or '',
            'usd': round(res.get('usd', 0), 4), 'error': bool(res.get('error')), 'files': files, 'outputs': others,
            'gpu': g['jobs'], 'approvals': g['approvals'], 'seconds': int(time.time() - t0),
            'folder': os.path.relpath(ws, conf['sim_root'])}
    for attempt in range(4):
        try: post(conf, body); break
        except Exception as e:
            log('report failed', attempt, repr(e)); time.sleep(10 * (attempt + 1))
            if attempt == 1: body['files'] = []      # a second failure: send the reply without the figures
    log('done', user, thread, '%.0f s' % (time.time() - t0), 'usd %.3f' % res.get('usd', 0))


def main():
    conf = load_conf()
    log('worker', VERSION, 'on', socket.gethostname(), 'library', conf['sim_root'], 'gpu live' if conf['gpu']['live'] else 'gpu dry run')
    threading.Thread(target=hydrate_loop, args=(conf,), daemon=True).start()
    last = time.time(); lib_sent, lib_at = None, 0
    while True:
        worked = False
        try:
            body = {'action': 'sim_claim', 'host': socket.gethostname(), 'version': VERSION}
            # The projects are sent when they changed, and every 5 minutes: a backend being deployed may have ignored them.
            lib = library_index(conf)
            if lib != lib_sent or time.time() - lib_at > 300: body['library'] = lib
            r = post(conf, body)
            if 'library' in body: lib_sent, lib_at = lib, time.time()
            for d in r.get('decisions') or []:     # the owner approved or rejected a GPU request
                try:
                    ws = workspace(conf, d['username'], d['threadId'])
                    j = gpu.decide(conf, d, ws); g = gpu.scan(conf, ws, d['username'], d['threadId'])
                    post(conf, {'action': 'sim_gpu', 'threadId': d['threadId'], 'gpu': g['jobs'], 'approvals': g['approvals'],
                                'resolved': [d['id']], 'note': 'GPU request "%s": %s' % (j['name'], j['note']) if j else ''})
                    log('decision', d['id'], j and j['state'])
                except Exception as e: log('decision failed', repr(e))
            if r.get('job'):
                handle(conf, r['job']); worked = True; last = time.time()
        except Exception as e:
            log('error', repr(e)); time.sleep(20)
        if '--once' in sys.argv: break
        if not worked: time.sleep(conf['poll_s'] if time.time() - last < 300 else conf['idle_poll_s'])


if __name__ == '__main__':
    main()
