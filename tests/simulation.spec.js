const { test, expect, login } = require('./support/backend');

const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';

/** A simulation backend in memory: the reply of the agent arrives at the first poll after `answer` is set. */
function simBackend(backend, opts = {}) {
  const s = { threads: {}, n: 0, worker: 'worker' in opts ? opts.worker : Date.now(), answer: null, approvals: [], library: opts.library || [] };
  backend.sim = true;
  backend.on('sim_list', () => ({ threads: Object.values(s.threads).map((t) => ({ id: t.id, username: t.username, title: t.title, state: t.state, updated: 1, base: t.base })), worker: s.worker, library: s.library }));
  backend.on('sim_send', (b) => {
    let t = b.threadId && s.threads[b.threadId];
    if (!t) { t = { id: 'th' + (++s.n), username: 'tester', title: b.text.slice(0, 60), state: 'idle', progress: '', messages: [], gpu: [], usd: 0, base: b.base || '' }; s.threads[t.id] = t; }
    t.messages.push({ role: 'user', text: b.text, at: Date.now() }); t.state = 'pending'; t.progress = 'Queued';
    return { thread: JSON.parse(JSON.stringify(t)), worker: s.worker };
  });
  backend.on('sim_get', (b) => {
    const t = s.threads[b.threadId];
    if (!t) return { ok: false, error: 'Conversation not found' };
    if (t.state === 'pending' && s.answer) { Object.assign(t, s.answer(t)); s.answer = null; }
    return { thread: JSON.parse(JSON.stringify(t)), worker: s.worker };
  });
  backend.on('sim_file', () => ({ data: PNG, type: 'image/png' }));
  backend.on('sim_admin', () => ({ worker: s.worker, users: 'axel, hxg', approvals: s.approvals, deciding: 0 }));
  backend.on('sim_approve', (b) => { s.approvals = s.approvals.filter((a) => a.id !== b.id); return {}; });
  return s;
}

test('the Simulation tab is shown only to accounts the administrator enabled', async ({ page, backend }) => {
  await login(page);
  await expect(page.locator('#tabSim')).toBeHidden();
  await page.click('#logoutBtn');
  simBackend(backend);
  await login(page);
  await expect(page.locator('#tabSim')).toBeVisible();
  await page.click('#logoutBtn');
  await expect(page.locator('#tabSim')).toBeHidden();
});

test('a request is sent, waits, and the reply arrives with its figure, files, cost and GPU request', async ({ page, backend }) => {
  const s = simBackend(backend);
  await login(page);
  await page.click('#tabSim');
  await expect(page.locator('#simWorker')).toHaveText('The simulation computer is online.');
  await expect(page.locator('#simMessages .notice')).toContainText('A new project: describe the simulation (geometry');
  await page.fill('#simPrompt', 'Absorption map of YIG 200 nm on GGG, 5.55 to 5.565 GHz');
  await page.click('#simSend');
  await expect(page.locator('#simStatus')).toHaveText('Queued...');
  await expect(page.locator('#simMessages .msg.user .bubble')).toHaveText('Absorption map of YIG 200 nm on GGG, 5.55 to 5.565 GHz');
  await expect(page.locator('#simPrompt')).toHaveValue('');
  expect(backend.callsOf('sim_send')[0].threadId).toBeUndefined();
  await expect(page.locator('#simThreads')).toHaveValue('th1');
  s.answer = () => ({ state: 'running', progress: 'Working, 3 min' });
  await expect(page.locator('#simStatus')).toHaveText('Working, 3 min...', { timeout: 8000 });
  s.threads.th1.state = 'pending';
  s.answer = (t) => ({ state: 'idle', progress: '', usd: 0.21,
    messages: t.messages.concat([{ role: 'assistant', text: 'FSR **3.50 MHz**, gap 1.0 MHz.', at: 2, seconds: 95, usd: 0.21,
      files: [{ name: 'out/map.png', id: 'f1' }], outputs: [{ name: 'out/V1a.npz', bytes: 1000 }] }]),
    gpu: [{ id: 'th1:xab', name: 'xab', est_cny: 26, budget_cny: 31.2, state: 'needs_approval', note: 'Waits for the owner.' },
          { id: 'th1:small', name: 'small', est_cny: 4.6, budget_cny: 5.52, state: 'dry_run', note: '' }] });
  const reply = page.locator('#simMessages .msg.assistant .bubble');
  await expect(reply.locator('.md strong')).toHaveText('3.50 MHz', { timeout: 8000 });
  await expect(reply.locator('img.simfig')).toHaveJSProperty('naturalWidth', 1);
  await expect(reply.locator('.meta').first()).toHaveText('Files in Google Drive:out/V1a.npz');
  await expect(reply.locator('.meta').last()).toHaveText('1 min 35 s$0.210');
  await expect(page.locator('#simStatus')).toHaveText('');
  await expect(page.locator('#simGpu tr').nth(1)).toHaveText('xab26.00 CNY31.20 CNYWaiting for approvalWaits for the owner.');
  await expect(page.locator('#simGpu tr').nth(2)).toContainText('Accepted (test mode, nothing submitted)');
  expect(backend.callsOf('sim_file')).toHaveLength(1);
  // A follow-up goes to the same conversation; New conversation starts another one.
  await page.fill('#simPrompt', 'Now at 0.37 T');
  await page.press('#simPrompt', 'Enter');
  await expect.poll(() => backend.callsOf('sim_send').length).toBe(2);
  expect(backend.callsOf('sim_send')[1]).toMatchObject({ threadId: 'th1', text: 'Now at 0.37 T' });
  await page.selectOption('#simThreads', '');
  await expect(page.locator('#simMessages .msg')).toHaveCount(0);
  await page.fill('#simPrompt', 'Another one');
  await page.click('#simSend');
  await expect(page.locator('#simThreads option')).toHaveText(['New conversation', 'Another one', 'Absorption map of YIG 200 nm on GGG, 5.55 to 5.565 GHz']);
  await expect(page.locator('#simProject option')).toHaveText(['New project']);
  await page.selectOption('#simThreads', 'th1');
  await expect(page.locator('#simMessages .msg')).toHaveCount(3);
  expect(backend.callsOf('sim_file')).toHaveLength(1);                         // the figure is not fetched again
});

