"""Tests of the simulation worker with a fake backend and a fake Claude Code. Run: python3 -m unittest sim_worker/test_worker.py"""
import base64, http.server, json, os, stat, sys, tempfile, threading, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu, worker

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys, time
a = sys.argv[1:]
json.dump({'argv': a, 'env': dict(os.environ), 'cwd': os.getcwd()}, open('.fake_call.json', 'w'))
if os.environ.get('FAKE_MODE') == 'crash' or (os.path.exists('.crash_on_resume') and '--resume' in a):
    sys.stderr.write('No conversation found with session ID'); sys.exit(1)
assert a[a.index('--output-format') + 1] == 'stream-json' and '--verbose' in a
def ev(**e): print(json.dumps(dict(e, session_id='sess-1')), flush=True)
ev(type='system', subtype='init')
ev(type='assistant', message={'content': [{'type': 'text', 'text': 'Reading.'}, {'type': 'tool_use', 'name': 'Bash',
   'input': {'command': 'cd "/lib/X"; cat session-notes.md', 'description': 'Read the project notes'}}]})
if os.path.exists('.slow'): time.sleep(3)
ev(type='user', message={'content': [{'type': 'tool_result', 'content': 'x' * 100000}]})
open('out/spectrum.png', 'wb').write(b'\x89PNG fake')
open('out/data.json', 'w').write('{}')
if os.path.exists('.make_request'):
    os.makedirs('job_a', exist_ok=True); open('job_a/run.sh', 'w').write('echo hi')
    json.dump(json.load(open('.make_request')), open('gpu_requests/a.json', 'w'))
