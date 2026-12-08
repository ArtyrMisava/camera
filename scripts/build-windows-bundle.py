#!/usr/bin/env python3
"""Build the offline Windows x64 ZIP after `npm ci`. npm pack needs Internet.

This script is for maintainers, not required to start the Windows application.
The ZIP is committed so end users need no package manager or download.
"""
import os
import pathlib
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUTPUT = ROOT / 'portable' / 'camera-runtime-win-x64.zip'
ONVIF_OUTPUT = ROOT / 'portable' / 'onvif-addon.zip'
PACKAGES = [
    ('node-win-x64@22.23.5', 'package/bin/node.exe', 'node.exe'),
    ('@ffmpeg-installer/win32-x64@4.1.0', 'package/ffmpeg.exe', 'ffmpeg.exe'),
    ('@ffprobe-installer/win32-x64@5.1.0', 'package/ffprobe.exe', 'ffprobe.exe'),
]

with tempfile.TemporaryDirectory(prefix='camera-bundle-') as tmp:
    tmp_path = pathlib.Path(tmp)
    with zipfile.ZipFile(OUTPUT, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as bundle:
        for spec, member, name in PACKAGES:
            filename = subprocess.check_output(['npm', 'pack', spec, '--silent'], cwd=tmp, text=True).strip().splitlines()[-1]
            with tarfile.open(tmp_path / filename, 'r:gz') as archive:
                source = archive.extractfile(member)
                if source is None:
                    raise RuntimeError(f'Missing {member} in {filename}')
                with source, bundle.open(name, 'w') as dest:
                    while data := source.read(1024 * 1024):
                        dest.write(data)
        # Server requires Express and its transitive pure-JavaScript dependencies.
        # Video binaries are provided directly above; hls.js is already in public/vendor.
        modules = ROOT / 'node_modules'
        if not (modules / 'express' / 'package.json').is_file():
            raise RuntimeError('Run npm ci first')
        for file in sorted(modules.rglob('*')):
            relative = file.relative_to(modules)
            if not file.is_file() or relative.parts[0] in {'@ffmpeg-installer', '@ffprobe-installer', 'hls.js', 'onvif', '.bin'} or file.name == '.package-lock.json':
                continue
            bundle.write(file, pathlib.PurePosixPath('node_modules', *relative.parts).as_posix())
        bundle.writestr('bundle-version.txt', '1\n')
print(f'{OUTPUT}: {os.path.getsize(OUTPUT) / 1024 / 1024:.1f} MiB')

# Small separate add-on: existing users do not need to redownload the 81 MiB runtime.
with zipfile.ZipFile(ONVIF_OUTPUT, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as addon:
    module = ROOT / 'node_modules' / 'onvif'
    if not (module / 'package.json').is_file():
        raise RuntimeError('Run npm ci first (onvif is missing)')
    for file in sorted(module.rglob('*')):
        if file.is_file():
            addon.write(file, pathlib.PurePosixPath('onvif', *file.relative_to(module).parts).as_posix())
print(f'{ONVIF_OUTPUT}: {os.path.getsize(ONVIF_OUTPUT) / 1024 / 1024:.1f} MiB')
