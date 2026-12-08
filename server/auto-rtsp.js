import { spawn } from 'node:child_process';
import { FFPROBE } from './paths.js';
import { buildRtspUrl } from './config.js';
import { probeRtspTimeoutArgs } from './rtsp-timeout.js';

// Deliberately finite: no network scan, only the host and port supplied by the user.
export const AUTO_VENDORS = [
  'amatek-xmeye', 'optimus-ip-e', 'optimus-prime', 'amatek-ip',
  'optimus-ip-p-multimp', 'amatek-nvr', 'amatek-xmeye-underscore',
  'generic-101', 'generic-dahua', 'generic-one-based', 'generic',
];

export function candidatesForCamera(camera) {
  const credentials = String(camera.username || '') + String(camera.password || '');
  return AUTO_VENDORS.filter((vendor) => {
    if (['amatek-xmeye', 'optimus-ip-e', 'amatek-xmeye-underscore'].includes(vendor) && /[&#?{}\s]/.test(credentials)) return false;
    return vendor !== 'amatek-xmeye-underscore' || !credentials.includes('_');
  });
}

// Bound total concurrent probes, including while many cameras are displayed.
const activeProbes = new Set();
export function getActiveProbes() { return [...activeProbes]; }

const MAX_CONCURRENT = 4;
let running = 0;
const queue = [];
function acquire(signal) {
  return new Promise((resolve, reject) => {
    const item = { resolve, reject, signal, onAbort: null };
    item.onAbort = () => {
      const index = queue.indexOf(item);
      if (index >= 0) queue.splice(index, 1);
      reject(new Error('cancelled'));
    };
    if (signal?.aborted) return reject(new Error('cancelled'));
    signal?.addEventListener('abort', item.onAbort, { once: true });
    queue.push(item);
    dispatch();
  });
}
function dispatch() {
  while (running < MAX_CONCURRENT && queue.length) {
    const item = queue.shift();
    item.signal?.removeEventListener('abort', item.onAbort);
    running += 1;
    item.resolve(() => { running -= 1; dispatch(); });
  }
}

/** Probe one URL without retaining ffprobe stderr, which can contain credentials. */
export async function probeRtsp(camera, stream, signal) {
  const release = await acquire(signal);
  try {
    if (signal?.aborted) throw new Error('cancelled');
    const url = buildRtspUrl(camera, { stream });
    return await new Promise((resolve) => {
      let out = '';
      let errors = '';
      let timedOut = false;
      const proc = spawn(FFPROBE, [
        '-v', 'error', '-rtsp_transport', camera.transport === 'udp' ? 'udp' : 'tcp',
        ...probeRtspTimeoutArgs(6_000_000), '-analyzeduration', '1000000', '-probesize', '32768',
        '-select_streams', 'v:0', '-show_entries', 'stream=codec_type', '-of', 'csv=p=0', url,
      ], { stdio: ['ignore', 'pipe', 'pipe'] });
      activeProbes.add(proc);
      proc.stdout.on('data', (data) => { out = (out + data).slice(-1024); });
      proc.stderr.on('data', (data) => { errors = (errors + data).slice(-4096); });
      const kill = () => { proc.kill('SIGKILL'); };
      signal?.addEventListener('abort', kill, { once: true });
      const timer = setTimeout(() => { timedOut = true; kill(); }, 7000);
      proc.on('error', () => {});
      proc.on('close', (code) => {
        activeProbes.delete(proc);
        clearTimeout(timer);
        signal?.removeEventListener('abort', kill);
        // Don't expose the stderr: it may contain passwords or an RTSP URL.
        const unauthorized = /(?:\b401\b|unauthori[sz]ed)/i.test(errors);
        resolve({ ok: !timedOut && code === 0 && /(^|\n)video(?:\r?\n|$)/.test(out), unauthorized });
      });
    });
  } finally { release(); }
}

/** Returns a concrete camera configuration, never a URL or credentials. */
export async function resolveAutoCamera(camera, { stream = 0, signal, probe = probeRtsp } = {}) {
  let authFailures = 0;
  for (const vendor of candidatesForCamera(camera)) {
    if (signal?.aborted) throw new Error('cancelled');
    const candidate = { ...camera, vendor, rtsp: '' };
    const result = await probe(candidate, stream, signal);
    if (signal?.aborted) throw new Error('cancelled');
    if (result.ok) return candidate;
    // A wrong URL can also return 401. Try a few different URL/auth styles,
    // but stop after repeated failures instead of cycling through every path.
    if (result.unauthorized && ++authFailures >= 3) throw new Error('Камера отклонила авторизацию. Проверьте логин и пароль; автоматический подбор остановлен.');
  }
  throw new Error('Подходящий поток не найден. Проверьте IP, RTSP-порт, логин, пароль и канал или укажите RTSP-путь вручную.');
}
