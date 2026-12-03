const fs = require('fs');
const path = require('path');
const { test, expect, login } = require('./support/backend');
const { makePaperPdf } = require('./support/media');

const CHINESE = { name: '大明故事.txt', mimeType: 'text/plain', buffer: fs.readFileSync(path.join(__dirname, 'fixtures', 'gb18030-book.txt')) };
const english = () => {
  const text = ['The Quiet Mill', ''].concat(...[1, 2, 3].map((c) => ['Chapter ' + c, ''].concat(Array.from({ length: 12 }, (_, k) => 'This is paragraph ' + k + ' of chapter ' + c + ' and it goes on for a while in the mill.\n')))).join('\n');
  return { name: 'mill.txt', mimeType: 'text/plain', buffer: Buffer.from(text) };
};

test('a Chinese book with English as audio language is translated chapter by chapter, then converted', async ({ page, backend }) => {
  backend.admin = true;                                                          // Microsoft voices are offered
  backend.on('audio_library', () => ({ items: [], ttsUsed: 0, ttsCap: 1030000, azReady: true, azUsed: 0, azCap: 500000 }));
  backend.on('translate', (b) => ({ translations: b.paras.map((p) => '[en] ' + p), detected: [], used: 100, cap: 2000000 }));
  backend.on('translate_revise', (b) => ({ result: { mode: 'trrevise', cost: 0.01, out: b.items.map((x) => '[claude] ' + x.src) } }));
  await login(page);
  await page.click('#tabAudio');
  await page.setInputFiles('#apdf', CHINESE);
  const rows = page.locator('#bookChapters label');
  await expect(rows).toHaveCount(3);
  await expect(page.locator('#alang')).toHaveValue('');
  await expect(page.locator('#alangNote')).toHaveText('');
  await page.selectOption('#avoice', 'az:zh-CN-YunxiNeural').catch(() => {});
  await page.selectOption('#alang', 'en');
  await expect(page.locator('#alangNote')).toContainText('The selected chapters are translated first, then read aloud.');
  await expect(page.locator('#alangRevise')).toBeChecked();
  expect(await page.locator('#avoice').inputValue()).not.toMatch(/^az:zh/);      // a voice that speaks English
  await rows.nth(0).locator('input').check();
  await rows.nth(2).locator('input').check();
  await page.click('#audioBtn');
  await expect(page.locator('#audioStatus')).toContainText('Started.', { timeout: 20000 });
  const start = backend.callsOf('audio_start')[0];
  expect(start.kind).toBe('book');
  expect(start.selected).toEqual([0, 1]);                                        // only the translated chapters are stored
  expect(start.chapters).toHaveLength(2);
  expect(start.chapters[0].text).toMatch(/^\[claude\] /);
  expect(start.chapters[0].text).toContain('第1章');
  expect(start.chapters[1].text).toContain('这是第3章的第29段');
  expect(start.chapters[1].text).not.toContain('第2章');
  expect(start.chapters.map((c) => c.title)).toEqual(['[en] 第一章 磨坊', '[en] 第三章 远桥']);
  expect(start.title).toBe('大明故事 (English)');
  expect(start.target).toBeUndefined();
  backend.callsOf('translate').forEach((c) => expect(c.to).toBe('en'));
  expect(backend.callsOf('translate_revise')).toHaveLength(2);                   // one per chapter; the titles are not revised
});

test('without the Claude revision the Azure translation is read', async ({ page, backend }) => {
  backend.on('translate', (b) => ({ translations: b.paras.map((p) => 'English text of ' + p.length + ' characters.'), detected: [], used: 100, cap: 2000000 }));
  await login(page);
  await page.click('#tabAudio');
  await page.setInputFiles('#apdf', CHINESE);
  await expect(page.locator('#bookChapters label')).toHaveCount(3);
  await page.selectOption('#alang', 'en');
  await page.uncheck('#alangRevise');
  await page.locator('#bookChapters label').nth(1).locator('input').check();
  await page.click('#audioBtn');
  await expect(page.locator('#audioStatus')).toContainText('Started.', { timeout: 20000 });
  const start = backend.callsOf('audio_start')[0];
  expect(start.chapters).toHaveLength(1);
  expect(start.chapters[0].text).toMatch(/^English text of \d+ characters\./);
  expect(start.chapters[0].title).toBe('English text of 6 characters.');
  expect(backend.callsOf('translate_revise')).toHaveLength(0);
});

test('a document already in the audio language is not translated', async ({ page, backend }) => {
  await login(page);
  await page.click('#tabAudio');
  await page.setInputFiles('#apdf', english());
  await expect(page.locator('#bookChapters label')).toHaveCount(3);
  await page.selectOption('#alang', 'en');
  await expect(page.locator('#alangNote')).toHaveText('The document is already in this language: nothing is translated.');
  await expect(page.locator('#alangReviseRow')).toBeHidden();
  await page.locator('#bookChapters label').nth(2).locator('input').check();
  await page.click('#audioBtn');
  await expect(page.locator('#audioStatus')).toContainText('Started.');
  const start = backend.callsOf('audio_start')[0];
  expect(start.chapters).toHaveLength(3);                                        // the whole book is stored, as before
  expect(start.selected).toEqual([2]);
  expect(start.title).toBe('The Quiet Mill');
  expect(backend.callsOf('translate')).toHaveLength(0);
  // The same book into Chinese is translated.
  await page.setInputFiles('#apdf', english());
  await expect(page.locator('#bookChapters label')).toHaveCount(3);
  await page.selectOption('#alang', 'zh-Hans');
  await expect(page.locator('#alangNote')).toContainText('translated first');
});

test('the audio language in Chinese', async ({ page, backend }) => {
  await login(page);
  await page.click('#langBtn');
  await page.click('#tabAudio');
  await expect(page.locator('label[for="alang"]')).toHaveText('音频语言');
  await expect(page.locator('#alang option').first()).toHaveText('与文档相同');
});

test('a paper with another audio language: the server writes the script in it, and an older server is reported', async ({ page, backend }) => {
  await login(page);
  await page.click('#tabAudio');
  const pdf = { name: 'paper.pdf', mimeType: 'application/pdf', buffer: await makePaperPdf() };
  await page.setInputFiles('#apdf', pdf);
  await expect(page.locator('#kindLine')).toContainText('Detected: scientific paper.');
  await page.selectOption('#alang', 'en');
  await expect(page.locator('#alangNote')).toHaveText('The document is already in this language: nothing is translated.');
  await page.selectOption('#alang', 'ja');
  await expect(page.locator('#alangNote')).toHaveText('Claude writes the listening script in this language.');
  await expect(page.locator('#alangReviseRow')).toBeHidden();
  await page.click('#audioBtn');                                                  // a server from before the option: no 'target' in its reply
  await expect(page.locator('#audioStatus')).toContainText('the server does not offer another audio language for papers yet');
  expect(backend.callsOf('audio_start')[0]).toMatchObject({ kind: 'paper', target: 'ja' });
  expect(backend.callsOf('translate')).toHaveLength(0);
  backend.on('audio_start', (b) => ({ id: 'new2', jobId: 'job-new2', target: b.target }));
  await page.setInputFiles('#apdf', pdf);
  await expect(page.locator('#kindLine')).toContainText('Detected: scientific paper.');
  await page.click('#audioBtn');
  await expect(page.locator('#audioStatus')).toContainText('Started.');
  await expect(page.locator('#audioStatus')).not.toContainText('does not offer');
  expect(backend.callsOf('audio_start')[1].target).toBe('ja');
});
