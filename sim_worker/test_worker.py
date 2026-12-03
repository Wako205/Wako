"""Tests of the simulation worker with a fake backend and a fake Claude Code. Run: python3 -m unittest sim_worker/test_worker.py"""
import base64, http.server, json, os, stat, sys, tempfile, threading, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu, worker

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
json.dump({'argv': a, 'env': dict(os.environ), 'cwd': os.getcwd()}, open('.fake_call.json', 'w'))
if os.environ.get('FAKE_MODE') == 'crash' or (os.path.exists('.crash_on_resume') and '--resume' in a):
    sys.stderr.write('No conversation found with session ID'); sys.exit(1)
open('out/spectrum.png', 'wb').write(b'\x89PNG fake')
open('out/data.json', 'w').write('{}')
if os.path.exists('.make_request'):
    os.makedirs('job_a', exist_ok=True); open('job_a/run.sh', 'w').write('echo hi')
    json.dump(json.load(open('.make_request')), open('gpu_requests/a.json', 'w'))
print(json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': 'Done: FSR 3.50 MHz.',
                  'session_id': 'sess-1', 'total_cost_usd': 0.0421}))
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

    def test_library_index_and_starting_point(self):
        for d in ('JPCM/runs/L2_param', 'JPCM/runs/V1_single', 'JPCM/code', 'Coherent', '_service/threads', '.hidden'):
            os.makedirs(os.path.join(self.root, d))
        open(os.path.join(self.root, 'notes.md'), 'w').close()
        self.assertEqual(worker.library_index(self.conf), [{'name': 'Coherent', 'runs': []}, {'name': 'JPCM', 'runs': ['L2_param', 'V1_single']}])
        self.assertEqual(worker.library_base(self.conf, 'JPCM/runs/L2_param'), 'JPCM/runs/L2_param')
        for bad in ('', '../conf', 'JPCM/../../conf', 'missing', '_service', 'notes.md'): self.assertEqual(worker.library_base(self.conf, bad), '')
        worker.handle(self.conf, {'threadId': 't9', 'username': 'axel', 'text': 'B = 10 mT', 'sessionId': None, 'base': 'JPCM/runs/L2_param'})
        call = json.load(open(os.path.join(worker.workspace(self.conf, 'axel', 't9'), '.fake_call.json')))
        self.assertIn('continues "JPCM/runs/L2_param" of the library', call['argv'][call['argv'].index('-p') + 1])
        Backend.queue.append(None); Backend.calls.clear()
        sys.argv.append('--once')
        try: worker.CONF_DIR = self.confdir; orig = worker.load_conf; worker.load_conf = lambda: self.conf; worker.main()
        finally: worker.load_conf = orig; sys.argv.remove('--once')
        self.assertEqual(Backend.calls[0]['library'][1]['runs'], ['L2_param', 'V1_single'])

    def test_folder_names(self):
        self.assertEqual(worker.safe_name('user_1-a'), 'user_1-a')
        self.assertRegex(worker.safe_name('../x y'), r'^___x_y-[0-9a-f]{8}$')
        self.assertNotEqual(worker.safe_name('a/b'), worker.safe_name('a b'))

    def test_a_wrong_secret_is_an_error(self):
        self.conf['secret'] = 'wrong'
        with self.assertRaises(RuntimeError): worker.post(self.conf, {'action': 'sim_claim'})


if __name__ == '__main__':
    unittest.main()
