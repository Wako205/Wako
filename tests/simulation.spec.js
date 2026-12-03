const { test, expect, login } = require('./support/backend');

const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==';
const SUMMARY = '<html><head><title>JPCM_Review_Sims: project summary</title></head><body><h1 id="h">JPCM_Review_Sims: project summary</h1></body></html>';
const b64 = (s) => Buffer.from(s, 'utf8').toString('base64');

const PROJECTS = [
  { name: 'CoherentPhonon_Series', title: 'CoherentPhonon_Series: project summary (2026-12-03)', overall: '75 % before submission',
    progress: ['Manuscript results: 7 of 7 = 100 %', 'Tier 1, before submission: 0.5 of 3 = 17 %'], updated: Date.parse('2026-12-03T06:18:00Z'), summary: true, owner: '', write: true },
  { name: 'JPCM_Review_Sims', title: 'JPCM_Review_Sims: project summary (2026-12-03)', overall: '78 %',
    progress: ['CPU items: 9 of 9 = 100 %', 'Required GPU items: 3 of 5 = 60 %'], updated: Date.parse('2026-12-03T06:18:00Z'), summary: true, owner: '', write: true },
];

/** The simulation platform in memory: one conversation per project; the reply of the agent arrives at the first poll after `answer` is set. */
function simBackend(backend, opts = {}) {
  const s = { threads: {}, n: 0, worker: 'worker' in opts ? opts.worker : Date.now(), host: 'host' in opts ? opts.host : 'Wakos-Mac-Mini',
              answer: null, approvals: [], projects: JSON.parse(JSON.stringify(opts.projects || PROJECTS)) };
  backend.sim = true;
  const view = (t) => JSON.parse(JSON.stringify(t));
  backend.on('sim_list', () => ({ projects: s.projects, briefing: true, worker: s.worker, host: s.host,
    threads: Object.values(s.threads).map((t) => ({ id: t.id, username: t.username, title: t.title, state: t.state, updated: t.updated || 1, project: t.project })) }));
  backend.on('sim_send', (b) => {
    let t = b.threadId && s.threads[b.threadId];
    if (!t && b.newProject) {
      if (s.projects.some((p) => p.name === b.newProject)) return { ok: false, error: 'A project with this name exists already.' };
      s.projects.push({ name: b.newProject, title: '', overall: '', progress: [], updated: 0, summary: false, owner: 'tester', write: true, pending: true });
    } else if (!t) {
      if (!s.projects.some((p) => p.name === b.project)) return { ok: false, error: 'Project not found.' };
      t = Object.values(s.threads).find((x) => x.project === b.project);
    }
    if (!t) {
      const project = b.newProject || b.project;
      t = { id: 'th' + (++s.n), username: 'tester', title: project, project, state: 'idle', progress: '', messages: [], gpu: [], usd: 0 };
      s.threads[t.id] = t;
    }
    t.messages.push({ role: 'user', text: b.text, at: Date.now() }); t.state = 'pending'; t.progress = 'Queued'; t.updated = Date.now();
    return { thread: view(t), worker: s.worker, host: s.host };
  });
  backend.on('sim_get', (b) => {
    const t = s.threads[b.threadId];
    if (!t) return { ok: false, error: 'Conversation not found' };
    if (t.state === 'pending' && s.answer) { Object.assign(t, s.answer(t)); s.answer = null; }
    return { thread: view(t), worker: s.worker, host: s.host };
  });
  backend.on('sim_summary', (b) => ({ html: b.briefing ? '<h1>All projects</h1>' : b.project === 'JPCM_Review_Sims' ? SUMMARY : null, updated: 1 }));
  backend.on('sim_file', (b) => (b.id === 'p1' ? { data: b64('<html><body><h1>Pre-run review v1</h1></body></html>'), type: 'text/html' } : { data: PNG, type: 'image/png' }));
  backend.on('sim_admin', () => ({ worker: s.worker, host: s.host, users: 'Wako', approvals: s.approvals, deciding: 0 }));
  backend.on('sim_approve', (b) => { s.approvals = s.approvals.filter((a) => a.id !== b.id); return {}; });
  return s;
}

test('the Simulation tab is shown only to the account the server allows', async ({ page, backend }) => {
  await login(page);
  await expect(page.locator('#tabSim')).toBeHidden();
  await page.click('#logoutBtn');
  simBackend(backend);
  await login(page);
  await expect(page.locator('#tabSim')).toBeVisible();
  await page.click('#logoutBtn');
  await expect(page.locator('#tabSim')).toBeHidden();
});