test('an offline simulation computer and a refused message are reported', async ({ page, backend }) => {
  simBackend(backend, { worker: Date.now() - 3600e3 });
  await login(page);
  await page.click('#tabSim');
  await expect(page.locator('#simWorker')).toHaveText('The simulation computer is offline. Messages wait until it is back.');
  backend.on('sim_send', () => ({ ok: false, error: 'Monthly quota used up. Contact the administrator.' }));
  await page.fill('#simPrompt', 'Run');
  await page.click('#simSend');
  await expect(page.locator('#simStatus')).toHaveText('Monthly quota used up. Contact the administrator.');
  await expect(page.locator('#simPrompt')).toHaveValue('Run');                 // nothing is lost
});

test('the administrator approves a GPU request with a second click, or rejects it', async ({ page, backend }) => {
  backend.admin = true;
  const s = simBackend(backend);
  s.approvals = [{ id: 'th1:xab', threadId: 'th1', username: 'axel', title: 'XBY at 6 um', name: 'xab', est_cny: 26, budget_cny: 31.2, basis: '22.68 M cells x 495 ms/step', note: '' },
                 { id: 'th2:big', threadId: 'th2', username: 'hxg', title: 'Large box', name: 'big', est_cny: 50, budget_cny: 60, basis: 'measured', note: '' }];
  await login(page);
  await page.click('#tabAdmin');
  await expect(page.locator('#simAdminStatus')).toHaveText('The simulation computer is online. Accounts enabled besides administrators: axel, hxg');
  const row = page.locator('#simApprovals tr').nth(1);
  await expect(row).toContainText('axelXBY at 6 umxab26.00 CNY31.20 CNY22.68 M cells x 495 ms/step');
  await row.getByRole('button', { name: 'Approve' }).click();
  expect(backend.callsOf('sim_approve')).toHaveLength(0);                      // the first click only asks
  await row.getByRole('button', { name: 'Confirm 31.20 CNY' }).click();
  await expect.poll(() => backend.callsOf('sim_approve').length).toBe(1);
  expect(backend.callsOf('sim_approve')[0]).toMatchObject({ id: 'th1:xab', approve: true });
  await expect(page.locator('#simApprovals tr')).toHaveCount(2);
  await page.locator('#simApprovals').getByRole('button', { name: 'Reject' }).click();
  await expect.poll(() => backend.callsOf('sim_approve').length).toBe(2);
  expect(backend.callsOf('sim_approve')[1]).toMatchObject({ id: 'th2:big', approve: false });
  await expect(page.locator('#simApprovals')).toHaveText('No GPU request is waiting for approval.');
});

