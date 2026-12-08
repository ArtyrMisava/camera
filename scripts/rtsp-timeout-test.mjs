import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { FFMPEG, FFPROBE } from '../server/paths.js';
import { rtspTimeoutArgs, probeRtspTimeoutArgs, selectRtspTimeoutOption } from '../server/rtsp-timeout.js';

const oldHelp = `
  -listen_timeout    <int>  set maximum timeout (in seconds)
  -timeout           <int>  set maximum timeout (in seconds) (deprecated)
  -stimeout          <int>  set timeout (in microseconds) of socket TCP I/O operations
`;
const newHelp = `
  -listen_timeout    <int>   set maximum timeout (in seconds)
  -timeout           <int64> set timeout (in microseconds) of socket I/O operations
`;
assert.equal(selectRtspTimeoutOption(oldHelp), '-stimeout');
assert.equal(selectRtspTimeoutOption(newHelp), '-timeout');
assert.equal(selectRtspTimeoutOption('  -timeout <int> set maximum timeout (in seconds)\n'), null);
assert.equal(selectRtspTimeoutOption(''), null);
const help = spawnSync(FFMPEG, ['-hide_banner', '-h', 'demuxer=rtsp'], { encoding: 'utf8', timeout: 5000 });
assert.equal(help.status, 0, `Cannot inspect ffmpeg: ${help.error || help.stderr}`);
const option = selectRtspTimeoutOption(help.stdout + '\n' + help.stderr);
assert.deepEqual(rtspTimeoutArgs(8_000_000), option ? [option, '8000000'] : []);
assert.notEqual(option, '-rw_timeout');
const probeHelp = spawnSync(FFPROBE, ['-hide_banner', '-h', 'demuxer=rtsp'], { encoding: 'utf8', timeout: 5000 });
assert.equal(probeHelp.status, 0, `Cannot inspect ffprobe: ${probeHelp.error || probeHelp.stderr}`);
const probeOption = selectRtspTimeoutOption(probeHelp.stdout + '\n' + probeHelp.stderr);
assert.deepEqual(probeRtspTimeoutArgs(6_000_000), probeOption ? [probeOption, '6000000'] : []);
console.log(`FFmpeg/FFprobe RTSP timeout compatibility: OK (${option || 'process timeout only'}, ${probeOption || 'process timeout only'})`);