test('the projects show their progress, and the simulation computer a green dot while it is connected', async ({ page, backend }) => {
  simBackend(backend);
  await login(page);
  await page.click('#tabSim');
  await expect(page.locator('#simWorker')).toHaveText('Wakos-Mac-Mini is online');
  await expect(page.locator('#simWorker')).toHaveClass(/\bon\b/);
  expect(await page.locator('#simWorker .dot').evaluate((d) => getComputedStyle(d).backgroundColor)).toBe('rgb(46, 157, 74)');
  const cards = page.locator('#simProjects .simcard');
  await expect(cards).toHaveCount(2);
  await expect(cards.nth(1).locator('.nm')).toHaveText('JPCM_Review_Sims');
  await expect(cards.nth(1).locator('.ov')).toHaveText('78 %');
  await expect(cards.nth(1).locator('.simprog')).toHaveText(['CPU items: 9 of 9 (100 %)', 'Required GPU items: 3 of 5 (60 %)']);
  expect(await cards.nth(1).locator('.simprog .bar i').nth(1).evaluate((i) => i.style.width)).toBe('60%');
  await expect(cards.nth(0).locator('.simprog').nth(1)).toHaveText('Tier 1, before submission: 0.5 of 3 (17 %)');
  await expect(page.locator('#simProj')).toBeHidden();
  // The briefing of all projects opens in front of the page and closes with Escape.
  await page.click('#simBrief');
  await expect(page.locator('#simPage')).toBeVisible();
  await expect(page.locator('#simPageName')).toHaveText('ALL_PROJECTS_BRIEFING.html');
  await expect(page.frameLocator('#simPageFrame').locator('h1')).toHaveText('All projects');
  expect(await page.locator('#simPageFrame').getAttribute('sandbox')).toBe('allow-scripts allow-popups');
  await page.keyboard.press('Escape');
  await expect(page.locator('#simPage')).toBeHidden();
});

test('an offline simulation computer has a grey dot', async ({ page, backend }) => {
  simBackend(backend, { worker: Date.now() - 3600e3 });
  await login(page);
  await page.click('#tabSim');
  await expect(page.locator('#simWorker')).toHaveText('Wakos-Mac-Mini is offline: messages wait until it is back.');
  await expect(page.locator('#simWorker')).not.toHaveClass(/\bon\b/);
  expect(await page.locator('#simWorker .dot').evaluate((d) => getComputedStyle(d).backgroundColor)).toBe('rgb(158, 158, 158)');
});

