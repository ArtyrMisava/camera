import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { candidatesForCamera, resolveAutoCamera } from '../server/auto-rtsp.js';

const camera = { id: 'a', vendor: 'auto', host: '192.168.1.1', port: 8554, username: 'admin', password: 'secret', channel: 2, stream: 0 };
const seen = [];
const chosen = await resolveAutoCamera(camera, { stream: 1, probe: async (candidate, stream) => {
  seen.push([candidate.vendor, stream]);
  return { ok: candidate.vendor === 'optimus-prime' };
} });
assert.equal(chosen.vendor, 'optimus-prime');
assert.deepEqual(seen.map(([vendor]) => vendor), ['amatek-xmeye', 'optimus-ip-e', 'optimus-prime']);
assert(seen.every(([, stream]) => stream === 1));
assert(!candidatesForCamera({ ...camera, password: 'a&b' }).includes('amatek-xmeye'));
assert(!candidatesForCamera({ ...camera, password: 'a_b' }).includes('amatek-xmeye-underscore'));
let attempts = 0;
await assert.rejects(resolveAutoCamera(camera, { probe: async () => { attempts++; return { unauthorized: true }; } }), /авторизац/);
assert.equal(attempts, 3, 'repeated authentication failures must stop probing');
let transient401 = 0;
const after401 = await resolveAutoCamera(camera, { probe: async () => (++transient401 === 1 ? { unauthorized: true } : { ok: true }) });
assert.equal(after401.vendor, 'optimus-ip-e');
const controller = new AbortController();
await assert.rejects(resolveAutoCamera(camera, { signal: controller.signal, probe: async () => { controller.abort(); return { ok: true }; } }), /cancelled/);
await assert.rejects(resolveAutoCamera(camera, { probe: async () => ({ ok: false }) }), /не найден/);

