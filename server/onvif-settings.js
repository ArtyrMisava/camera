import net from 'node:net';
import path from 'node:path';
import { createRequire } from 'node:module';

// The offline Windows bundle stores dependencies in its own runtime folder.
const require = process.env.CAMERA_PORTABLE_DIR
  ? createRequire(path.join(process.env.CAMERA_PORTABLE_DIR, 'package.json'))
  : createRequire(import.meta.url);
const { Onvif } = require('onvif');

class SettingsError extends Error {
  constructor(message, status = 400) { super(message); this.status = status; }
}

function connectionOptions(camera, input) {
  if (camera.demo || !camera.host) throw new SettingsError('Для этой записи нет IP-адреса устройства ONVIF');
  const port = Number(input.port);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new SettingsError('Порт ONVIF должен быть от 1 до 65535');
  if (input.useOtherCredentials !== true && input.useOtherCredentials !== false) throw new SettingsError('Укажите способ авторизации');
  const username = input.useOtherCredentials ? input.username : camera.username;
  const password = input.useOtherCredentials ? input.password : camera.password;
  if (typeof username !== 'string' || typeof password !== 'string' || username.length > 256 || password.length > 1024) {
    throw new SettingsError('Проверьте логин и пароль ONVIF');
  }
  return { hostname: camera.host, port, path: '/onvif/device_service', username, password, timeout: 5000, preserveAddress: true, defaultMedia: false };
}

function networkHost(value) {
  if (typeof value !== 'string') throw new SettingsError('Введите адрес NTP-сервера');
  const address = value.trim();
  const ip = net.isIP(address);
  if (ip === 4) return { type: 'IPv4', IPv4Address: address };
  if (ip === 6) return { type: 'IPv6', IPv6Address: address };
  const labels = address.split('.');
  if (address.length > 253 || !labels.length || labels.some((label) => !/^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/.test(label)) || /^[\d.]+$/.test(address)) {
    throw new SettingsError('NTP-сервер должен быть IP-адресом или DNS-именем без порта и протокола');
  }
  return { type: 'DNS', DNSname: address };
}

function hostText(host) { return host?.IPv4Address || host?.IPv6Address || host?.DNSname || ''; }
function publicNtp(ntp) {
  if (!ntp || typeof ntp.fromDHCP !== 'boolean') throw new SettingsError('Камера не вернула понятные настройки NTP', 502);
  return { fromDHCP: ntp.fromDHCP, manual: (ntp.NTPManual || []).map(hostText).filter(Boolean), fromDhcpServers: (ntp.NTPFromDHCP || []).map(hostText).filter(Boolean) };
}
function publicTime(time) {
  return {
    mode: time?.dateTimeType || '',
    utc: time?.dateTime instanceof Date && Number.isFinite(time.dateTime.getTime()) ? time.dateTime.toISOString() : '',
    timezone: time?.timeZone?.TZ || '',
    daylightSavings: typeof time?.daylightSavings === 'boolean' ? time.daylightSavings : null,
  };
}

async function withDevice(camera, input, work) {
  const options = connectionOptions(camera, input);
  const device = new Onvif(options);
  try {
    await device.connect({ media: false });
    return await work(device);
  } catch (error) {
    if (error instanceof SettingsError) throw error;
    const text = String(error?.message || '');
    if (/401|403|unauthori[sz]ed|not.?authorized/i.test(text)) throw new SettingsError('ONVIF отклонил доступ. Проверьте логин, пароль и права настройки камеры.', 502);
    throw new SettingsError('Не удалось подключиться к ONVIF или устройство не поддерживает эту операцию. Проверьте IP, ONVIF-порт и настройки камеры.', 502);
  } finally {
    await device.close().catch(() => {});
  }
}

export async function readCameraSettings(camera, input) {
  return withDevice(camera, input, async (device) => {
    const time = await device.device.getSystemDateAndTime();
    const ntp = await device.device.getNTP();
    let info = {};
    try { info = await device.device.getDeviceInformation(); } catch { /* optional on older devices */ }
    return { time: publicTime(time), ntp: publicNtp(ntp), device: {
      manufacturer: String(info.manufacturer || ''), model: String(info.model || ''), firmwareVersion: String(info.firmwareVersion || ''),
    } };
  });
}

export async function updateNtp(camera, input) {
  if (typeof input.fromDHCP !== 'boolean' || typeof input.enableNtp !== 'boolean') throw new SettingsError('Выберите настройки NTP');
  const manual = input.fromDHCP ? [] : [networkHost(input.server)];
  return withDevice(camera, input, async (device) => {
    const before = await device.device.getSystemDateAndTime();
    // Read before writing: avoid overwriting an unknown device configuration.
    publicNtp(await device.device.getNTP());
    if (input.enableNtp && (typeof before?.daylightSavings !== 'boolean' || !before?.timeZone?.TZ)) {
      throw new SettingsError('Камера не вернула часовой пояс или переход на летнее время. Режим NTP нельзя безопасно включить через ONVIF.', 422);
    }
    let saved;
    try { saved = await device.device.setNTP({ fromDHCP: input.fromDHCP, NTPManual: manual }); }
    catch { throw new SettingsError('Не удалось подтвердить сохранение NTP. Настройки могли измениться — прочитайте их повторно перед новой попыткой.', 502); }
    let verified;
    try { verified = publicNtp(saved); }
    catch { throw new SettingsError('Команда NTP отправлена, но её результат не подтверждён. Считайте настройки повторно.', 502); }
    if (verified.fromDHCP !== input.fromDHCP || (!input.fromDHCP && (verified.manual.length !== 1 || verified.manual[0].toLowerCase() !== input.server.trim().toLowerCase()))) {
      throw new SettingsError('Камера вернула настройки NTP, отличающиеся от запрошенных. Изменения могли примениться частично — считайте настройки повторно.', 502);
    }
    if (input.enableNtp) {
      try {
        await device.device.setSystemDateAndTime({ dateTimeType: 'NTP', daylightSavings: before.daylightSavings, timeZone: before.timeZone });
      } catch {
        throw new SettingsError('Сервер NTP сохранён, но включение режима времени не подтверждено. Прочитайте настройки камеры повторно.', 502);
      }
    }
    let ntp, time;
    try {
      ntp = verified;
      time = publicTime(await device.device.getSystemDateAndTime());
    } catch {
      throw new SettingsError('Команда отправлена, но не удалось прочитать результат. Настройки могли измениться — считайте их повторно.', 502);
    }
    if (input.enableNtp && time.mode.toUpperCase() !== 'NTP') {
      throw new SettingsError('Камера вернула настройки, отличающиеся от запрошенных. Изменения могли примениться частично — считайте настройки повторно.', 502);
    }
    return { ntp, time };
  });
}
