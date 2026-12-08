import { api } from './api.js';

const Hls = window.Hls;

/**
 * Один плеер = одна плитка: запускает ffmpeg-трансляцию на сервере,
 * подключает HLS в браузере и корректно освобождает ресурсы.
 */
export class CameraPlayer {
  constructor(tile, camera, { quality = 'main', onStatus } = {}) {
    this.tile = tile;
    this.camera = camera;
    this.quality = quality;
    this.onStatus = onStatus;
    this.hls = null;
    this.token = null;
    this.destroyed = false;
    this.retryTimer = null;
    this.retries = 0;
    this.generation = 0;
    this.lastMediaRecovery = 0;
    this.networkRecoveries = 0;
    this.video = tile.querySelector('.tile-video');
  }

  async start() {
    const generation = ++this.generation;
    this.setLoading(true);
    const errorBox = this.tile.querySelector('.tile-error');
    if (errorBox) errorBox.hidden = true;
    try {
      const quality = this.quality;
      const { url, token, status } = await api.startStream(this.camera.id, { quality });
      if (this.destroyed || generation !== this.generation) {
        api.stopStream(token).catch(() => {});
        return;
      }
      this.token = token;
      this.onStatus?.(status);
      // Wait for a playlist instead of repeatedly reconnecting during startup.
      {
        while (!this.destroyed && generation === this.generation) {
          const data = await api.status();
          const current = data.statuses.find((item) => item.id === this.camera.id && item.quality === quality);
          if (this.destroyed || generation !== this.generation) return;
          if (current) this.onStatus?.(current);
          if (current?.status === 'error') throw new Error(current.error || 'Не удалось подключиться к камере');
          if (current?.status === 'live') break;
          await new Promise((resolve) => setTimeout(resolve, 1500));
        }
        if (this.destroyed || generation !== this.generation) return;
      }
      this.attach(url);
    } catch (error) {
      if (this.destroyed || generation !== this.generation) return;
      this.releaseServerStream();
      this.fail(error.message);
    }
  }

  attach(url) {
    if (!this.video) return;

    if (Hls && Hls.isSupported()) {
      this.hls?.destroy();
      const hls = new Hls({
        lowLatencyMode: false,
        liveSyncDurationCount: 3,
        liveMaxLatencyDurationCount: 8,
        maxBufferLength: 16,
        maxMaxBufferLength: 30,
        manifestLoadingMaxRetry: 8,
        manifestLoadingRetryDelay: 1000,
        fragLoadingMaxRetry: 8,
      });
      this.hls = hls;
      this.networkRecoveries = 0;
      hls.on(Hls.Events.ERROR, (_event, data) => {
        if (!data.fatal || this.destroyed || this.hls !== hls) return;
        // Preserve the existing stream and buffer for transient network/media errors.
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR && this.networkRecoveries < 3) {
          this.networkRecoveries += 1;
          hls.startLoad();
        } else if (data.type === Hls.ErrorTypes.MEDIA_ERROR && Date.now() - this.lastMediaRecovery > 30_000) {
          this.lastMediaRecovery = Date.now();
          hls.recoverMediaError();
        } else {
          this.scheduleRetry(data.details || 'Ошибка HLS');
        }
      });
      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        this.setLoading(false);
        this.retries = 0;
        this.tile.classList.remove('error');
        this.video.play().catch(() => {});
      });
      hls.on(Hls.Events.FRAG_BUFFERED, () => { this.networkRecoveries = 0; });
      hls.loadSource(url);
      hls.attachMedia(this.video);
    } else if (this.video.canPlayType('application/vnd.apple.mpegurl')) {
      this.video.src = url;
      this.video.play().catch(() => {});
      this.setLoading(false);
    } else {
      this.fail('Браузер не поддерживает HLS-воспроизведение');
    }
  }

  scheduleRetry(reason) {
    if (this.destroyed) return;
    this.setLoading(true);
    this.retries += 1;
    if (this.retries > 8) {
      this.hls?.destroy();
      this.hls = null;
      this.releaseServerStream();
      this.fail(reason === 'bufferStalledError' ? 'Поток нестабилен, попробуйте дополнительный поток' : `Ошибка потока: ${reason}`);
      return;
    }
    clearTimeout(this.retryTimer);
    this.retryTimer = setTimeout(() => this.restart(), Math.min(1000 * this.retries, 6000));
  }

  async restart() {
    if (this.destroyed) return;
    this.generation += 1;
    this.releaseServerStream();
    this.hls?.destroy();
    this.hls = null;
    this.retries = Math.max(0, this.retries);
    await this.start();
  }

  releaseServerStream() {
    const token = this.token;
    this.token = null;
    if (token) api.stopStream(token).catch(() => {});
  }

  setLoading(state) {
    this.tile.classList.toggle('loading', Boolean(state));
  }

  fail(message) {
    this.setLoading(false);
    this.tile.classList.add('error');
    const box = this.tile.querySelector('.tile-error');
    if (box) {
      box.hidden = false;
      box.textContent = message;
    }
    this.onStatus?.({ status: 'error', error: message });
  }

  async snapshot() {
    const video = this.video;
    if (video && video.videoWidth) {
      const canvas = document.createElement('canvas');
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext('2d').drawImage(video, 0, 0);
      downloadCanvas(canvas, this.camera.name);
      return;
    }
    // запасной вариант — снимок, сделанный сервером
    const response = await fetch(`/api/cameras/${encodeURIComponent(this.camera.id)}/snapshot?refresh=1`, { credentials: 'same-origin' });
    if (!response.ok) throw new Error('Снимок недоступен');
    const blob = await response.blob();
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `${safeFileName(this.camera.name)}_${stamp()}.jpg`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 5_000);
  }

  destroy() {
    this.destroyed = true;
    this.generation += 1;
    clearTimeout(this.retryTimer);
    this.hls?.destroy();
    this.hls = null;
    this.releaseServerStream();
  }
}

export function downloadCanvas(canvas, name) {
  const link = document.createElement('a');
  link.href = canvas.toDataURL('image/jpeg', 0.92);
  link.download = `${safeFileName(name)}_${stamp()}.jpg`;
  link.click();
}

export function safeFileName(value) {
  return String(value).trim().replace(/[^\wа-яА-ЯёЁ-]+/g, '_').slice(0, 40) || 'camera';
}

export function stamp() {
  const now = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}_${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
}
