"""Синтетические «скриншоты» шахматных досок для тестов.

Картинки рисуются из того же набора шаблонов фигур, что и распознавание,
но с другими цветами клеток, координатами, подсветкой последнего хода и
перспективными искажениями — чтобы проверить устойчивость пайплайна.
"""

from __future__ import annotations

import cv2
import numpy as np

from .pieces import TemplateSet, piece_mask
from .vision import CELL_PX

# светлая/тёмная клетка в стиле популярных онлайн-досок
THEMES = [
    ((235, 236, 208), (115, 149, 82)),     # классический зелёный (как на эталоне)
    ((222, 227, 230), (118, 150, 86)),     # «Chess.com green»
    ((214, 209, 199), (125, 135, 150)),    # серо-синий
    ((240, 217, 181), (181, 136, 99)),     # «wood»
]


def _piece_image(templates: TemplateSet, color: str, kind: str) -> np.ndarray:
    variants = templates.pieces[color][kind]
    return variants[0][0]


def render_position(templates: TemplateSet, board, theme: int = 0,
                    last_move=None, show_coords: bool = True,
                    cell: int = 88, highlight=(200, 220, 120)) -> np.ndarray:
    """Рисует позицию python-chess на клетчатой доске."""
    light, dark = THEMES[theme % len(THEMES)]
    size = cell * 8
    img = np.zeros((size, size, 3), np.uint8)
    for r in range(8):
        for c in range(8):
            color = light if (r + c) % 2 == 0 else dark
            img[r * cell:(r + 1) * cell, c * cell:(c + 1) * cell] = color

    if last_move is not None:
        for sq in (last_move.from_square, last_move.to_square):
            f, rk = sq % 8, sq // 8
            row, col = 7 - rk, f
            patch = img[row * cell:(row + 1) * cell, col * cell:(col + 1) * cell].astype(np.int16)
            hl = np.array(highlight, np.int16)
            img[row * cell:(row + 1) * cell, col * cell:(col + 1) * cell] = np.clip(
                patch * 0.45 + hl * 0.55, 0, 255).astype(np.uint8)

    for sq, piece in board.piece_map().items():
        f, rk = sq % 8, sq // 8
        row, col = 7 - rk, f
        color = "white" if piece.color else "black"
        kind = "PNBRQK"[piece.piece_type - 1]
        # как в реальных клиентах, фигура занимает ~86% клетки, по центру
        tpl = _piece_image(templates, color, kind)
        tpl_mask = piece_mask(tpl)                       # маска считается по шаблону
        side = int(round(cell * 0.86))
        small = cv2.resize(tpl, (side, side), interpolation=cv2.INTER_AREA)
        small_mask = cv2.resize(tpl_mask, (side, side), interpolation=cv2.INTER_NEAREST) > 0
        pad = (cell - side) // 2
        dst = img[row * cell:(row + 1) * cell, col * cell:(col + 1) * cell]
        region = dst[pad:pad + side, pad:pad + side]
        region[small_mask] = small[small_mask]

    if show_coords:
        # в реальных клиентах координаты подписаны на полях клеток тонким шрифтом
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = cell / 170
        for i in range(8):
            cv2.putText(img, chr(ord("a") + i), (i * cell + 3, size - 4), font,
                        scale, (70, 70, 70), 1, cv2.LINE_AA)
            cv2.putText(img, str(8 - i), (3, i * cell + int(cell / 5)), font,
                        scale, (70, 70, 70), 1, cv2.LINE_AA)
    return img


def put_on_desktop(board_img: np.ndarray, seed: int = 0,
                   perspective: bool = False) -> np.ndarray:
    """Кладёт доску на «фон рабочего стола» с посторонними элементами."""
    rng = np.random.default_rng(seed)
    h, w = board_img.shape[:2]
    pad = 60
    canvas = np.zeros((h + pad * 2, w + pad * 2 + 120, 3), np.uint8)
    canvas[:] = (rng.integers(40, 70), rng.integers(40, 70), rng.integers(45, 75))
    # «панель» справа
    canvas[:, w + pad:w + pad + 120] = (35, 38, 42)
    if perspective:
        src = np.float32([[0, 0], [w, 0], [w, h], [0, h]])
        dst = np.float32([[pad + 12, pad + 8], [pad + w - 8, pad + 2],
                          [pad + w - 16, pad + h - 4], [pad + 4, pad + h - 14]])
        m = cv2.getPerspectiveTransform(src, dst)
        warped = cv2.warpPerspective(board_img, m, (canvas.shape[1], canvas.shape[0]))
        mask = cv2.warpPerspective(np.full((h, w), 255, np.uint8), m,
                                   (canvas.shape[1], canvas.shape[0]))
        canvas[mask > 0] = warped[mask > 0]
    else:
        x = pad + int(rng.integers(-6, 6))
        y = pad + int(rng.integers(-6, 6))
        canvas[y:y + h, x:x + w] = board_img
    return canvas
