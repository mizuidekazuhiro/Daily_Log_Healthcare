import assert from 'node:assert/strict';
import test from 'node:test';
import { handleLegacyRoute } from '../workers/src/legacy.ts';
import { executionDay, mealWindow } from '../workers/src/services/meal_policy.ts';
import { upsertHealthDailyPage } from '../workers/src/services/legacy_health_daily_service.ts';
import { stripJpegMetadata } from '../workers/src/services/private_meal_photo.ts';

const live = {
  PFC_MODE: 'LIVE', PFC_CUTOVER_DATE: '2028-01-01',
  NOTION_TOKEN: 'synthetic', HEALTH_API_KEY: 'synthetic', DAILY_LOG_DB_ID: 'daily', HEALTH_DB_ID: 'health',
  DROPBOX_CLIENT_ID: 'synthetic', DROPBOX_CLIENT_SECRET: 'synthetic', DROPBOX_ACCESS_TOKEN: 'synthetic',
  DROPBOX_REFRESH_TOKEN: 'synthetic', MEAL_PHOTOS_FOLDER_PATH: '/2028_meal',
};
const run = (body, env = live) => handleLegacyRoute(new Request('https://test.invalid/api/daily-log/meal-photos/run', {
  method: 'POST', headers: { Authorization: 'Bearer synthetic', 'Content-Type': 'application/json' },
  body: JSON.stringify(body),
}), env);

test('execution_date and date mean the same execution day, not the meal date', async () => {
  const date = '2028-03-01';
  assert.equal(executionDay({}), undefined);
  for (const input of [{ date }, { execution_date: date }, { date, execution_date: date }]) {
    const result = mealWindow(executionDay(input));
    assert.equal(result.targetDate, '2028-02-29');
    assert.equal(result.windowStartJst.toISOString(), '2028-02-28T20:00:00.000Z');
    assert.equal(result.windowEndJst.toISOString(), '2028-02-29T20:00:00.000Z');
  }
  for (const body of [null, [], { date: null }, { date, target_date: date }, { date: '' },
    { date: '2027-02-29' }, { execution_date: '2028-04-31' }, { execution_date: 123 },
    { date, execution_date: '2028-03-02' }]) {
    assert.equal((await run(body)).status, 400);
  }
});

test('LIVE legacy writes keep other measurements, skip nutrition-only payloads and never fall back to Daily Log', async () => {
  const writes = [];
  const stub = async (url, options) => {
    writes.push([url, JSON.parse(options.body)]);
    return { ok: true, json: { results: [{ id: 'synthetic' }] } };
  };
  const payload = { date: '2028-01-01', protein: 0, kcal: 120, carb: 8, fat: 1, source: 'test' };
  assert.equal((await upsertHealthDailyPage(live, payload, stub)).action, 'ignored');
  const mixed = { ...payload, weight: 65, sleep_duration_min: 450 };
  for (const env of [{ ...live, HEALTH_DB_ID: undefined }, { ...live, PFC_CUTOVER_DATE: undefined },
    { ...live, HEALTH_DB_ID: 'daily' }, { ...live, PFC_MODE: 'lvie' }]) assert.equal((await upsertHealthDailyPage(env, mixed, stub)).ok, false);
  assert.equal(writes.length, 0);
  const duplicate = await upsertHealthDailyPage(live, mixed, async (_, opts) => {
    assert.equal(JSON.parse(opts.body).page_size, 2);
    return { ok: true, json: { results: [{ id: 'a' }, { id: 'b' }] } };
  });
  assert.equal(duplicate.status, 409);
  assert.equal((await upsertHealthDailyPage(live, mixed, stub)).action, 'updated');
  assert.match(writes[0][0], /\/health\/query$/);
  assert.deepEqual(writes[1][1].properties, {
    Weight: { number: 65 }, 'Sleep Duration Min': { number: 450 }, Source: { select: { name: 'test' } },
  });
  for (const env of [{ ...live, PFC_MODE: 'OFF' }, { ...live, PFC_MODE: 'SHADOW' },
    { ...live, PFC_CUTOVER_DATE: '2028-01-02' }]) {
    assert.equal((await upsertHealthDailyPage(env, mixed, stub)).action, 'updated');
    assert.equal(writes.at(-1)[1].properties.Kcal.number, 120);
    assert.equal(writes.at(-1)[1].properties.Protein.number, 0);
  }
});

