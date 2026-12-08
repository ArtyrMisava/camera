import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { once } from 'node:events';

const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'camera-onvif-test-'));
const config = path.join(temp, 'cameras.json');
fs.writeFileSync(config, JSON.stringify({ cameras: [{ id: 'cam', name: 'Camera', host: '127.0.0.1', port: 554, username: 'admin', password: 'camera-secret', enabled: false }] }));
const calls = [];
let ntp = 'old.example';
let fromDHCP = false;
let mode = 'Manual';
let failTime = false;
let ignoreNtp = false;
let missingTimezone = false;
const camera = http.createServer((req, res) => {
  let body = '';
  req.on('data', (chunk) => { body += chunk; });
  req.on('end', () => {
    const op = body.match(/<(?:[\w-]+:)?(GetSystemDateAndTime|GetServices|GetCapabilities|GetDeviceInformation|GetNTP|SetNTP|SetSystemDateAndTime)(?:\s|\/|>)/)?.[1];
    calls.push({ op, body });
    let result;
    switch (op) {
      case 'GetSystemDateAndTime': result = `<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:DateTimeType>${mode}</tt:DateTimeType><tt:DaylightSavings>false</tt:DaylightSavings>${missingTimezone ? '' : '<tt:TimeZone><tt:TZ>UTC0</tt:TZ></tt:TimeZone>'}<tt:UTCDateTime><tt:Time><tt:Hour>12</tt:Hour><tt:Minute>30</tt:Minute><tt:Second>1</tt:Second></tt:Time><tt:Date><tt:Year>2026</tt:Year><tt:Month>12</tt:Month><tt:Day>8</tt:Day></tt:Date></tt:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>`; break;
      case 'GetServices': res.writeHead(500); res.end('Not supported'); return;
      case 'GetCapabilities': result = `<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Device><tt:XAddr>http://other.invalid:9999/onvif/device_service</tt:XAddr></tt:Device></tds:Capabilities></tds:GetCapabilitiesResponse>`; break;
      case 'GetDeviceInformation': result = '<tds:GetDeviceInformationResponse><tds:Manufacturer>Test</tds:Manufacturer><tds:Model>TestCam</tds:Model><tds:FirmwareVersion>1.2</tds:FirmwareVersion><tds:SerialNumber>1</tds:SerialNumber><tds:HardwareId>1</tds:HardwareId></tds:GetDeviceInformationResponse>'; break;
      case 'GetNTP': result = `<tds:GetNTPResponse><tds:NTPInformation><tt:FromDHCP>${fromDHCP}</tt:FromDHCP><tt:NTPManual><tt:Type>DNS</tt:Type><tt:DNSname>${ntp}</tt:DNSname></tt:NTPManual></tds:NTPInformation></tds:GetNTPResponse>`; break;
      case 'SetNTP':
        if (!ignoreNtp) {
          fromDHCP = /<(?:\w+:)?FromDHCP>true<\//.test(body);
          ntp = body.match(/<(?:\w+:)?DNSname>([^<]+)</)?.[1] || ntp;
        }
        result = '<tds:SetNTPResponse/>'; break;
      case 'SetSystemDateAndTime':
        if (failTime) { res.writeHead(500, { 'Content-Type': 'application/soap+xml' }); res.end('<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body><s:Fault><s:Code><s:Value>s:Receiver</s:Value></s:Code><s:Reason><s:Text>Not supported</s:Text></s:Reason></s:Fault></s:Body></s:Envelope>'); return; }
        assert.match(body, /<(?:\w+:)?DateTimeType>NTP</);
        assert.match(body, /<(?:\w+:)?TZ>UTC0</);
        assert.match(body, /<(?:\w+:)?DaylightSavings>false</);
        mode = 'NTP'; result = '<tds:SetSystemDateAndTimeResponse/>'; break;
      default: res.writeHead(500); res.end('Unknown operation'); return;
    }
    res.writeHead(200, { 'Content-Type': 'application/soap+xml' });
    res.end(`<?xml version="1.0"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema"><s:Body>${result}</s:Body></s:Envelope>`);
  });
});
camera.listen(0, '127.0.0.1');
await once(camera, 'listening');
const listener = net.createServer();
listener.listen(0, '127.0.0.1');
await once(listener, 'listening');
const port = listener.address().port;
await new Promise((resolve) => listener.close(resolve));
const app = spawn(process.execPath, ['--no-warnings', 'server/index.js'], { env: { ...process.env, PORT: String(port), HOST: '127.0.0.1', DATA_DIR: path.join(temp, 'data'), CAMERAS_CONFIG: config }, stdio: ['ignore', 'pipe', 'pipe'] });
const exit = once(app, 'exit');
let log = '';
app.stdout.on('data', (d) => { log += d; });
app.stderr.on('data', (d) => { log += d; });
const base = `http://127.0.0.1:${port}`;
let cookie = '';
async function call(route, body, { origin = base, session = cookie } = {}) {
  const response = await fetch(base + route, { method: 'POST', headers: { 'content-type': 'application/json', ...(origin ? { origin } : {}), ...(session ? { cookie: session } : {}) }, body: JSON.stringify(body) });
  return { response, json: await response.json() };
}
try {
  for (let i = 0; i < 100; i++) { try { await fetch(base + '/api/session'); break; } catch { await new Promise((r) => setTimeout(r, 100)); } }
  const setup = await call('/api/setup', { username: 'admin', password: 'password123' }, { session: '' });
  cookie = setup.response.headers.get('set-cookie').split(';')[0];
  await call('/api/users', { username: 'viewer', password: 'viewer-pass', role: 'viewer' });
  const viewer = await call('/api/login', { username: 'viewer', password: 'viewer-pass' }, { session: '' });
  const viewerCookie = viewer.response.headers.get('set-cookie').split(';')[0];
  const input = { port: camera.address().port, useOtherCredentials: false };
  const readRoute = '/api/cameras/cam/onvif/read';
  const writeRoute = '/api/cameras/cam/onvif/ntp';
  assert.equal((await call(readRoute, input, { session: '' })).response.status, 401);
  assert.equal((await call(readRoute, input, { session: viewerCookie })).response.status, 403);
  assert.equal((await call(writeRoute, input, { origin: 'http://evil.example' })).response.status, 403);
  assert.equal(calls.length, 0, 'unauthorized requests reached the camera');
  const read = await call(readRoute, input);
  assert.equal(read.response.status, 200, JSON.stringify(read.json) + ' operations ' + calls.map(c => c.op).join(',') + ' log ' + log);
  assert.equal(read.json.device.model, 'TestCam');
  assert.equal(read.json.time.mode, 'Manual');
  assert.equal(read.json.time.timezone, 'UTC0');
  assert.deepEqual(read.json.ntp.manual, ['old.example']);
  assert(!JSON.stringify(read.json).includes('camera-secret'));
  assert(!calls.some((item) => item.op.startsWith('Set')));
  assert(calls.some((item) => item.body.includes('<Username>admin</Username>')), 'saved ONVIF username is used');
  const other = await call(readRoute, { ...input, useOtherCredentials: true, username: 'other-user', password: 'other-secret' });
  assert.equal(other.response.status, 200);
  assert(calls.some((item) => item.body.includes('<Username>other-user</Username>')));
  assert(!JSON.stringify(other.json).includes('other-secret'));
  const dhcp = await call(writeRoute, { ...input, fromDHCP: true, enableNtp: false });
  assert.equal(dhcp.response.status, 200, JSON.stringify(dhcp.json));
  assert.equal(dhcp.json.ntp.fromDHCP, true);
  assert(!calls.some((item) => item.op === 'SetSystemDateAndTime'), 'no time change without explicit opt-in');
  const count = calls.length;
  assert.equal((await call(writeRoute, { ...input, fromDHCP: false, server: 'bad:123', enableNtp: false })).response.status, 400);
  assert.equal(calls.length, count, 'invalid inputs should not contact the camera');
  const write = await call(writeRoute, { ...input, fromDHCP: false, server: 'pool.ntp.org', enableNtp: true });
  assert.equal(write.response.status, 200, JSON.stringify(write.json));
  assert.equal(write.json.time.mode, 'NTP');
  assert.deepEqual(write.json.ntp.manual, ['pool.ntp.org']);
  assert(calls.some((item) => item.op === 'SetNTP' && item.body.includes('pool.ntp.org')));
  assert(calls.some((item) => item.op === 'SetSystemDateAndTime'));
  missingTimezone = true;
  const beforeNoZone = calls.filter((item) => item.op.startsWith('Set')).length;
  const noZone = await call(writeRoute, { ...input, fromDHCP: false, server: 'pool.ntp.org', enableNtp: true });
  assert.equal(noZone.response.status, 422, JSON.stringify(noZone.json));
  assert.equal(calls.filter((item) => item.op.startsWith('Set')).length, beforeNoZone);
  missingTimezone = false;
  ignoreNtp = true;
  const beforeTime = calls.filter((item) => item.op === 'SetSystemDateAndTime').length;
  const mismatch = await call(writeRoute, { ...input, fromDHCP: false, server: 'not-applied.example', enableNtp: true });
  assert.equal(mismatch.response.status, 502, JSON.stringify(mismatch.json));
  assert.match(mismatch.json.error, /отличающиеся/);
  assert.equal(calls.filter((item) => item.op === 'SetSystemDateAndTime').length, beforeTime, 'do not change clock after NTP mismatch');
  ignoreNtp = false;
  failTime = true;
  const partial = await call(writeRoute, { ...input, fromDHCP: false, server: 'new.example', enableNtp: true });
  assert.equal(partial.response.status, 502);
  assert.match(partial.json.error, /сохранён.*не подтверждено/i);
  assert.equal(ntp, 'new.example', 'partial success must be reported correctly');
  assert(!JSON.stringify(partial.json).includes('camera-secret'));
  console.log('ONVIF read, NTP write, timezone preservation, partial failure and permissions: OK');
} finally {
  app.kill('SIGTERM');
  await exit;
  camera.closeAllConnections?.();
  await new Promise((resolve) => camera.close(resolve));
  fs.rmSync(temp, { recursive: true, force: true });
}
