// A loopback RTSP camera sends a real generated H.264 stream over interleaved
// TCP. This catches options which FFmpeg only rejects *after* RTSP setup.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import net from 'node:net';
import { FFMPEG } from '../server/paths.js';
import { CameraStream } from '../server/streams.js';
import { probeRtsp } from '../server/auto-rtsp.js';

const sample = spawnSync(FFMPEG, ['-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=10',
  '-frames:v', '3', '-c:v', 'libx264', '-preset', 'ultrafast', '-tune', 'zerolatency', '-f', 'h264', 'pipe:1'],
{ encoding: null, timeout: 15000 });
assert.equal(sample.status, 0, `Unable to prepare test video: ${sample.stderr}`);
const bytes = sample.stdout;
const starts = [];
for (let i = 0; i < bytes.length - 3; i++) {
  if (bytes[i] === 0 && bytes[i + 1] === 0 && bytes[i + 2] === 1) { starts.push([i, 3]); i += 2; }
  else if (bytes[i] === 0 && bytes[i + 1] === 0 && bytes[i + 2] === 0 && bytes[i + 3] === 1) { starts.push([i, 4]); i += 3; }
}
const nals = starts.map(([position, length], index) => bytes.subarray(position + length, starts[index + 1]?.[0] ?? bytes.length));
const sps = nals.find((nal) => (nal[0] & 31) === 7);
const pps = nals.find((nal) => (nal[0] & 31) === 8);
assert(sps && pps, 'Test video lacks H.264 parameters');

const sockets = new Set();
const server = net.createServer((socket) => {
  sockets.add(socket);
  let input = Buffer.alloc(0);
  let sequence = 0;
  let timestamp = 0;
  let timer;
  function packet(payload, marker) {
    const header = Buffer.alloc(12);
    header[0] = 0x80;
    header[1] = 96 | (marker ? 0x80 : 0);
    header.writeUInt16BE(sequence++ % 65536, 2);
    header.writeUInt32BE(timestamp >>> 0, 4);
    header.writeUInt32BE(12345, 8);
    const rtp = Buffer.concat([header, payload]);
    socket.write(Buffer.concat([Buffer.from([36, 0, rtp.length >> 8, rtp.length & 255]), rtp]));
  }
  function sendNal(nal) {
    if (nal.length < 1200) return packet(nal, true);
    const data = nal.subarray(1);
    for (let i = 0; i < data.length; i += 1100) {
      const last = i + 1100 >= data.length;
      const fu = Buffer.from([(nal[0] & 0xe0) | 28, (nal[0] & 0x1f) | (i === 0 ? 0x80 : 0) | (last ? 0x40 : 0)]);
      packet(Buffer.concat([fu, data.subarray(i, i + 1100)]), last);
    }
  }
  socket.on('data', (chunk) => {
    input = Buffer.concat([input, chunk]);
    while (true) {
      const end = input.indexOf('\r\n\r\n');
      if (end < 0) break;
      const request = input.subarray(0, end + 4).toString();
      input = input.subarray(end + 4);
      const method = request.split(' ')[0];
      const cseq = request.match(/CSeq:\s*(\d+)/i)?.[1] || '1';
      let headers = '';
      let body = '';
      if (method === 'OPTIONS') headers = 'Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n';
      if (method === 'DESCRIBE') {
        body = `v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=Test\r\nt=0 0\r\na=control:*\r\nm=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\na=fmtp:96 packetization-mode=1;sprop-parameter-sets=${sps.toString('base64')},${pps.toString('base64')}\r\na=control:track1\r\n`;
        headers = `Content-Type: application/sdp\r\nContent-Base: rtsp://127.0.0.1:${server.address().port}/test/\r\nContent-Length: ${Buffer.byteLength(body)}\r\n`;
      }
      if (method === 'SETUP') headers = 'Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\nSession: 12345678\r\n';
      if (method === 'PLAY') {
        headers = 'Session: 12345678\r\n';
        timer = setInterval(() => { for (const nal of nals) sendNal(nal); timestamp += 9000; }, 100);
      }
      socket.write(`RTSP/1.0 200 OK\r\nCSeq: ${cseq}\r\n${headers}\r\n${body}`);
    }
  });
  socket.on('error', () => {});
  socket.on('close', () => { clearInterval(timer); sockets.delete(socket); });
});
server.listen(0, '127.0.0.1');
await once(server, 'listening');
const camera = { id: 'test', host: '127.0.0.1', port: server.address().port, rtsp: 'rtsp://{host}:{port}/test' };
const stream = new CameraStream(camera, { quality: 'main', stream: 0, segmentSeconds: 1 });
const args = stream.inputArgs();
assert(!args.includes('-rw_timeout'));
const child = spawn(FFMPEG, ['-hide_banner', '-loglevel', 'warning', ...args, '-t', '1', '-f', 'null', '-'], { stdio: ['ignore', 'ignore', 'pipe'] });
let stderr = '';
child.stderr.on('data', (chunk) => { stderr += chunk; });
const killer = setTimeout(() => child.kill(), 15000);
try {
  const [code] = await once(child, 'close');
  assert.equal(code, 0, `FFmpeg failed to read test RTSP: ${stderr}`);
  assert(!/Option .* not found/i.test(stderr));
  const result = await probeRtsp({ ...camera, vendor: 'generic', transport: 'tcp' }, 0);
  assert(result.ok, 'Bundled FFprobe did not detect the test RTSP video stream');
  console.log('Real FFmpeg and FFprobe RTSP playback: OK');
} finally {
  clearTimeout(killer);
  for (const socket of sockets) socket.destroy();
  server.close();
}
