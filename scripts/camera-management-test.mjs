import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { spawn } from 'node:child_process';
import { once } from 'node:events';

const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'camera-test-'));
const configFile = path.join(temp, 'cameras.json');
fs.writeFileSync(configFile, JSON.stringify({ server: {}, cameras: [{ id: 'demo', name: 'Demo', demo: true }] }));
const listener = net.createServer();
listener.listen(0, '127.0.0.1');
await once(listener, 'listening');
const port = listener.address().port;
await new Promise((resolve) => listener.close(resolve));
const proc = spawn(process.execPath, ['--no-warnings', 'server/index.js'], {
  env: { ...process.env, PORT: String(port), HOST: '127.0.0.1', DATA_DIR: path.join(temp, 'data'), CAMERAS_CONFIG: configFile },
  stdio: ['ignore', 'pipe', 'pipe'],
});
let log = '';
proc.stdout.on('data', (data) => { log += data; });
proc.stderr.on('data', (data) => { log += data; });
const url = `http://127.0.0.1:${port}`;
let cookie = '';
async function call(route, method = 'GET', body, session = cookie) {
  const response = await fetch(url + route, { method, headers: { ...(session ? { cookie: session } : {}), ...(body ? { 'content-type': 'application/json' } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
  const text = await response.text();
  return { response, json: text && response.headers.get('content-type')?.includes('json') ? JSON.parse(text) : null };
}
try {
  for (let i = 0; i < 100; i++) {
    try { await fetch(url + '/api/session'); break; } catch { await new Promise((r) => setTimeout(r, 100)); }
  }
  const setup = await call('/api/setup', 'POST', { username: 'admin', password: 'test-password', displayName: 'Admin' });
  assert.equal(setup.response.status, 200);
  cookie = setup.response.headers.get('set-cookie').split(';')[0];
  const viewer = await call('/api/users', 'POST', { username: 'viewer', password: 'viewer-password', role: 'viewer' });
  assert.equal(viewer.response.status, 200);
  const viewerLogin = await call('/api/login', 'POST', { username: 'viewer', password: 'viewer-password' }, '');
  const viewerCookie = viewerLogin.response.headers.get('set-cookie').split(';')[0];
  const payload = { addresses: ['192.168.1.10', '192.168.1.11:8554'], port: '554', channel: '1', vendor: 'generic', username: 'admin', password: 'secret.part', path: '/live' };
  assert.equal((await call('/api/cameras', 'POST', payload, '')).response.status, 401);
  assert.equal((await call('/api/cameras', 'POST', payload, viewerCookie)).response.status, 403);
  assert.equal((await call('/api/cameras', 'POST', { ...payload, path: '/{password}' })).response.status, 400);
  assert.equal((await call('/api/cameras', 'POST', { ...payload, addresses: ['192.168.1.10', 'bad:99999'] })).response.status, 400);
  assert.equal(JSON.parse(fs.readFileSync(configFile)).cameras.length, 1);
  const added = await call('/api/cameras', 'POST', payload);
  assert.equal(added.response.status, 201);
  assert.equal(added.json.ids.length, 2);
  const listed = await call('/api/cameras');
  const cameras = listed.json.cameras.filter((c) => added.json.ids.includes(c.id));
  assert.deepEqual(cameras.map((c) => c.port), [554, 8554]);
  assert(!JSON.stringify(listed.json).includes('secret'));
  const xmeye = await call('/api/cameras', 'POST', { ...payload, addresses: ['192.168.1.12'], vendor: 'amatek-xmeye', path: '' });
  assert.equal(xmeye.response.status, 201);
  assert(!JSON.stringify((await call('/api/cameras')).json).includes('secret'));
  await call(`/api/cameras/${xmeye.json.ids[0]}`, 'DELETE');
  for (const [vendor, fragment] of [
    ['optimus-prime', '/avstream/channel=1/stream=0.sdp'],
    ['optimus-ip-e', '/user=admin&password=***&channel=1&stream=0.sdp?'],
    ['optimus-ip-p-2mp', '/0'],
    ['optimus-ip-p-multimp', '/ch00/0'],
    ['amatek-ip', '/0'],
    ['amatek-xmeye-underscore', '/user=admin_password=***'],
  ]) {
    const created = await call('/api/cameras', 'POST', { ...payload, addresses: ['192.168.1.12:1554'], vendor, path: '' });
    assert.equal(created.response.status, 201, vendor);
    const list = await call('/api/cameras');
    const camera = list.json.cameras.find((c) => c.id === created.json.ids[0]);
    assert.equal(camera.vendor, vendor);
    assert.equal(camera.port, 1554);
    assert(camera.rtsp.includes(fragment), `${vendor}: ${camera.rtsp}`);
    assert(!JSON.stringify(camera).includes('secret'));
    const persisted = JSON.parse(fs.readFileSync(configFile)).cameras.find((c) => c.id === camera.id);
    assert.equal(persisted.vendor, vendor);
    await call(`/api/cameras/${created.json.ids[0]}`, 'DELETE');
  }
  for (const vendor of ['amatek-xmeye', 'amatek-xmeye-underscore', 'optimus-ip-e']) {
    assert.equal((await call('/api/cameras', 'POST', { ...payload, vendor, path: '', password: 'a&secret' })).response.status, 400);
  }
  assert.equal(JSON.parse(fs.readFileSync(configFile)).cameras.length, 3);
  assert.equal((await call(`/api/cameras/${added.json.ids[0]}`, 'DELETE', undefined, viewerCookie)).response.status, 403);
  assert.equal((await call(`/api/cameras/${added.json.ids[0]}`, 'DELETE')).response.status, 200);
  assert.equal(JSON.parse(fs.readFileSync(configFile)).cameras.length, 2);
  assert.equal((await call(`/api/cameras/${added.json.ids[0]}`, 'DELETE')).response.status, 404);
  assert.equal((await call('/hls/demo-main/index.m3u8', 'GET', undefined, '')).response.status, 401);
  const start = await call('/api/stream/demo/start?quality=main');
  assert.equal(start.response.status, 200);
  let playlist;
  for (let i = 0; i < 100; i++) {
    playlist = await call(start.json.url);
    if (playlist.response.ok) break;
    await new Promise((r) => setTimeout(r, 250));
  }
  assert.equal(playlist.response.status, 200, 'Demo HLS playlist did not start: ' + log);
  await call('/api/stream/stop', 'POST', { token: start.json.token });
  console.log('Camera management, authorization, persistence and demo HLS: OK');
} finally {
  proc.kill('SIGTERM');
  if (proc.exitCode === null) await once(proc, 'exit');
  fs.rmSync(temp, { recursive: true, force: true });
}
