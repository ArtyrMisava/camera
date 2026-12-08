import { spawnSync } from 'node:child_process';
import { FFMPEG, FFPROBE } from './paths.js';

/** FFmpeg renamed the RTSP socket timeout from -stimeout to -timeout.
 * In older versions -timeout means the *listen* timeout in seconds, so do not
 * use it unless the demuxer help explicitly says it is in microseconds.
 */
export function selectRtspTimeoutOption(help) {
  const lines = String(help || '').split(/\r?\n/);
  if (lines.some((line) => /^\s*-stimeout\s/.test(line))) return '-stimeout';
  if (lines.some((line) => /^\s*-timeout\s/.test(line) && /microseconds/i.test(line))) return '-timeout';
  return null;
}

function detectRtspTimeoutOption(binary) {
  const result = spawnSync(binary, ['-hide_banner', '-h', 'demuxer=rtsp'], {
    encoding: 'utf8', timeout: 5000, windowsHide: true,
  });
  if (result.error || result.status !== 0) return null;
  return selectRtspTimeoutOption(`${result.stdout || ''}\n${result.stderr || ''}`);
}

const timeoutOption = detectRtspTimeoutOption(FFMPEG);
const probeTimeoutOption = detectRtspTimeoutOption(FFPROBE);

/** If no compatible socket option is available, the caller's process timeout
 * still limits startup/snapshot duration; never pass an unrecognized option. */
export function rtspTimeoutArgs(microseconds) {
  return timeoutOption ? [timeoutOption, String(microseconds)] : [];
}

export function probeRtspTimeoutArgs(microseconds) {
  return probeTimeoutOption ? [probeTimeoutOption, String(microseconds)] : [];
}
