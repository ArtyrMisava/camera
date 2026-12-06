"""Панель кнопок под окном подсказки.

Окно `watch` — обычное окно OpenCV, а в нём нет ни кнопок, ни других
элементов управления. Поэтому панель рисуется сама: под кадром доски
появляется полоса с кнопками, а клики по ней разбираются вручную
(``cv2.setMouseCallback``).

Кнопки сделаны «картинкой», а не отдельным окном Tk: pygame/tkinter в
комплекте Python бывают не всегда, а OpenCV уже используется.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import cv2
import numpy as np

#: высота полосы с кнопками, px
PANEL_H = 46
#: отступы внутри полосы
PAD = 8
#: радиус скругления кнопок
RADIUS = 8

# цвета (BGR)
BG = (38, 38, 40)
BG_HOVER = (58, 58, 62)
FG = (240, 240, 240)
FG_ACTIVE = (90, 220, 90)
FG_WARN = (70, 190, 250)
BORDER = (90, 90, 95)

#: OpenCV рисует только латиницу, поэтому подписи — латинские;
#: эти символы всё равно заменяем на простые, чтобы не было квадратиков
ARROWS = {"←": "L", "→": "R", "↑": "U", "↓": "D", "−": "-", "…": ".",
          "‹": "<", "›": ">", "▸": ">", "◂": "<"}


@dataclass
class Button:
    """Кнопка панели: где она и что делает."""

    key: str                       # имя действия
    text: str                      # подпись
    hint: str = ""                 # всплывающая подсказка (показывается снизу)
    hotkey: str = ""               # клавиша-дублёр
    width: int = 0                 # 0 — посчитать по тексту
    x: int = 0
    w: int = 0
    color: Optional[Tuple[int, int, int]] = None   # цвет подписи


DEFAULT_BUTTONS: List[Button] = [
    Button("flip_turn", "Turn", "switch side to move", "]"),
    Button("freeze", "Freeze", "freeze the frame", "f"),
    Button("unfreeze", "Resume", "back to live frames", "u"),
    Button("reset", "Reset", "forget move history", "r"),
    Button("save", "Save", "save the frame with the hint", "s"),
    Button("quit", "Quit", "close the hint window", "q"),
]


def _fit_text(text: str, max_width: int, scale: float = 0.45,
              thick: int = 1) -> str:
    """Обрезает подпись, чтобы она влезла в кнопку."""
    out = text
    while out and cv2.getTextSize(out, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)[0][0] > max_width:
        out = out[:-2] + "…" if len(out) > 3 else out[:-1]
    return out


def _safe_text(text: str) -> str:
    """Убирает символы, которые OpenCV не умеет рисовать."""
    out = "".join(ARROWS.get(ch, ch) for ch in text)
    return "".join(ch if ord(ch) < 128 else "?" for ch in out)


class ControlPanel:
    """Полоса кнопок под кадром: рисует их и сообщает, куда нажали."""

    def __init__(self, buttons: Optional[Sequence[Button]] = None,
                 height: int = PANEL_H):
        self.height = int(height)
        self.buttons: List[Button] = list(buttons or DEFAULT_BUTTONS)
        self.width = 0
        self.view_height = 0               # высота кадра над панелью
        self.hover: Optional[str] = None
        self.flash: Dict[str, float] = {}      # key -> до какого времени подсветить

    # -- геометрия ----------------------------------------------------
    def reshape(self, width: int) -> None:
        """Раскладывает кнопки под ширину кадра."""
        self.width = max(240, int(width))
        gap = 5
        n = len(self.buttons)
        avail = self.width - PAD * 2 - gap * (n - 1)
        self.gap = gap
        # равные кнопки: раскладка не «прыгает» при смене подписей
        self.btn_w = max(34, avail // max(n, 1))
        self.btn_h = self.height - PAD * 2
        x = PAD
        for b in self.buttons:
            b.x = x
            b.w = self.btn_w
            x += self.btn_w + gap

    def _hit(self, x: int, y: int) -> Optional[Button]:
        if y < 0 or y > self.btn_h + PAD:
            return None
        for b in self.buttons:
            if b.x <= x <= b.x + b.w:
                return b
        return None

    # -- события ------------------------------------------------------
    def on_mouse(self, event: int, x: int, y: int, flags=0,
                 param=None) -> Optional[str]:
        """Обработчик клика: возвращает имя действия или None."""
        if event == cv2.EVENT_MOUSEMOVE:
            hit = self._hit(x, y)
            self.hover = hit.key if hit else None
            return None
        if event == cv2.EVENT_LBUTTONDOWN:
            hit = self._hit(x, y)
            if hit is not None:
                return hit.key
        return None

    def set_label(self, key: str, text: str) -> None:
        for b in self.buttons:
            if b.key == key:
                b.text = text

    def highlight(self, key: str, seconds: float) -> None:
        """Короткая подсветка кнопки после нажатия (чтобы был отклик)."""
        import time
        self.flash[key] = time.time() + seconds

    # -- отрисовка ----------------------------------------------------
    def render(self, active: Dict[str, bool] | None = None) -> np.ndarray:
        """Возвращает полосу с кнопками (высота — self.height)."""
        active = active or {}
        img = np.empty((self.height, self.width, 3), np.uint8)
        img[:] = BG
        import time
        now = time.time()
        scale, thick = 0.45, 1
        for b in self.buttons:
            if b.w == 0:
                continue
            x0, y0 = b.x, PAD
            x1, y1 = b.x + b.w, PAD + self.btn_h
            hovered = self.hover == b.key
            flashed = self.flash.get(b.key, 0.0) > now
            on = active.get(b.key, False)
            color = (70, 130, 70) if on else (BG_HOVER if (hovered or flashed) else BG)
            cv2.rectangle(img, (x0, y0), (x1, y1), color, -1, cv2.LINE_AA)
            cv2.rectangle(img, (x0, y0), (x1, y1),
                          FG_ACTIVE if on else BORDER, 1, cv2.LINE_AA)
            text = _safe_text(b.text)
            text = _fit_text(text, b.w - 8, scale, thick)
            (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thick)
            tx = x0 + max(4, (b.w - tw) // 2)
            ty = y0 + (self.btn_h + th) // 2 - 1
            col = b.color or (FG_ACTIVE if on else FG)
            if b.key in ("quit",):
                col = FG_WARN if hovered else FG
            cv2.putText(img, text, (tx, ty), cv2.FONT_HERSHEY_SIMPLEX, scale, col,
                        thick, cv2.LINE_AA)
        return img

    def stack(self, frame: np.ndarray, active: Dict[str, bool] | None = None,
              note: str = "") -> np.ndarray:
        """Приклеивает панель под кадром.

        Статус (`note`) рисуется поверх самого кадра, а не в полосе кнопок:
        иначе он наезжает на последнюю кнопку.
        """
        if frame is None:
            frame = np.zeros((120, self.width, 3), np.uint8)
        w = frame.shape[1]
        if w != self.width:
            self.reshape(w)
        if note:
            frame = draw_toast(frame, note)
        bar = self.render(active)
        return np.vstack([frame, bar])


def draw_toast(frame: np.ndarray, text: str, color=FG_ACTIVE) -> np.ndarray:
    """Плашка со статусом внизу кадра («кадр заморожен», «ход: белые»)."""
    out = frame.copy()          # исходный кадр нужен ещё для «Сохранить»
    h, w = out.shape[:2]
    text = _safe_text(text)
    if not text:
        return out
    (tw, th), base = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
    x0, y0 = PAD, h - PAD - th - base - 6
    x1, y1 = min(w - PAD, x0 + tw + 12), h - PAD
    cv2.rectangle(out, (x0, y0), (x1, y1), (20, 20, 20), -1, cv2.LINE_AA)
    cv2.rectangle(out, (x0, y0), (x1, y1), color, 1, cv2.LINE_AA)
    cv2.putText(out, text, (x0 + 6, y1 - base - 3), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                color, 1, cv2.LINE_AA)
    return out


def mouse_to_canvas(event: int, x: int, y: int, view_h: int) -> Tuple[bool, int, int]:
    """Переводит координаты клика в координаты панели (или кадра).

    Возвращает ``(в_панели, x, y)``: если клик ниже кадра — приводим y
    к координатам полосы, иначе отдаём как есть.
    """
    if y >= view_h:
        return True, x, y - view_h
    return False, x, y
