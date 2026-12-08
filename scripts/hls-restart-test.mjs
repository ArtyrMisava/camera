import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { once } from 'node:events';

const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'camera-hls-test-'));
process.env.DATA_DIR = temp;
const { CameraStream } = await import('../server/streams.js');
const stream = new CameraStream({ id: 'test', name: 'test', demo: true }, { quality: 'sub', stream: 1, segmentSeconds: 1 });
const wait = async (predicate, message) => {
  for (let i = 0; i < 250; i++) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error(`${message}: ${stream.status} ${stream.error || ''} ${stream.logTail.join(' ')}`);
};
const playlist = () => fs.readFileSync(stream.playlist, 'utf8');
const seq = () => Number(playlist().match(/#EXT-X-MEDIA-SEQUENCE:(\d+)/)[1]);
try {
  stream.addClient();
  await wait(() => stream.status === 'live', 'first stream');
  const firstSeq = seq();
  const oldFile = playlist().match(/seg_\d+\.ts/)[0];
  assert(fs.existsSync(path.join(stream.dir, oldFile)));
  const firstProc = stream.proc;
  // Simulate a failed FFmpeg process and a quick new viewer during shutdown.
  stream.stop();
  stream.addClient();
  await wait(() => stream.proc && stream.proc !== firstProc && stream.status === 'live', 'replacement stream');
  assert(seq() > firstSeq, 'media sequence must advance across restarts');
  assert(fs.existsSync(path.join(stream.dir, oldFile)), 'old segments remain available during transition');
  assert.match(playlist(), /seg_\d+\.ts/);
  const secondProc = stream.proc;
  stream.kill('timeout');
  await wait(() => stream.proc && stream.proc !== secondProc && stream.status === 'live', 'automatic recovery');
  assert(seq() > firstSeq);
  console.log('Real demo HLS generation, overlapping viewers and FFmpeg restart: OK');
} finally {
  const proc = stream.proc;
  const closed = proc ? once(proc, 'close') : Promise.resolve();
  stream.stop();
  if (proc) proc.kill('SIGKILL');
  await closed;
  fs.rmSync(temp, { recursive: true, force: true });
}