// Exercise async server startup, candidate probing, HLS readiness, auth failure,
// and cancellation with deterministic mock binaries. Unix shebangs are used here.
if (process.platform !== 'win32') {
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'camera-auto-test-'));
  const probe = path.join(temp, 'ffprobe');
  const encoder = path.join(temp, 'ffmpeg');
  const attemptsFile = path.join(temp, 'attempts');
  fs.writeFileSync(probe, `#!/usr/bin/env node\nconst fs = require('fs');\nif (process.argv.includes('-h')) { console.log('  -timeout <int64> set timeout in microseconds'); process.exit(0); }\nconst url = process.argv.at(-1);\nfs.appendFileSync(process.env.TEST_ATTEMPTS, url + '\\n');\nif (url.includes('127.0.0.3')) { console.error('401 Unauthorized'); process.exit(1); }\nif (url.includes('127.0.0.4')) { setTimeout(() => process.exit(1), 60000); }\nelse if (url.includes('/avstream/channel=2/stream=')) { console.log('video'); }\nelse { process.exit(1); }\n`, { mode: 0o755 });
  fs.writeFileSync(encoder, `#!/usr/bin/env node\nconst fs = require('fs');\nconst dest = process.argv.at(-1);\nif (dest.endsWith('index.m3u8')) { fs.writeFileSync(dest, '#EXTM3U\\n'); setInterval(() => {}, 1000); }\nelse { process.exit(1); }\n`, { mode: 0o755 });
  const configFile = path.join(temp, 'cameras.json');
  fs.writeFileSync(configFile, JSON.stringify({ cameras: [] }));
  const listener = net.createServer();
  listener.listen(0, '127.0.0.1');
  await once(listener, 'listening');
  const port = listener.address().port;
  await new Promise((resolve) => listener.close(resolve));
  const processServer = spawn(process.execPath, ['--no-warnings', 'server/index.js'], {
    env: { ...process.env, HOST: '127.0.0.1', PORT: String(port), CAMERAS_CONFIG: configFile,
      DATA_DIR: path.join(temp, 'data'), FFMPEG_PATH: encoder, FFPROBE_PATH: probe, TEST_ATTEMPTS: attemptsFile },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let serverLog = '';
  processServer.stdout.on('data', (data) => { serverLog += data; });
  processServer.stderr.on('data', (data) => { serverLog += data; });
  let cookie = '';
  async function request(route, method = 'GET', body) {
    const res = await fetch(`http://127.0.0.1:${port}${route}`, { method,
      headers: { ...(cookie ? { cookie } : {}), ...(body ? { 'content-type': 'application/json' } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}) });
    const json = await res.json();
    return { res, json };
  }
  async function waitStatus(id, quality, status) {
    for (let i = 0; i < 100; i++) {
      const result = (await request('/api/status')).json.statuses.find((s) => s.id === id && s.quality === quality);
      if (result?.status === status) return result;
      await new Promise((r) => setTimeout(r, 100));
    }
    throw new Error(`Timed out waiting for ${status}: ${serverLog}`);
  }
  const payload = { addresses: ['127.0.0.2:1554'], port: 554, channel: 2, vendor: 'auto', username: 'admin', password: 'secret', path: '' };
  try {
    for (let i = 0; i < 100; i++) {
      try { await fetch(`http://127.0.0.1:${port}/api/session`); break; } catch { await new Promise((r) => setTimeout(r, 100)); }
    }
    const setup = await request('/api/setup', 'POST', { username: 'admin', password: 'test-password' });
    cookie = setup.res.headers.get('set-cookie').split(';')[0];
    const added = await request('/api/cameras', 'POST', payload);
    assert.equal(added.res.status, 201);
    const id = added.json.ids[0];
    const cameras = (await request('/api/cameras')).json.cameras;
    assert.equal(cameras[0].vendor, 'auto');
    assert.equal(cameras[0].rtsp, '');
    assert(!JSON.stringify(cameras).includes('secret'));
    assert(!fs.existsSync(attemptsFile), 'adding/thumbnail loop must not probe');
    const main = await request(`/api/stream/${id}/start?quality=main`);
    await waitStatus(id, 'main', 'live');
    const sub = await request(`/api/stream/${id}/start?quality=sub`);
    await waitStatus(id, 'sub', 'live');
    const attemptsText = fs.readFileSync(attemptsFile, 'utf8');
    assert(attemptsText.includes('127.0.0.2:1554/avstream/channel=2/stream=0.sdp'));
    assert(attemptsText.includes('127.0.0.2:1554/avstream/channel=2/stream=1.sdp'));
    await request('/api/stream/stop', 'POST', { token: main.json.token });
    await request('/api/stream/stop', 'POST', { token: sub.json.token });
    const unauthorized = await request('/api/cameras', 'POST', { ...payload, addresses: ['127.0.0.3'] });
    const badId = unauthorized.json.ids[0];
    const bad = await request(`/api/stream/${badId}/start`);
    const status = await waitStatus(badId, 'main', 'error');
    assert.match(status.error, /авторизац/);
    await new Promise((r) => setTimeout(r, 1000));
    assert.equal(fs.readFileSync(attemptsFile, 'utf8').split('\n').filter((line) => line.includes('127.0.0.3')).length, 3);
    assert(!JSON.stringify(status).includes('secret'));
    await request('/api/stream/stop', 'POST', { token: bad.json.token });
    const slow = await request('/api/cameras', 'POST', { ...payload, addresses: ['127.0.0.4'] });
    const slowId = slow.json.ids[0];
    const pending = await request(`/api/stream/${slowId}/start`);
    await waitStatus(slowId, 'main', 'starting');
    await request('/api/stream/stop', 'POST', { token: pending.json.token });
    await waitStatus(slowId, 'main', 'idle');
    assert(!serverLog.includes('secret'));
  } finally {
    processServer.kill('SIGTERM');
    if (processServer.exitCode === null) await once(processServer, 'exit');
    fs.rmSync(temp, { recursive: true, force: true });
  }
}
console.log('Automatic RTSP discovery, auth failure and cancellation: OK');
