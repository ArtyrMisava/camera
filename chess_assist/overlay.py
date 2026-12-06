"""Отрисовка подсказки поверх скриншота."""

from __future__ import annotations

from typing import Optional, Sequence, Tuple

import cv2
import numpy as np

GREEN = (80, 200, 80)
RED = (60, 60, 220)
YELLOW = (40, 210, 250)


def _sq_center(quad: np.ndarray, file_: int, rank_from_top: int,
               cell: int, pad_top: int, pad_left: int) -> Tuple[int, int]:
    """Пиксельный центр клетки на исходном кадре (для уже выровненной доски)."""
    x = pad_left + (file_ + 0.5) * cell
    y = pad_top + (rank_from_top + 0.5) * cell
    return int(round(x)), int(round(y))


def overlay_moves(img: np.ndarray, board_quad: Optional[np.ndarray],
                  best_move: Optional[str], arrow: bool = True,
                  highlight: Optional[Sequence[str]] = None,
                  label: str = "", alpha: float = 0.55) -> np.ndarray:
    """Рисует стрелку лучшего хода и подсветку клеток.

    best_move — ход в UCI ('e2e4'). Доска считается выровненной по
    board_quad (TL, TR, BR, BL); если quad=None, считается, что доска
    занимает весь кадр.
    """
    out = img.copy()
    h, w = img.shape[:2]
    if board_quad is None:
        board_quad = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
    quad = np.asarray(board_quad, np.float32)
    cell_w = (np.linalg.norm(quad[1] - quad[0]) + np.linalg.norm(quad[2] - quad[3])) / 2 / 8
    cell_h = (np.linalg.norm(quad[3] - quad[0]) + np.linalg.norm(quad[2] - quad[1])) / 2 / 8

    def sq_point(name: str) -> Tuple[int, int]:
        f = ord(name[0]) - ord("a")
        r = 8 - int(name[1])
        u, v = (f + 0.5) / 8, (r + 0.5) / 8
        x = (1 - v) * ((1 - u) * quad[0] + u * quad[1]) + v * ((1 - u) * quad[3] + u * quad[2])
        return int(round(x[0])), int(round(x[1]))

    def sq_poly(name: str) -> np.ndarray:
        f = ord(name[0]) - ord("a")
        r = 8 - int(name[1])
        pts = []
        for du, dv in ((0, 0), (1, 0), (1, 1), (0, 1)):
            u, v = (f + du) / 8, (r + dv) / 8
            x = (1 - v) * ((1 - u) * quad[0] + u * quad[1]) + v * ((1 - u) * quad[3] + u * quad[2])
            pts.append(x)
        return np.array(pts, np.int32)

    layer = out.copy()

    for name in (highlight or []):
        cv2.fillPoly(layer, [sq_poly(name)], YELLOW)

    if best_move:
        frm, to = best_move[:2], best_move[2:4]
        # подсветка хода
        for name, color in ((frm, YELLOW), (to, GREEN)):
            cv2.polylines(layer, [sq_poly(name)], True, color, 3)
            cv2.fillPoly(layer, [sq_poly(name)], color)
        p1, p2 = sq_point(frm), sq_point(to)
        thick = max(2, int(cell_w / 8))
        cv2.circle(layer, p1, max(4, int(cell_w / 5)), YELLOW, -1, cv2.LINE_AA)
        if arrow:
            # стрелку чуть укорачиваем, чтобы наконечник был виден целиком
            vec = np.array(p2, np.float32) - np.array(p1, np.float32)
            norm = float(np.linalg.norm(vec)) or 1.0
            start = np.array(p1, np.float32) + vec / norm * cell_w * 0.28
            end = np.array(p2, np.float32) - vec / norm * cell_w * 0.10
            cv2.arrowedLine(layer, tuple(start.astype(int)), tuple(end.astype(int)),
                            (30, 160, 30), thick, cv2.LINE_AA, tipLength=0.30)
            cv2.arrowedLine(layer, tuple(start.astype(int)), tuple(end.astype(int)),
                            GREEN, max(1, thick - 2), cv2.LINE_AA, tipLength=0.30)
        # кружок «сюда ставить/бить»
        cv2.circle(layer, p2, max(6, int(cell_w / 3)), GREEN, max(2, int(cell_w / 12)), cv2.LINE_AA)

    out = cv2.addWeighted(layer, alpha, out, 1 - alpha, 0)

    if label:
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale = max(0.5, cell_w / 60)
        thick = max(1, int(scale * 2))
        (tw, th), base = cv2.getTextSize(label, font, scale, thick)
        x, y = 10, int(10 + th)
        cv2.rectangle(out, (x - 6, y - th - 6), (x + tw + 6, y + base + 2), (20, 20, 20), -1)
        cv2.putText(out, label, (x, y), font, scale, (255, 255, 255), thick, cv2.LINE_AA)
    return out