test('choosing a project works on it directly: one conversation, its summary, figures, pages, cost and GPU requests', async ({ page, backend }) => {
  const s = simBackend(backend);
  await login(page);
  await page.click('#tabSim');
  await page.locator('#simProjects .simcard').nth(1).click();
  await expect(page.locator('#simProj')).toBeVisible();
  await expect(page.locator('#simHome')).toBeHidden();
  await expect(page.locator('#simTitle')).toHaveText('JPCM_Review_Sims');
  await expect(page.locator('#simInfo .simprog')).toHaveCount(2);
  await expect(page.locator('#simMessages .notice')).toContainText('it reads the notes and the summary of this project first');
  expect(await page.locator('select#simThreads, select#simProject').count()).toBe(0);          // no conversation list
  // The summary of the project is shown in the page, read from Google Drive; full screen on request; it can be hidden.
  await expect(page.frameLocator('#simSumFrame').locator('#h')).toHaveText('JPCM_Review_Sims: project summary');
  expect(await page.locator('#simSumFrame').getAttribute('sandbox')).toBe('allow-scripts allow-popups');
  await expect(page.locator('#simSumBtn')).toHaveText('Hide summary');
  await page.click('#simSumBig');
  await expect(page.frameLocator('#simPageFrame').locator('#h')).toHaveText('JPCM_Review_Sims: project summary');
  await expect(page.locator('#simPageName')).toHaveText('JPCM_Review_Sims / PROJECT_SUMMARY.html');
  await page.click('#simPageClose');
  await expect(page.locator('#simPage')).toBeHidden();
  await page.click('#simSumBtn');
  await expect(page.locator('#simSumPanel')).toBeHidden();
  await expect(page.locator('#simSumBtn')).toHaveText('Show summary');
  await page.click('#simSumBtn');
  await expect(page.locator('#simSumPanel')).toBeVisible();
  const sums = () => backend.callsOf('sim_summary').filter((c) => c.project === 'JPCM_Review_Sims').length;
  expect(sums()).toBe(1);                                                                    // shown again from this session's copy
  // A message goes to this project.
  await page.fill('#simPrompt', 'continue');
  await page.click('#simSend');
  await expect(page.locator('#simStatus')).toHaveText('Queued...');
  expect(backend.callsOf('sim_send')[0]).toMatchObject({ project: 'JPCM_Review_Sims', text: 'continue' });
  expect(backend.callsOf('sim_send')[0].threadId).toBeUndefined();
  s.answer = () => ({ state: 'running', progress: 'Working, 3 min' });
  await expect(page.locator('#simStatus')).toHaveText('Working, 3 min...', { timeout: 8000 });
  s.threads.th1.state = 'pending';
  s.answer = () => ({ state: 'running', progress: 'Working, 4 min, step 23: Run the fake-backend test' });   // the agent's current step
  await expect(page.locator('#simStatus')).toHaveText('Working, 4 min, step 23: Run the fake-backend test...', { timeout: 8000 });
  s.threads.th1.state = 'pending';
  s.answer = (t) => ({ state: 'idle', progress: '', usd: 0.21,
    messages: t.messages.concat([{ role: 'assistant', text: 'Notes loaded: session-notes.md, PROJECT_SUMMARY.html.\n\nO1 box: **Lx 4.14 um**.', at: 2, seconds: 95, usd: 0.21,
      files: [{ name: 'out/map.png', id: 'f1' }, { name: 'out/prerun_v1.html', id: 'p1' }], outputs: [{ name: 'out/O1.npz', bytes: 1000 }] }]),
    gpu: [{ id: 'th1:xab', name: 'xab', est_cny: 26, budget_cny: 31.2, state: 'needs_approval', note: 'Waits for the owner.' }] });
  const reply = page.locator('#simMessages .msg.assistant .bubble');
  await expect(reply.locator('.md strong')).toHaveText('Lx 4.14 um', { timeout: 8000 });
  await expect.poll(sums).toBe(2);                                                           // read again after the reply
  await expect(reply.locator('img.simfig')).toHaveJSProperty('naturalWidth', 1);
  await expect(reply.locator('.meta').last()).toHaveText('1 min 35 s$0.210');
  await expect(page.locator('#simGpu tr').nth(1)).toHaveText('xab26.00 CNY31.20 CNYWaiting for approvalWaits for the owner.');
  await reply.getByRole('button', { name: 'Open prerun_v1.html' }).click();
  await expect(page.frameLocator('#simPageFrame').locator('h1')).toHaveText('Pre-run review v1');
  await page.click('#simPageClose');
  // A follow-up continues the same conversation.
  await page.fill('#simPrompt', 'Now 12 mT');
  await page.press('#simPrompt', 'Enter');
  await expect.poll(() => backend.callsOf('sim_send').length).toBe(2);
  expect(backend.callsOf('sim_send')[1]).toMatchObject({ threadId: 'th1', text: 'Now 12 mT' });
  // Back to the projects and in again: the same conversation opens.
  await page.click('#simBack');
  await expect(page.locator('#simHome')).toBeVisible();
  await page.locator('#simProjects .simcard').nth(1).click();
  await expect(page.locator('#simMessages .msg')).toHaveCount(3);
  expect(backend.callsOf('sim_file').filter((c) => c.id === 'f1')).toHaveLength(1);       // the figure is not fetched again
  // The other project has its own conversation.
  await page.click('#simBack');
  await page.locator('#simProjects .simcard').nth(0).click();
  await expect(page.locator('#simMessages .msg')).toHaveCount(0);
  await expect(page.locator('#simSumBtn')).toBeVisible();
  await expect(page.locator('#simSumState')).toHaveText('This project has no PROJECT_SUMMARY.html yet.');
});

test('a new project gets a name and starts its own conversation', async ({ page, backend }) => {
  simBackend(backend);
  await login(page);
  await page.click('#tabSim');
  await page.click('#simNewBtn');
  await expect(page.locator('#simTitle')).toHaveText('New project');
  await expect(page.locator('#simNewName')).toBeFocused();
  await expect(page.locator('#simSumBtn')).toBeHidden();
  await expect(page.locator('#simMessages .notice')).toContainText('Describe the new project');
  await page.fill('#simPrompt', 'Spin waves in a Ni nanotube');
  await page.fill('#simNewName', '1 bad name');
  await page.click('#simSend');
  await expect(page.locator('#simStatus')).toHaveText('Project name: 3 to 40 letters, digits, _ or -, starting with a letter.');
  expect(backend.callsOf('sim_send')).toHaveLength(0);
  await page.fill('#simNewName', 'JPCM_Review_Sims');
  await page.click('#simSend');
  await expect(page.locator('#simStatus')).toHaveText('A project with this name exists already.');
  await page.fill('#simNewName', 'Nanotube_SW');
  await page.click('#simSend');
  await expect(page.locator('#simTitle')).toHaveText('Nanotube_SW');
  await expect(page.locator('#simNewRow')).toBeHidden();
  expect(backend.callsOf('sim_send')[1]).toMatchObject({ newProject: 'Nanotube_SW', text: 'Spin waves in a Ni nanotube' });
  await page.click('#simBack');
  await expect(page.locator('#simProjects .simcard .nm')).toHaveText(['CoherentPhonon_Series', 'JPCM_Review_Sims', 'Nanotube_SW']);
  await expect(page.locator('#simProjects .simcard').nth(2).locator('.up').first()).toHaveText('New: the folder is created with the first reply.');
});

