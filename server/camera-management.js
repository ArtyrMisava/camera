import fs from 'node:fs';
import path from 'node:path';
import net from 'node:net';
import { randomUUID } from 'node:crypto';
import { CONFIG_FILE, config, RTSP_TEMPLATES } from './config.js';

const vendors = new Set(Object.keys(RTSP_TEMPLATES));
const bad = (message) => { const error = new Error(message); error.status = 400; throw error; };

function readConfig() {
  // Do not overwrite an invalid or missing file with an empty configuration.
  const raw = JSON.parse(fs.readFileSync(CONFIG_FILE, 'utf8'));
  if (!raw || !Array.isArray(raw.cameras)) throw new Error('Некорректный список камер в файле конфигурации');
  return raw;
}

function saveConfig(raw) {
  const tmp = path.join(path.dirname(CONFIG_FILE), `.cameras-${randomUUID()}.tmp`);
  try {
    fs.writeFileSync(tmp, JSON.stringify(raw, null, 2) + '\n', { mode: 0o600 });
    fs.renameSync(tmp, CONFIG_FILE);
  } finally {
    try { fs.unlinkSync(tmp); } catch { /* already renamed */ }
  }
  config.load();
  config.emit('change', config);
}

export function addCameras(input) {
  if (!Array.isArray(input.addresses) || !input.addresses.length || input.addresses.length > 100) bad('Укажите от 1 до 100 адресов');
  const port = Number(input.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) bad('Порт должен быть от 1 до 65535');
  const channel = Number(input.channel);
  if (!Number.isInteger(channel) || channel < 1 || channel > 999) bad('Канал должен быть от 1 до 999');
  if (!vendors.has(input.vendor)) bad('Выберите тип устройства');
  const customPath = String(input.path || '').trim();
  if (customPath && (!customPath.startsWith('/') || /[\s#@]/.test(customPath) || customPath.length > 512 || /[{}]/.test(customPath.replaceAll('{channel}', '').replaceAll('{stream}', '')))) bad('Путь должен начинаться с /; допустимы только подстановки {channel} и {stream}, без пробелов, # и @');
  // These models place credentials inside the RTSP path. Delimiters would alter
  // the URL, and could leak a portion of a password into diagnostic output.
  const embeddedCredentials = ['amatek-xmeye', 'amatek-xmeye-underscore', 'optimus-ip-e'];
  if (!customPath && embeddedCredentials.includes(input.vendor)) {
    const username = String(input.username || '');
    const password = String(input.password || '');
    if (/[&#?{}\s]/.test(username + password)) bad('Для этого шаблона логин и пароль не должны содержать пробелы или символы &, #, ?, { и }');
    if (input.vendor === 'amatek-xmeye-underscore' && /_/.test(username + password)) bad('Для шаблона XMEye с подчёркиваниями логин и пароль не должны содержать _');
  }
  const addresses = input.addresses.map((value) => {
    if (typeof value !== 'string') bad('Неверный адрес');
    const match = value.trim().match(/^([^:]+)(?::(\d+))?$/);
    if (!match) bad(`Неверный адрес: ${value}`);
    const host = match[1];
    // IPv4 or DNS hostname; IPv6 is not supported by these RTSP templates.
    if (net.isIP(host) !== 4 && (!/^(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?$/.test(host) || /^[0-9.]+$/.test(host))) bad(`Неверный IP-адрес или имя: ${host}`);
    const cameraPort = match[2] === undefined ? port : Number(match[2]);
    if (!Number.isInteger(cameraPort) || cameraPort < 1 || cameraPort > 65535) bad(`Неверный порт: ${value}`);
    return { host, port: cameraPort };
  });
  const raw = readConfig();
  const name = String(input.name || '').trim().slice(0, 100);
  const group = String(input.group || '').trim().slice(0, 100) || 'Без группы';
  const created = addresses.map(({ host, port: cameraPort }, i) => ({
    id: `cam-${randomUUID()}`,
    name: name ? (addresses.length > 1 ? `${name} ${i + 1}` : name) : host,
    group, vendor: input.vendor, host, port: cameraPort,
    username: String(input.username || '').slice(0, 256), password: String(input.password || '').slice(0, 1024),
    channel, stream: 0, enabled: true,
    ...(customPath ? { rtsp: `rtsp://{userAuth}{host}:{port}${customPath}` } : {}),
  }));
  raw.cameras.push(...created);
  saveConfig(raw);
  return created.map((camera) => camera.id);
}

export function deleteCamera(id) {
  const raw = readConfig();
  const index = raw.cameras.findIndex((camera) => camera.id === id);
  if (index === -1) return false;
  raw.cameras.splice(index, 1);
  saveConfig(raw);
  return true;
}