ev(type='result', subtype='success', is_error=False, result='Done: FSR 3.50 MHz.', total_cost_usd=0.0421)
'''


class Backend(http.server.BaseHTTPRequestHandler):
    calls, queue, decisions = [], [], []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        Backend.calls.append(body)
        r = {'ok': True}
        if body.get('worker') != 'S' * 40: r = {'ok': False, 'error': 'Not allowed'}
        elif body['action'] == 'sim_claim':
            r['job'] = Backend.queue.pop(0) if Backend.queue else None
            r['decisions'] = Backend.decisions; Backend.decisions = []
        out = json.dumps(r).encode()
        self.send_response(200); self.send_header('Content-Length', str(len(out))); self.end_headers(); self.wfile.write(out)

    def log_message(self, *a): pass


class Case(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.root = os.path.join(self.d, 'My Drive', 'lib'); os.makedirs(self.root)
        self.confdir = os.path.join(self.d, 'conf'); os.makedirs(self.confdir)
        fake = os.path.join(self.d, 'claude'); open(fake, 'w').write(FAKE_CLAUDE); os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        self.srv = http.server.HTTPServer(('127.0.0.1', 0), Backend)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        Backend.calls, Backend.queue, Backend.decisions = [], [], []
        open(os.path.join(self.confdir, 'worker_secret'), 'w').write('S' * 40)
        json.dump({'backend_url': 'https://x', 'sim_root': self.root, 'claude_bin': fake}, open(os.path.join(self.confdir, 'config.json'), 'w'))
        worker.CONF_DIR = self.confdir
        self.conf = worker.load_conf(); self.conf['backend_url'] = 'http://127.0.0.1:%d/' % self.srv.server_port
        os.environ['SUANLI_API_KEY'] = 'gpu-secret'; os.environ['ANTHROPIC_API_KEY'] = 'claude-secret'

    def tearDown(self): self.srv.shutdown()

    def turn(self, thread='t1', user='axel', text='Run V1a', session=None):
        worker.handle(self.conf, {'threadId': thread, 'username': user, 'text': text, 'sessionId': session})
        return [c for c in Backend.calls if c['action'] == 'sim_report'][-1]

    def request(self, ws, name, est, files=('job_a/run.sh',)):
        os.makedirs(os.path.join(ws, 'job_a'), exist_ok=True); open(os.path.join(ws, 'job_a', 'run.sh'), 'w').write('echo')
        json.dump({'files': list(files), 'command': 'bash job_a/run.sh', 'est_cny': est, 'est_hours': est / 3.25,
                   'basis': 'cells x steps x measured ms per step'}, open(os.path.join(ws, 'gpu_requests', name + '.json'), 'w'))

    def test_turn_reports_reply_session_cost_and_figures(self):
        r = self.turn()
        self.assertEqual((r['reply'], r['sessionId'], r['usd'], r['error']), ('Done: FSR 3.50 MHz.', 'sess-1', 0.0421, False))
        self.assertEqual([f['name'] for f in r['files']], ['out/spectrum.png'])
        self.assertEqual(base64.b64decode(r['files'][0]['data']), b'\x89PNG fake')
        self.assertEqual([o['name'] for o in r['outputs']], ['out/data.json'])
        self.assertEqual(r['folder'], os.path.join('_service', 'threads', 'axel', 't1'))

    def test_agent_runs_bare_with_bash_only_in_the_sandbox_and_sees_no_secret(self):
        self.turn(session='old')
        ws = worker.workspace(self.conf, 'axel', 't1')
        call = json.load(open(os.path.join(ws, '.fake_call.json')))
        a = call['argv']
        self.assertEqual(os.path.realpath(call['cwd']), os.path.realpath(ws))
        for flag in ('--bare', '--strict-mcp-config'): self.assertIn(flag, a)
        self.assertEqual(a[a.index('--setting-sources') + 1], 'user')              # settings written into the folder are not read
        self.assertEqual(a[a.index('--tools') + 1], 'Bash')
        self.assertEqual(a[a.index('--permission-mode') + 1], 'dontAsk')
        self.assertEqual(a[a.index('--resume') + 1], 'old')
        self.assertIn('account "axel"', a[a.index('-p') + 1])
        self.assertIn(self.root, a[a.index('--append-system-prompt') + 1])
        self.assertNotIn('{{', a[a.index('--append-system-prompt') + 1])
        s = json.load(open(a[a.index('--settings') + 1]))['sandbox']
        self.assertEqual((s['enabled'], s['failIfUnavailable'], s['allowUnsandboxedCommands']), (True, True, False))
        self.assertEqual((s['filesystem']['denyRead'], s['filesystem']['allowRead'], s['network']['allowedDomains']), (['~/'], [self.root], []))
        self.assertFalse([k for k, v in call['env'].items() if 'secret' in v or 'KEY' in k or 'SUANLI' in k])

    def test_a_session_that_cannot_be_resumed_starts_again(self):
        ws = worker.workspace(self.conf, 'axel', 't1'); open(os.path.join(ws, '.crash_on_resume'), 'w').write('')
        r = self.turn(session='gone')
        self.assertEqual((r['reply'], r['sessionId']), ('Done: FSR 3.50 MHz.', 'sess-1'))

    def test_a_failed_agent_is_reported_as_an_error(self):
        os.environ['FAKE_MODE'] = 'crash'
        try:
            self.conf_env = None
            orig = worker.subprocess.Popen
            worker.subprocess.Popen = lambda cmd, **kw: orig(cmd, **dict(kw, env=dict(kw['env'], FAKE_MODE='crash')))
            r = self.turn()
        finally:
            worker.subprocess.Popen = orig; del os.environ['FAKE_MODE']
        self.assertTrue(r['error']); self.assertIn('No conversation found', r['reply'])

    def test_gpu_request_within_30_cny_is_accepted_without_approval(self):
        ws = worker.workspace(self.conf, 'axel', 't1')
        json.dump({'files': ['job_a/run.sh'], 'command': 'bash job_a/run.sh', 'est_cny': 4.6, 'basis': 'cells x steps x 157 ms/step'}, open(os.path.join(ws, '.make_request'), 'w'))
        r = self.turn()
        self.assertEqual([(j['name'], j['est_cny'], j['budget_cny'], j['state']) for j in r['gpu']], [('a', 4.6, 5.52, 'dry_run')])
        self.assertEqual(r['approvals'], [])
        self.assertEqual(json.load(open(os.path.join(ws, 'gpu_requests', 'a.state.json')))['state'], 'dry_run')

    def test_gpu_budget_above_30_cny_waits_for_the_owner_and_approval_raises_the_limit(self):
        ws = worker.workspace(self.conf, 'axel', 't1'); self.request(ws, 'big', 26)          # budget 31.2
        g = gpu.scan(self.conf, ws, 'axel', 't1')
        self.assertEqual([(j['id'], j['state']) for j in g['approvals']], [('t1:big', 'needs_approval')])
        self.assertEqual(gpu.decide(self.conf, {'id': 't1:big', 'ok': True}, ws)['state'], 'dry_run')
        self.assertEqual(gpu.load(self.conf)['threads']['t1']['limit'], 31.2)
        self.request(ws, 'more', 1)                                                           # beyond the approved amount again
        self.assertEqual(gpu.scan(self.conf, ws, 'axel', 't1')['approvals'][0]['name'], 'more')
        self.assertEqual(gpu.decide(self.conf, {'id': 't1:more', 'ok': False}, ws)['state'], 'rejected')
        self.assertIsNone(gpu.decide(self.conf, {'id': 't1:more', 'ok': True}, ws))           # decided once

    def test_the_30_cny_limit_counts_the_whole_conversation_and_each_conversation_separately(self):
        ws = worker.workspace(self.conf, 'axel', 't1')
        for n in ('j1', 'j2', 'j3'): self.request(ws, n, 10)                                  # budgets 12 + 12 + 12
        self.assertEqual([j['state'] for j in gpu.scan(self.conf, ws, 'axel', 't1')['jobs']], ['dry_run', 'dry_run', 'needs_approval'])
        ws2 = worker.workspace(self.conf, 'axel', 't2'); self.request(ws2, 'j1', 10)
        self.assertEqual([j['state'] for j in gpu.scan(self.conf, ws2, 'axel', 't2')['jobs']], ['dry_run'])

    def test_monthly_cap_of_the_service(self):
        self.conf['gpu']['monthly_cap_cny'] = 20
        ws = worker.workspace(self.conf, 'axel', 't1'); self.request(ws, 'j1', 10); self.request(ws, 'j2', 10)
        g = gpu.scan(self.conf, ws, 'axel', 't1')
        self.assertEqual([j['state'] for j in g['jobs']], ['dry_run', 'needs_approval']); self.assertIn('monthly cap', g['jobs'][1]['note'])

    def test_invalid_requests_are_refused(self):
        ws = worker.workspace(self.conf, 'axel', 't1')
        open(os.path.join(self.d, 'secret.txt'), 'w').write('x')
        self.request(ws, 'outside', 1, files=('../../../../../secret.txt',)); self.request(ws, 'free', 0)
        open(os.path.join(ws, 'gpu_requests', 'broken.json'), 'w').write('{')
        g = gpu.scan(self.conf, ws, 'axel', 't1')
        self.assertEqual({j['name']: j['state'] for j in g['jobs']}, {'outside': 'invalid', 'free': 'invalid', 'broken': 'invalid'})
        self.assertEqual(gpu.committed(gpu.load(self.conf)), 0)

    def make_library(self):
        """Two projects as in mumax_Sim_KM, with a summary and the all-projects briefing."""
        summ = ('<html><head><title>JPCM_Review_Sims: project summary (2026-12-03)</title></head><body><h1>JPCM</h1>'
                '<h2>Timeline and status</h2><h3>CPU items: 9 of 9 = 100 %</h3><img src="data:image/png;base64,AAAA">'
                '<h3>Required GPU items: 3 of 5 = 60 %</h3><h3>Decisions</h3><h2>Results</h2></body></html>')
        for d in ('JPCM_Review_Sims/runs/L2_param', 'CoherentPhonon_Series', '_service/threads', '.hidden', 'x y'):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        open(os.path.join(self.root, 'JPCM_Review_Sims', 'PROJECT_SUMMARY.html'), 'w').write(summ)
        open(os.path.join(self.root, 'JPCM_Review_Sims', 'session-notes.md'), 'w').write('# Session Notes\n')
        open(os.path.join(self.root, 'ALL_PROJECTS_BRIEFING.html'), 'w').write(
            '<h2>1. JPCM_Review_Sims: 78 %</h2><h2>2. CoherentPhonon_Series: 75 % before submission</h2>')
        open(os.path.join(self.root, 'notes.md'), 'w').close()

    def test_library_index_reads_projects_progress_and_briefing(self):
        self.make_library()
        lib = worker.library_index(self.conf)
        self.assertEqual([p['name'] for p in lib['projects']], ['CoherentPhonon_Series', 'JPCM_Review_Sims'])
        j = lib['projects'][1]
        self.assertEqual((j['title'], j['progress'], j['overall'], j['notes']),
                         ('JPCM_Review_Sims: project summary (2026-12-03)', ['CPU items: 9 of 9 = 100 %', 'Required GPU items: 3 of 5 = 60 %'], '78 %', True))
        c = lib['projects'][0]
        self.assertEqual((c['title'], c['progress'], c['overall'], c['notes']), ('', [], '75 % before submission', False))
        self.assertGreater(lib['briefing']['updated'], 0)

    def test_a_project_turn_writes_the_project_only_with_permission(self):
        self.make_library()
        pdir = os.path.join(self.root, 'JPCM_Review_Sims')
        worker.handle(self.conf, {'threadId': 't9', 'username': 'axel', 'text': 'Continue', 'sessionId': None, 'project': 'JPCM_Review_Sims', 'write': False})
        call = json.load(open(os.path.join(worker.workspace(self.conf, 'axel', 't9'), '.fake_call.json')))
        a = call['argv']; fs = json.load(open(a[a.index('--settings') + 1]))['sandbox']['filesystem']
        self.assertNotIn('allowWrite', fs)                                          # read only: the conversation folder only
        self.assertIn('[Project "JPCM_Review_Sims" (%s)]' % pdir, a[a.index('-p') + 1])
        g = a[a.index('--append-system-prompt') + 1]
        self.assertIn('read only: the project folder is read only for this account', g); self.assertNotIn('{{', g)
        worker.handle(self.conf, {'threadId': 't1', 'username': 'Wako', 'text': 'Continue', 'sessionId': None, 'project': 'JPCM_Review_Sims', 'write': True, 'admin': True})
        call = json.load(open(os.path.join(worker.workspace(self.conf, 'Wako', 't1'), '.fake_call.json')))
        a = call['argv']; fs = json.load(open(a[a.index('--settings') + 1]))['sandbox']['filesystem']
        self.assertEqual(fs['allowWrite'], [pdir, os.path.join(self.root, 'session-notes.md'), os.path.join(self.root, 'ALL_PROJECTS_BRIEFING.html')])
        self.assertEqual(os.path.realpath(call['cwd']), os.path.realpath(worker.workspace(self.conf, 'Wako', 't1')))   # never the project folder
        self.assertIn('write: you work directly in the project folder', a[a.index('--append-system-prompt') + 1])

    def test_a_new_project_folder_is_created_only_for_its_owner(self):
        r = self.turn(thread='t2', user='axel', text='Start')                        # no project: plain conversation
        self.assertFalse(r['error'])
        worker.handle(self.conf, {'threadId': 't3', 'username': 'axel', 'text': 'Plan it', 'sessionId': None, 'project': 'Nanotube_SW'})
        r = [c for c in Backend.calls if c['action'] == 'sim_report'][-1]
        self.assertTrue(r['error']); self.assertIn('was not found', r['reply'])
        self.assertFalse(os.path.exists(os.path.join(self.root, 'Nanotube_SW')))
        worker.handle(self.conf, {'threadId': 't3', 'username': 'axel', 'text': 'Plan it', 'sessionId': None, 'project': 'Nanotube_SW', 'create': True, 'write': True})
        notes = open(os.path.join(self.root, 'Nanotube_SW', 'session-notes.md')).read()
        self.assertIn('## Current state', notes); self.assertIn('created through the Wako205 simulation platform by the account "axel"', notes)
        call = json.load(open(os.path.join(worker.workspace(self.conf, 'axel', 't3'), '.fake_call.json')))
        self.assertIn('created for this conversation', call['argv'][call['argv'].index('-p') + 1])
        for bad in ('../conf', 'a', '_service', 'x y', 'Nanotube_SW/runs'):
            self.assertEqual(worker.project_dir(self.conf, bad), '')
        worker.handle(self.conf, {'threadId': 't4', 'username': 'axel', 'text': 'x', 'sessionId': None, 'project': '../conf', 'create': True})
        self.assertIn('is not valid', [c for c in Backend.calls if c['action'] == 'sim_report'][-1]['reply'])

    def test_gpu_request_with_files_in_the_project_folder(self):
        self.make_library()
        pdir = os.path.join(self.root, 'JPCM_Review_Sims'); ws = worker.workspace(self.conf, 'Wako', 't1')
        os.makedirs(os.path.join(pdir, 'runs', 'X'), exist_ok=True); open(os.path.join(pdir, 'runs', 'X', 'run.sh'), 'w').write('echo')
        json.dump({'files': ['runs/X/run.sh'], 'command': 'bash runs/X/run.sh', 'est_cny': 4.6, 'basis': 'cells x steps x measured ms'},
                  open(os.path.join(ws, 'gpu_requests', 'x.json'), 'w'))
        self.assertEqual(gpu.scan(self.conf, ws, 'Wako', 't1', [pdir, ws])['jobs'][0]['state'], 'dry_run')
        json.dump({'files': ['runs/X/run.sh'], 'command': 'bash runs/X/run.sh', 'est_cny': 4.6, 'basis': 'cells x steps x measured ms'},
                  open(os.path.join(ws, 'gpu_requests', 'y.json'), 'w'))
        self.assertEqual(gpu.scan(self.conf, ws, 'Wako', 't1', [ws])['jobs'][1]['state'], 'invalid')   # read only: not from the project

    def test_pages_in_the_show_folder_are_sent(self):
        ws = worker.workspace(self.conf, 'axel', 't1')
        open(os.path.join(ws, 'out', 'prerun_v1.html'), 'w').write('<html>prerun</html>')
        r = self.turn()
        self.assertEqual(sorted(f['name'] for f in r['files']), ['out/prerun_v1.html', 'out/spectrum.png'])

    def test_the_page_sees_the_current_step_of_the_agent(self):
        ws = worker.workspace(self.conf, 'axel', 't1'); open(os.path.join(ws, '.slow'), 'w').write('')
        self.conf['progress_s'] = 0
        r = self.turn()
        self.assertEqual(r['reply'], 'Done: FSR 3.50 MHz.')
        steps = [c['progress'] for c in Backend.calls if c['action'] == 'sim_progress']
        self.assertIn('Working, step 1: Read the project notes', steps)

    def test_step_and_progress_texts(self):
        self.assertEqual(worker.step_text({'command': 'ls', 'description': 'List the runs.'}), 'List the runs')
        self.assertEqual(worker.step_text({'command': 'cd "/lib/A B"; python3 /lib/A B/x.py && ls'}, '/lib'), 'python3 A B/x.py && ls')
        self.assertEqual(worker.step_text({'command': 'cd /lib && grep -r absorb /lib'}, '/lib'), 'grep -r absorb library')
        long = worker.step_text({'description': 'word ' * 30})
        self.assertLessEqual(len(long), 70); self.assertTrue(long.endswith('word'))
        self.assertEqual(worker.progress_text(30, 0, ''), 'Working')
        self.assertEqual(worker.progress_text(30, 2, 'Read notes'), 'Working, step 2: Read notes')
        self.assertEqual(worker.progress_text(185, 23, 'Test the run'), 'Working, 3 min, step 23: Test the run')

    def test_an_older_project_summary_is_used_when_project_summary_html_is_missing(self):
        self.make_library()
        cp = os.path.join(self.root, 'CoherentPhonon_Series')
        open(os.path.join(cp, 'summary.html'), 'w').write('<title>not a project summary</title>')
        open(os.path.join(cp, 'PROJECT_SUMMARY_C5.html'), 'w').write('<title>C5</title>')
        os.utime(os.path.join(cp, 'PROJECT_SUMMARY_C5.html'), (1e9, 1e9))
        open(os.path.join(cp, 'PROJECT_SUMMARY_C6.html'), 'w').write('<title>C6 summary</title><h3>Runs: 4 of 5 = 80 %</h3>')
        self.assertEqual(os.path.basename(worker.summary_path(cp)), 'PROJECT_SUMMARY_C6.html')
        c = worker.library_index(self.conf)['projects'][0]
        self.assertEqual((c['name'], c['title'], c['progress']), ('CoherentPhonon_Series', 'C6 summary', ['Runs: 4 of 5 = 80 %']))
        worker.handle(self.conf, {'threadId': 't5', 'username': 'Wako', 'text': 'continue', 'sessionId': None,
                                  'project': 'CoherentPhonon_Series', 'write': True, 'admin': True})
        a = json.load(open(os.path.join(worker.workspace(self.conf, 'Wako', 't5'), '.fake_call.json')))['argv']
        self.assertIn('its summary: `PROJECT_SUMMARY_C6.html`', a[a.index('--append-system-prompt') + 1])
        open(os.path.join(cp, 'PROJECT_SUMMARY.html'), 'w').write('<title>New</title>')       # the standard name wins
        self.assertEqual(worker.library_index(self.conf)['projects'][0]['title'], 'New')
        self.assertEqual(worker.summary_path(os.path.join(self.root, 'JPCM_Review_Sims', 'runs')), '')

    def test_a_new_summary_gets_its_drive_id_once_google_drive_has_uploaded_it(self):
        self.make_library()
        ids = {'n': 0}

        def drive_id(path):
            ids['n'] += 1
            return '' if ids['n'] <= 2 else '1c0W1QMyAJ9U3NeI2VBOqTnAJUpF5NN0Q'   # summary and briefing: not uploaded yet
        orig, orig_retry = worker._drive_id, worker.SID_RETRY_S
        worker._drive_id = drive_id
        try:
            worker.SID_RETRY_S = 3600
            self.assertEqual(worker.library_index(self.conf)['projects'][1]['sid'], '')
            self.assertEqual(worker.library_index(self.conf)['projects'][1]['sid'], '')        # not asked again at once
            self.assertEqual(ids['n'], 2)
            worker.SID_RETRY_S = 0
            lib = worker.library_index(self.conf)
            self.assertEqual((lib['projects'][1]['sid'], lib['briefing']['sid']), ('1c0W1QMyAJ9U3NeI2VBOqTnAJUpF5NN0Q',) * 2)
            n = ids['n']; worker.library_index(self.conf)
            self.assertEqual(ids['n'], n)                                                    # a known id is kept
        finally:
            worker._drive_id, worker.SID_RETRY_S = orig, orig_retry

    def test_cloud_only_project_files_are_downloaded_before_the_turn(self):
        self.make_library()
        pdir = os.path.join(self.root, 'JPCM_Review_Sims')
        for n, size in (('big.npz', 300), ('notes.md', 10), ('huge.npz', 10 ** 9)):
            open(os.path.join(pdir, n), 'wb').write(b'x' * min(size, 1000))
        cloud = {os.path.join(pdir, n) for n in ('big.npz', 'notes.md', 'huge.npz')}
        sizes = {os.path.join(pdir, 'big.npz'): 300, os.path.join(pdir, 'notes.md'): 10, os.path.join(pdir, 'huge.npz'): 10 ** 9}
        real = os.lstat

        class St:
            def __init__(self, s, p): self.s, self.p = s, p
            def __getattr__(self, k):
                if k == 'st_flags': return worker.DATALESS if self.p in cloud else 0
                if k == 'st_size' and self.p in sizes: return sizes[self.p]
                return getattr(self.s, k)
        opened = []
        real_open = open

        def fake_open(p, *a, **kw):
            if p in cloud: opened.append(os.path.basename(p)); cloud.discard(p)      # reading downloads it
            return real_open(p, *a, **kw)
        worker.os.lstat = lambda p: St(real(p), p)
        worker.open = fake_open
        try:
            self.assertEqual([os.path.basename(p) for p in worker.cloud_only(pdir, 200000000)], ['notes.md', 'big.npz'])
            worker.handle(self.conf, {'threadId': 't6', 'username': 'Wako', 'text': 'continue', 'sessionId': None,
                                      'project': 'JPCM_Review_Sims', 'write': True})
        finally:
            worker.os.lstat = real; del worker.open
        self.assertEqual(opened, ['notes.md', 'big.npz'])                               # smallest first, not the 1 GB file
        self.assertIn('Downloading 2 project files from Google Drive', [c['progress'] for c in Backend.calls if c['action'] == 'sim_progress'])
        self.assertEqual(worker.cloud_only(pdir, 1 << 30), [])                         # nothing is flagged on this system
        self.assertTrue(worker.download(os.path.join(pdir, 'notes.md')))
        self.assertFalse(worker.download(os.path.join(pdir, 'missing.md')))
        if sys.platform != 'darwin': self.assertFalse(worker.allow_downloads())

    def test_folder_names(self):
        self.assertEqual(worker.safe_name('user_1-a'), 'user_1-a')
        self.assertRegex(worker.safe_name('../x y'), r'^___x_y-[0-9a-f]{8}$')
        self.assertNotEqual(worker.safe_name('a/b'), worker.safe_name('a b'))

    def test_a_wrong_secret_is_an_error(self):
        self.conf['secret'] = 'wrong'
        with self.assertRaises(RuntimeError): worker.post(self.conf, {'action': 'sim_claim'})


if __name__ == '__main__':
    unittest.main()
