"""Выбор окна на экране (Windows) и захват его содержимого.

Пользователь не обязан знать координаты доски: он выбирает окно с игрой,
а программа сама следит за его клиентской областью. Захват идёт по экранным
координатам этой области, поэтому окно можно двигать — сместится и кадр,
а найденная доска останется на том же месте относительно окна.

Модуль работает только на Windows; на других системах остаются варианты
``--region`` и ``--source screen``.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from dataclasses import dataclass
from typing import List, Optional, Tuple

import cv2
import numpy as np

IS_WINDOWS = sys.platform.startswith("win")

# без этого Windows отдаёт «логические» координаты и захват съезжает на
# мониторах с масштабированием (125%, 150% и т.п.)
if IS_WINDOWS:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)      # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    x: int
    y: int
    w: int
    h: int
    minimized: bool = False

    @property
    def rect(self) -> Tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    @property
    def area(self) -> int:
        return self.w * self.h

    def __str__(self) -> str:
        state = " [свёрнуто]" if self.minimized else ""
        return f"{self.title} — {self.w}x{self.h} в ({self.x},{self.y}){state}"


def _client_rect(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """Клиентская область окна в экранных координатах: (x, y, w, h)."""
    user32 = ctypes.windll.user32
    rect = ctypes.wintypes.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        return None
    point = ctypes.wintypes.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(point)):
        return None
    return point.x, point.y, w, h


def _is_cloaked(hwnd: int) -> bool:
    """Скрытые (виртуальные) окна UWP: они «видимы», но на экране их нет."""
    try:
        value = ctypes.c_int(0)
        dwm = ctypes.windll.dwmapi
        res = dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(value), ctypes.sizeof(value))
        return res == 0 and value.value != 0
    except Exception:
        return False


def list_windows(min_size: int = 200) -> List[WindowInfo]:
    """Видимые окна с заголовком, крупнее min_size пикселей, по убыванию площади."""
    if not IS_WINDOWS:
        return []
    user32 = ctypes.windll.user32
    result: List[WindowInfo] = []
    own_pid = ctypes.windll.kernel32.GetCurrentProcessId()

    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title == "chess-assist":
            return True
        # окна-«инструменты» и скрытые UWP
        ex_style = user32.GetWindowLongW(hwnd, -20)          # GWL_EXSTYLE
        if ex_style & 0x00000080:                            # WS_EX_TOOLWINDOW
            return True
        if _is_cloaked(hwnd):
            return True
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own_pid:
            return True
        rect = _client_rect(hwnd)
        if rect is None:
            return True
        x, y, w, h = rect
        if w < min_size or h < min_size:
            return True
        result.append(WindowInfo(hwnd=int(hwnd), title=title, x=x, y=y, w=w, h=h,
                                 minimized=bool(user32.IsIconic(hwnd))))
        return True

    user32.EnumWindows(EnumProc(callback), 0)
    result.sort(key=lambda w: -w.area)
    return result


def find_window(pattern: str, windows: Optional[List[WindowInfo]] = None) -> Optional[WindowInfo]:
    """Ищет окно по части заголовка (без учёта регистра)."""
    windows = list_windows() if windows is None else windows
    low = pattern.lower()
    exact = [w for w in windows if w.title.lower() == low]
    if exact:
        return exact[0]
    partial = [w for w in windows if low in w.title.lower()]
    return partial[0] if partial else None


def pick_window(windows: Optional[List[WindowInfo]] = None,
                input_fn=input) -> WindowInfo:
    """Показывает нумерованный список окон и просит выбрать одно."""
    windows = list_windows() if windows is None else windows
    if not windows:
        raise RuntimeError("Не нашёл ни одного окна. Откройте игру и запустите снова.")
    print("\nОкна на экране:")
    for i, w in enumerate(windows[:25], 1):
        print(f"  {i:2d}. {w}")
    while True:
        raw = input_fn(f"\nНомер окна с шахматной доской [1]: ").strip()
        if raw == "":
            return windows[0]
        if raw.isdigit() and 1 <= int(raw) <= min(len(windows), 25):
            return windows[int(raw) - 1]
        # можно ввести и часть заголовка
        found = find_window(raw, windows)
        if found is not None:
            return found
        print("Не понял. Введите номер из списка или часть заголовка окна.")


def _capture_printwindow(hwnd: int, w: int, h: int) -> Optional[np.ndarray]:
    """Снимок содержимого окна, даже если его перекрыли другие окна.

    PrintWindow с флагом PW_RENDERFULLCONTENT (2) просит Windows отрисовать
    окно в наш буфер; для Chrome/Edge/Firefox и большинства игр это работает.
    Возвращает BGR-кадр или None, если способ не сработал.
    """
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        return None
    mfc_dc = gdi32.CreateCompatibleDC(hwnd_dc)
    bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
    old = gdi32.SelectObject(mfc_dc, bmp)
    ok = user32.PrintWindow(hwnd, mfc_dc, 2)
    buf = ctypes.create_string_buffer(w * h * 4)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32)]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.c_uint32 * 3)]

    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = w
    info.bmiHeader.biHeight = -h            # сверху вниз
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = 0        # BI_RGB
    lines = gdi32.GetDIBits(mfc_dc, bmp, 0, h, buf, ctypes.byref(info), 0)

    gdi32.SelectObject(mfc_dc, old)
    gdi32.DeleteObject(bmp)
    gdi32.DeleteDC(mfc_dc)
    user32.ReleaseDC(hwnd, hwnd_dc)
    if not ok or lines == 0:
        return None
    img = np.frombuffer(buf.raw, np.uint8).reshape(h, w, 4)
    return np.ascontiguousarray(img[:, :, :3])


def _looks_blank(img: np.ndarray) -> bool:
    """Пустой (чёрный/одноцветный) кадр — значит захват содержимого не удался."""
    if img is None or img.size == 0:
        return True
    small = img[::4, ::4]
    return float(np.percentile(small, 99) - np.percentile(small, 1)) < 8


class WindowSource:
    """Источник кадров: клиентская область выбранного окна."""

    def __init__(self, window: WindowInfo, capture_mode: str = "auto",
                 interval_report: float = 5.0):
        if not IS_WINDOWS:
            raise RuntimeError("Захват окна поддерживается только на Windows. "
                               "Используйте --region X,Y,W,H или --source screen.")
        import mss
        self.window = window
        self._mss = mss.mss()
        self._last_rect: Optional[Tuple[int, int, int, int]] = None
        self._last_report = 0.0
        self._interval_report = interval_report
        self.capture_mode = capture_mode          # auto | window | screen
        self.last_method = "-"

    # -- геометрия ---------------------------------------------------
    def _rect(self) -> Optional[Tuple[int, int, int, int]]:
        rect = _client_rect(self.window.hwnd)
        if rect is None:
            # окно свернули — отдаём последнюю известную область
            return self._last_rect
        self._last_rect = rect
        return rect

    @property
    def screen_rect(self) -> Optional[Tuple[int, int, int, int]]:
        """Текущая область окна на экране (для размещения превью рядом)."""
        return self._rect()

    @property
    def alive(self) -> bool:
        """Окно ещё существует (не закрыто)."""
        try:
            return bool(ctypes.windll.user32.IsWindow(self.window.hwnd))
        except Exception:
            return True

    # -- захват ------------------------------------------------------
    def grab(self) -> Optional[np.ndarray]:
        if ctypes.windll.user32.IsIconic(self.window.hwnd):
            return None                     # окно свёрнуто, кадра нет
        rect = self._rect()
        if rect is None:
            return None
        x, y, w, h = rect

        # 1) сначала пробуем снять само окно: тогда наши окна подсказок и
        #    консоль могут спокойно висеть поверх игры
        if self.capture_mode in ("auto", "window"):
            img = _capture_printwindow(self.window.hwnd, w, h)
            if img is not None and not _looks_blank(img):
                self.last_method = "window"
                return img
            if self.capture_mode == "window":
                self.last_method = "window (пусто)"
                return img

        # 2) иначе — копия области экрана (наши окна не должны её перекрывать)
        shot = self._mss.grab({"left": x, "top": y, "width": w, "height": h})
        img = np.ascontiguousarray(np.asarray(shot, dtype=np.uint8)[:, :, :3])
        self.last_method = "screen"
        return img

    def close(self) -> None:
        try:
            self._mss.close()
        except Exception:
            pass


def screen_size() -> Tuple[int, int]:
    """Размер экрана в пикселях."""
    try:
        import mss
        with mss.mss() as s:
            m = s.monitors[1]
            return int(m["width"]), int(m["height"])
    except Exception:
        return 1920, 1080


def fit_preview(size: tuple, max_side: int = 560) -> tuple:
    """Уменьшает окно превью, чтобы оно не закрывало игру целиком."""
    w, h = size
    scale = min(1.0, max_side / max(w, h))
    return int(w * scale), int(h * scale)


def place_beside(target: Tuple[int, int, int, int], size: Tuple[int, int],
                 margin: int = 16) -> Tuple[int, int]:
    """Координаты для окна превью, чтобы оно не перекрывало окно игры."""
    tx, ty, tw, th = target
    pw, ph = size
    sw, sh = screen_size()
    candidates = [
        (tx + tw + margin, ty),                   # справа
        (tx - pw - margin, ty),                   # слева
        (tx, ty + th + margin - 40),              # снизу
        (tx + tw - pw, ty + th - ph - 40),        # внутри справа-снизу
        (margin, margin),                         # угол экрана
    ]
    for x, y in candidates:
        if 0 <= x and x + pw <= sw and 0 <= y and y + ph <= sh:
            return x, y
    return max(0, min(sw - pw, margin)), max(0, min(sh - ph, margin))


def draw_window_marker(img: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Служебная отрисовка найденной доски (для отладки выбора окна)."""
    out = img.copy()
    cv2.polylines(out, [np.asarray(quad, np.int32).reshape(-1, 1, 2)], True, (0, 0, 255), 3)
    return out