test('the Simulation tab in Chinese', async ({ page, backend }) => {
  const s = simBackend(backend);
  await login(page);
  await page.click('#langBtn');
  await expect(page.locator('#tabSim')).toHaveText('仿真');
  await page.click('#tabSim');
  await expect(page.locator('#simWorker')).toHaveText('仿真电脑在线。');
  await expect(page.locator('#simProject option').first()).toHaveText('新项目');
  await expect(page.locator('#simThreads option').first()).toHaveText('新会话');
  await expect(page.locator('label[for="simProject"]')).toHaveText('项目');
  await page.fill('#simPrompt', '继续 XAB，B = 10 mT');
  await page.click('#simSend');
  await expect(page.locator('#simStatus')).toHaveText('排队中...');
  s.answer = () => ({ state: 'running', progress: 'Working, 2 min' });
  await expect(page.locator('#simStatus')).toHaveText('运行中，2 分钟...', { timeout: 8000 });
  await expect(page.locator('#simMessages .msg.user .bubble')).toHaveText('继续 XAB，B = 10 mT');
});

test('work is organised by project: a new project, or a project of the library with its own conversations', async ({ page, backend }) => {
  const s = simBackend(backend, { library: [{ name: 'CoherentPhonon_Series', runs: ['C6_sweep'] }, { name: 'JPCM_Review_Sims', runs: ['L2_param', 'V1_single'] }] });
  s.threads.old = { id: 'old', username: 'tester', title: 'XAB at 12 mT', state: 'idle', progress: '', gpu: [], usd: 0, base: 'JPCM_Review_Sims/runs/L2_param',
                    messages: [{ role: 'user', text: 'XAB at 12 mT', at: 1 }, { role: 'assistant', text: 'Done.', at: 2 }] };
  await login(page);
  await page.click('#tabSim');
  await expect(page.locator('#simProject option')).toHaveText(['New project', 'CoherentPhonon_Series', 'JPCM_Review_Sims']);   // projects only, no runs
  await expect(page.locator('#simThreads option')).toHaveText(['New conversation']);
  await expect(page.locator('#simMessages .notice')).toContainText('A new project: describe the simulation');
  // A project of the library opens its most recent conversation.
  await page.selectOption('#simProject', 'JPCM_Review_Sims');
  await expect(page.locator('#simThreads option')).toHaveText(['New conversation', 'XAB at 12 mT']);
  await expect(page.locator('#simThreads')).toHaveValue('old');
  await expect(page.locator('#simMessages .status')).toHaveText('Continues the library project: JPCM_Review_Sims/runs/L2_param');
  await expect(page.locator('#simMessages .msg')).toHaveCount(2);
  await page.fill('#simPrompt', 'And 14 mT');
  await page.click('#simSend');
  await expect.poll(() => backend.callsOf('sim_send').length).toBe(1);
  expect(backend.callsOf('sim_send')[0]).toMatchObject({ threadId: 'old', text: 'And 14 mT' });
  expect(backend.callsOf('sim_send')[0].base).toBeUndefined();
  // A project without a conversation starts one that continues it.
  await page.selectOption('#simProject', 'CoherentPhonon_Series');
  await expect(page.locator('#simThreads option')).toHaveText(['New conversation']);
  await expect(page.locator('#simMessages .notice')).toContainText('This project continues: describe what to do next.');
  await page.fill('#simPrompt', 'Detuning sweep at 6 GHz');
  await page.click('#simSend');
  await expect.poll(() => backend.callsOf('sim_send').length).toBe(2);
  expect(backend.callsOf('sim_send')[1]).toMatchObject({ base: 'CoherentPhonon_Series', text: 'Detuning sweep at 6 GHz' });
  expect(backend.callsOf('sim_send')[1].threadId).toBeUndefined();
  await expect(page.locator('#simThreads option')).toHaveText(['New conversation', 'Detuning sweep at 6 GHz']);
  await expect(page.locator('#simThreads')).toHaveValue('th1');
  // A new project has no starting point.
  await page.selectOption('#simProject', '');
  await expect(page.locator('#simMessages .msg')).toHaveCount(0);
  await page.fill('#simPrompt', 'A new nanotube');
  await page.click('#simSend');
  await expect.poll(() => backend.callsOf('sim_send').length).toBe(3);
  expect(backend.callsOf('sim_send')[2].base).toBeUndefined();
  expect(backend.callsOf('sim_send')[2].threadId).toBeUndefined();
  await page.selectOption('#simProject', 'JPCM_Review_Sims');                       // back: the conversation of that project again
  await expect(page.locator('#simThreads')).toHaveValue('old');
  await expect(page.locator('#simMessages .msg')).toHaveCount(3);
});