test('the administrator approves a GPU request with a second click, or rejects it', async ({ page, backend }) => {
  backend.admin = true;
  const s = simBackend(backend);
  s.approvals = [{ id: 'th1:xab', threadId: 'th1', username: 'Wako', title: 'JPCM_Review_Sims', name: 'xab', est_cny: 26, budget_cny: 31.2, basis: '22.68 M cells x 495 ms/step', note: '' },
                 { id: 'th2:big', threadId: 'th2', username: 'Wako', title: 'CoherentPhonon_Series', name: 'big', est_cny: 50, budget_cny: 60, basis: 'measured', note: '' }];
  await login(page);
  await page.click('#tabAdmin');
  await expect(page.locator('#simAdminStatus')).toHaveText('The simulation computer is online. Accounts that see the Simulation tab: Wako');
  const row = page.locator('#simApprovals tr').nth(1);
  await expect(row).toContainText('WakoJPCM_Review_Simsxab26.00 CNY31.20 CNY22.68 M cells x 495 ms/step');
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
  await expect(page.locator('#simWorker')).toHaveText('Wakos-Mac-Mini 在线');
  await expect(page.locator('#simHome h2')).toHaveText('项目');
  await expect(page.locator('#simNewBtn')).toHaveText('新项目');
  await expect(page.locator('#simProjects .simcard').nth(1).locator('.simprog').first()).toHaveText('CPU items: 9 of 9 (100 %)');   // the project's own words
  await page.locator('#simProjects .simcard').nth(1).click();
  await expect(page.locator('#simTitle')).toHaveText('JPCM_Review_Sims');
  await expect(page.locator('#simSumBtn')).toHaveText('隐藏总结');
  await expect(page.locator('#simSumBig')).toHaveText('全屏');
  await page.fill('#simPrompt', '继续');
  await page.click('#simSend');
  await expect(page.locator('#simStatus')).toHaveText('排队中...');
  s.answer = () => ({ state: 'running', progress: 'Working, 2 min' });
  await expect(page.locator('#simStatus')).toHaveText('运行中，2 分钟...', { timeout: 8000 });
  const next = (progress) => { s.threads.th1.state = 'pending'; s.answer = () => ({ state: 'running', progress }); };
  next('Working, step 4: Read the project notes');
  await expect(page.locator('#simStatus')).toHaveText('运行中，第 4 步：Read the project notes...', { timeout: 8000 });
  next('Working, 3 min, step 12: Test the run');
  await expect(page.locator('#simStatus')).toHaveText('运行中，3 分钟，第 12 步：Test the run...', { timeout: 8000 });
  next('Downloading 5 project files from Google Drive');
  await expect(page.locator('#simStatus')).toHaveText('正在从 Google Drive 下载 5 个项目文件...', { timeout: 8000 });
  await expect(page.locator('#simMessages .msg.user .bubble')).toHaveText('继续');
});

test('the projects on a phone: one column, buttons large enough to tap', async ({ page, backend }) => {
  simBackend(backend);
  await page.setViewportSize({ width: 390, height: 844 });
  await login(page);
  await page.click('#tabSim');
  const cards = page.locator('#simProjects .simcard');
  await expect(cards).toHaveCount(2);
  const [a, b] = [await cards.nth(0).boundingBox(), await cards.nth(1).boundingBox()];
  expect(b.y).toBeGreaterThan(a.y + a.height - 1);                               // stacked
  expect(a.width).toBeLessThanOrEqual(390);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  for (const id of ['#simNewBtn', '#simBrief']) expect((await page.locator(id).boundingBox()).height).toBeGreaterThanOrEqual(44);
  await cards.nth(1).click();
  await expect(page.locator('#simSumFrame')).toBeVisible();
  for (const id of ['#simBack', '#simSumBtn', '#simSumBig', '#simSend']) expect((await page.locator(id).boundingBox()).height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});

test('a server from before the projects is reported instead of an empty list', async ({ page, backend }) => {
  simBackend(backend);
  backend.on('sim_list', () => ({ threads: [], worker: Date.now(), library: [{ name: 'JPCM_Review_Sims', runs: ['L2_param'] }] }));
  await login(page);
  await page.click('#tabSim');
  await expect(page.locator('#simHomeStatus')).toHaveText('The server does not list projects yet: it needs its update.');
});
