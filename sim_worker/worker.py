#!/usr/bin/env python3
"""Worker of the Wako205 simulation service. Runs on the Mac mini (launchd); standard library only.

Loop: ask the backend for the next message of a simulation conversation (sim_claim), run one turn of Claude Code
(headless, --bare) in the folder of that conversation, and send back the reply, its figures and the state of any
GPU request (sim_report).

The agent has one tool, Bash, and Bash runs inside the macOS sandbox of Claude Code: it reads the simulation
library, writes only the folder of its conversation and has no network. It never sees a key: the Anthropic key
comes from the key helper, and the cloud GPU keys are only read by gpu.py in this process.

Files: ~/.wako_sim/config.json (overrides DEFAULTS), ~/.wako_sim/worker_secret (shared with the backend, Script
Property SIM_WORKER_SECRET), ~/.wako_sim/ledger.json (GPU spending). Usage: worker.py [--once]"""
import base64, hashlib, json, os, re, socket, subprocess, sys, threading, time, urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu

VERSION = '1'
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
    'max_images': 6, 'max_image_bytes': 2000000,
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


def agent_settings(conf, ws):
    """Settings of one turn. Everything the agent does goes through sandboxed Bash; the escape hatch is off."""
    return {
        'apiKeyHelper': conf['key_helper'],
        'permissions': {'allow': ['Bash'], 'deny': ['WebFetch', 'WebSearch']},
        'sandbox': {
            'enabled': True, 'failIfUnavailable': True, 'allowUnsandboxedCommands': False, 'autoAllowBashIfSandboxed': True,
            # Home is unreadable except the simulation library; writes: the working directory (this conversation) and TMPDIR.
            'filesystem': {'denyRead': ['~/'], 'allowRead': [conf['sim_root']]},
            'network': {'allowedDomains': []},
        },
    }


def guide(conf, ws, user):
    g = conf['gpu']
    t = rd(os.path.join(HERE, 'AGENT_GUIDE.md'))
    for k, v in (('LIBRARY', conf['sim_root']), ('WORKSPACE', ws), ('ACCOUNT', user), ('PRICE', '%g' % g['price_cny_h']),
                 ('AUTO_LIMIT', '%g' % g['auto_limit_cny']), ('TURN_MIN', str(conf['turn_timeout_s'] // 60))):
        t = t.replace('{{' + k + '}}', v)
    return t


def library_index(conf):
    """The projects of the library and their runs (names only), offered in the Simulation tab as starting points."""
    out = []
    try: names = sorted(os.listdir(conf['sim_root']))
    except OSError: return out
    for n in names:
        p = os.path.join(conf['sim_root'], n)
        if n.startswith(('_', '.')) or not os.path.isdir(p): continue
        rp = os.path.join(p, 'runs'); runs = []
        if os.path.isdir(rp): runs = sorted(x for x in os.listdir(rp) if not x.startswith('.') and os.path.isdir(os.path.join(rp, x)))[:60]
        out.append({'name': n[:80], 'runs': [r[:80] for r in runs]})
    return out[:20]


def library_base(conf, base):
    """A starting point chosen in the page, if it is a folder inside the library; else ''."""
    base = str(base or '').strip('/')
    if not base or '..' in base.split('/'): return ''
    root = os.path.realpath(conf['sim_root']); p = os.path.realpath(os.path.join(root, base))
    return base if p.startswith(root + os.sep) and os.path.isdir(p) and not base.startswith('_') else ''


def run_agent(conf, ws, user, text, session, tick=None, base=''):
    """One turn of Claude Code in ws. Returns {reply, session, usd, error}."""
    run = os.path.join(CONF_DIR, 'run'); os.makedirs(run, exist_ok=True)
    sp = os.path.join(run, 'settings.json'); wr(sp, json.dumps(agent_settings(conf, ws)))
    tmp = os.environ.get('TMPDIR') or '/tmp'
    # No secret in this environment: the sandboxed commands inherit it. Inside the sandbox the temporary directory is
    # /tmp/claude-<uid> (measured on the Mac mini, Claude Code 2.1.330): the matplotlib cache goes there.
    env = {'PATH': os.path.dirname(conf['claude_bin']) + ':/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin', 'HOME': HOME,
           'TMPDIR': tmp, 'LANG': 'en_US.UTF-8', 'MPLBACKEND': 'Agg', 'MPLCONFIGDIR': '/tmp/claude-%d/mpl' % os.getuid(),
           'PYTHONDONTWRITEBYTECODE': '1', 'USER': os.environ.get('USER', '')}
    msg = '[Message from the account "%s" through the Wako205 simulation chat]\n' % user
    if base: msg += ('[This conversation continues "%s" of the library: start from its notes, scripts and results, '
                     'and copy what you need into your working directory.]\n' % base)
    msg += text

    def once(sid):
        cmd = [conf['claude_bin'], '--bare', '-p', msg, '--output-format', 'json', '--permission-mode', 'dontAsk',
               '--tools', 'Bash', '--settings', sp, '--setting-sources', 'user', '--strict-mcp-config', '--model', conf['model'],
               '--max-budget-usd', str(conf['turn_budget_usd']), '--append-system-prompt', guide(conf, ws, user)]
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
    """Images written under out/ during this turn (shown in the chat), and the names of the other new files."""
    imgs, others = [], []
    base = os.path.join(ws, 'out')
    for root, _, names in os.walk(base):
        for n in names:
            p = os.path.join(root, n)
            try: st = os.stat(p)
            except OSError: continue
            if st.st_mtime < since - 2 or n.startswith('.'): continue
            rel = os.path.relpath(p, ws)
            if n.lower().endswith(('.png', '.jpg', '.jpeg')) and st.st_size <= conf['max_image_bytes']: imgs.append((st.st_mtime, rel, p))
            else: others.append({'name': rel, 'bytes': st.st_size})
    imgs.sort()
    keep = imgs[-conf['max_images']:]
    for _, rel, p in imgs[:-conf['max_images']] if len(imgs) > conf['max_images'] else []:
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


def handle(conf, job):
    thread, user = str(job['threadId']), str(job['username'])
    ws = workspace(conf, user, thread)
    log('turn', user, thread, repr(job.get('text', ''))[:80])
    t0 = time.time()

    def tick(sec):
        try: post(conf, {'action': 'sim_progress', 'threadId': thread, 'progress': 'Working, %d min' % (sec // 60) if sec >= 60 else 'Working'}, 30)
        except Exception as e: log('progress failed', repr(e))

    try:
        res = run_agent(conf, ws, user, job.get('text', ''), job.get('sessionId') or None, tick, library_base(conf, job.get('base')))
    except Exception as e:
        log('agent failed', repr(e)); res = {'reply': 'The simulation worker could not run this turn: %s' % e, 'session': job.get('sessionId'), 'usd': 0, 'error': True}
    files, others = collect(conf, ws, t0)
    try: g = gpu.scan(conf, ws, user, thread)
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
            lib = library_index(conf)                      # sent when it changed, and every 30 minutes
            if lib != lib_sent or time.time() - lib_at > 1800: body['library'] = lib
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
