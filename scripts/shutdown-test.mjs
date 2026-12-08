import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { spawn } from 'node:child_process';
import { once } from 'node:events';

const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'camera-shutdown-'));
const config = path.join(temp, 'cameras.json');
fs.writeFileSync(config, JSON.stringify({ cameras: [{ id: 'demo', name: 'Demo', demo: true }] }));
const env = { ...process.env, HOST: '127.0.0.1', CAMERAS_CONFIG: config, DATA_DIR: path.join(temp, 'data') };
const pidFile = path.join(temp, 'children');
if (process.platform !== 'win32') {
  const ffmpeg = path.join(temp, 'ffmpeg');
  fs.writeFileSync(ffmpeg, `#!/usr/bin/env node\nconst fs = require('fs');\nif (process.argv.includes('-h')) { console.log(' -stimeout <int> timeout in microseconds'); process.exit(0); }\nfs.appendFileSync(process.env.TEST_CHILDREN, process.pid + '\\n');\nsetInterval(() => {}, 1000);\n`, { mode: 0o755 });
  env.FFMPEG_PATH = ffmpeg;
  env.TEST_CHILDREN = pidFile;
}
const listener = net.createServer();
listener.listen(0, '127.0.0.1');
await once(listener, 'listening');
const port = listener.address().port;
await new Promise((resolve) => listener.close(resolve));
env.PORT = String(port);
const proc = spawn(process.execPath, ['--no-warnings', 'server/index.js'], { env, stdio: ['ignore', 'pipe', 'pipe'] });
const exited = once(proc, 'exit');
let log = '';
proc.stdout.on('data', (data) => { log += data; });
proc.stderr.on('data', (data) => { log += data; });
const url = `http://127.0.0.1:${port}`;
let adminCookie = '';
async function request(route, { method = 'GET', body, cookie = adminCookie, origin } = {}) {
  const headers = { ...(cookie ? { cookie } : {}), ...(body ? { 'content-type': 'application/json' } : {}), ...(origin ? { origin } : {}) };
  const response = await fetch(url + route, { method, headers, ...(body ? { body: JSON.stringify(body) } : {}) });
  return { response, json: await response.json() };
}
try {
  for (let i = 0; i < 100; i++) {
    try { await fetch(url + '/api/session'); break; } catch { await new Promise((r) => setTimeout(r, 100)); }
  }
  const setup = await request('/api/setup', { method: 'POST', body: { username: 'admin', password: 'admin-password' } });
  adminCookie = setup.response.headers.get('set-cookie').split(';')[0];
  const viewer = await request('/api/users', { method: 'POST', body: { username: 'viewer', password: 'viewer-password', role: 'viewer' } });
  assert.equal(viewer.response.status, 200);
  const login = await request('/api/login', { method: 'POST', body: { username: 'viewer', password: 'viewer-password' }, cookie: '' });
  const viewerCookie = login.response.headers.get('set-cookie').split(';')[0];
  const post = { method: 'POST', body: {}, origin: url };
  assert.equal((await request('/api/shutdown', { ...post, cookie: '' })).response.status, 401);
  assert.equal((await request('/api/shutdown', { ...post, cookie: viewerCookie })).response.status, 403);
  assert.equal((await request('/api/shutdown', { ...post, origin: 'http://evil.example' })).response.status, 403);
  assert.equal((await request('/api/shutdown', { ...post, origin: '' })).response.status, 403);
  assert.equal((await request('/api/stream/demo/start')).response.status, 200);
  let pids = [];
  if (process.platform !== 'win32') {
    for (let i = 0; i < 100; i++) {
      if (fs.existsSync(pidFile)) pids = fs.readFileSync(pidFile, 'utf8').trim().split('\n').filter(Boolean).map(Number);
      if (pids.length >= 2) break; // snapshot process and live stream process
      await new Promise((r) => setTimeout(r, 50));
    }
    assert(pids.length >= 2, `Expected both snapshot and stream processes: ${log}`);
  }
  const result = await request('/api/shutdown', post);
  assert.equal(result.response.status, 200);
  assert.deepEqual(result.json, { ok: true });
  const [code] = await exited;
  assert.equal(code, 0, log);
  for (const pid of pids) {
    assert.throws(() => process.kill(pid, 0), (error) => error.code === 'ESRCH', `Child ${pid} survived shutdown`);
  }
  await assert.rejects(fetch(url + '/api/session'));
  console.log('Local admin shutdown, access checks and child process cleanup: OK');
} finally {
  if (proc.exitCode === null && proc.signalCode === null) proc.kill('SIGTERM');
  await exited;
  fs.rmSync(temp, { recursive: true, force: true });
}
