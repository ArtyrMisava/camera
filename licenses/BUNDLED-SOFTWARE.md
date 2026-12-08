# Windows offline bundle

The committed `portable/camera-runtime-win-x64.zip` contains:

- Node.js 22.23.5 for Windows x64 from the npm `node-win-x64` package (Node.js
  license and third-party notices in `NODE-LICENSE.txt`); Node.js source:
  https://github.com/nodejs/node/tree/v22.23.5.
- FFmpeg from `@ffmpeg-installer/win32-x64` 4.1.0 (build `20181217-f22fcd4`,
  GPLv3) and ffprobe from `@ffprobe-installer/win32-x64` 5.1.0 (build
  `20230213-2296078`, GPL-3.0). See `FFMPEG-GPLv3.txt`. The packages identify
  their respective build providers as https://ffmpeg.zeranoe.com/builds/win64/static/
  and https://www.gyan.dev/ffmpeg/builds/. FFmpeg source is available at
  https://github.com/FFmpeg/FFmpeg and the referenced build identifiers identify
  the source revisions. The installers' metadata and original package archives
  are available from https://registry.npmjs.org/.
- Express, ONVIF (`onvif` 1.1.1, MIT, copyright Andrew Laptev), and their npm dependencies. Their respective license files and package
  metadata are included alongside them in the archive. hls.js is included in
  `public/vendor/` under the Apache-2.0 license.

For maintainers: rebuild with `npm ci` and `python3 scripts/build-windows-bundle.py`.
Building requires Internet access; using the resulting bundle does not.

The ONVIF module is distributed in the separate `portable/onvif-addon.zip` and
extracted together with the base runtime; both ZIPs are required.