// Synthetic JPEG markers, including APP1, comment, entropy byte-stuffing and EOI.
const sample = new Uint8Array([255,216,255,225,0,5,71,80,83,255,254,0,3,65,255,218,0,2,10,255,0,11,255,217]);
const clean = new Uint8Array([255,216,255,218,0,2,10,255,0,11,255,217]);

test('metadata stripped, malformed previews refused', () => {
  assert.deepEqual(stripJpegMetadata(sample), clean);
  assert.throws(() => stripJpegMetadata(sample.slice(0, -2)));
  assert.throws(() => stripJpegMetadata(new Uint8Array([255,216,255,225,255,255])));
});

test('LIVE attaches one private preview, deduplicates after readback, and never creates a shared link', async t => {
  const calls = [], paths = [], events = [];
  let files = [], mode = 'ok', marked = 0;
  const upload = '12345678-1234-1234-1234-123456789abc';
  const file = { '.tag': 'file', id: 'id:fixture', rev: 'v1', name: 'sensitive.jpg' };
  const props = { '名前': { type: 'title' }, Date: { type: 'date' }, 'Target Date': { type: 'date' },
    'Meal Photos': { type: 'files' } };
  t.mock.method(console, 'log', (...args) => events.push(args));
  t.mock.method(globalThis, 'fetch', async (url, options) => {
    const path = new URL(url).pathname;
    calls.push(path);
    if (path === '/v1/databases/daily') return Response.json({ properties: props });
    if (path === '/v1/databases/daily/query') return Response.json({ results: [{ id: 'p' }] });
    if (path === '/v1/pages/p' && options.method === 'GET') {
      return Response.json({ properties: { 'Meal Photos': { type: 'files', files } } });
    }
    if (path === '/2/files/list_folder') {
      const folder = JSON.parse(options.body).path;
      paths.push(folder);
      return Response.json({ entries: folder === '/2028_meal' ? [
        { ...file, server_modified: '2028-12-31T19:59:59Z' },
        { ...file, id: 'id:next', server_modified: '2028-12-31T20:00:00Z' },
      ] : [], has_more: false });
    }
    if (path === '/2/files/get_thumbnail_v2') {
      if (mode === 'unsupported') return new Response('', { status: 409 });
      const file_metadata = { ...file, rev: mode === 'changed' ? 'v2' : file.rev };
      return new Response(sample, { headers: { 'Dropbox-API-Result': JSON.stringify({ file_metadata }) } });
    }
    if (path === '/v1/file_uploads') return Response.json({ id: upload });
    if (path.endsWith('/send')) {
      const photo = options.body.get('file');
      assert.match(photo.name, /^meal-[0-9a-f]{64}\.jpg$/);
      assert.deepEqual(new Uint8Array(await photo.arrayBuffer()), clean);
      return Response.json({ id: upload, status: 'uploaded' });
    }
    if (path === '/v1/pages/p' && options.method === 'PATCH') {
      const [item] = JSON.parse(options.body).properties['Meal Photos'].files;
      assert.deepEqual(item.file_upload, { id: upload });
      assert.equal(item.type, 'file_upload');
      files = [{ type: 'file', name: item.name, file: { url: 'https://signed.invalid/sensitive' } }];
      return Response.json({ id: 'p' });
    }
    throw new Error('Unexpected request');
  });
  const env = { ...live, MEAL_PHOTOS_MARK_WRITE: () => { marked++; } };
  const execution_date = '2029-01-01';
  const result = await (await run({ execution_date }, env)).json();
  assert.equal(result.target_date, '2028-12-31');
  assert.deepEqual(paths, ['/2028_meal', '/2029_meal']);
  assert.equal(result.added, 1);
  assert.ok(marked > 0);
  const second = await (await run({ date: execution_date }, env)).json();
  assert.equal(second.skipped, 1);
  assert.equal(second.added, 0);
  files = [];
  for (mode of ['unsupported', 'changed']) {
    assert.equal((await run({ execution_date }, env)).status, 502);
  }
  assert.equal(calls.filter(path => path === '/v1/file_uploads').length, 1);
  assert.equal(calls.some(path => path.includes('sharing/')), false);
  assert.doesNotMatch(JSON.stringify(events), /sensitive|id:fixture/);
});
