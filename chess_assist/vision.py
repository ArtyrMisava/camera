"""Поиск шахматной доски на скриншоте и нарезка её на 64 клетки.

Модуль ничего не знает о фигурах: на вход подаётся кадр (BGR, numpy),
на выходе — выровненное изображение доски и матрица клеток.

Ключевые идеи:

* доска ищется как область, закрашенная двумя цветами (перебор пар
  доминирующих цветов кадра, морфология, контур);
* «правильность» найденной доски оценивается :func:`checkerboard_score` —
  по цвету уголков клеток (там фигур почти не бывает) с привязкой к
  стандартному правилу «a1 — тёмное поле», чтобы сдвиг на полклетки
  не считался верным;
* границы уточняются локальным подъёмом по :func:`alignment_score`.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple

import cv2
import numpy as np

CELL_PX = 64
BOARD_PX = CELL_PX * 8          # 512


@dataclass
class BoardView:
    """Результат поиска доски на кадре."""

    image: np.ndarray                     # BOARD_PX x BOARD_PX, BGR, выровнено
    quad: np.ndarray                      # 4x2 float32, углы в координатах кадра
    cells: List[List[np.ndarray]]         # cells[row][col] — клетка CELL_PX
    score: float                          # уверенность 0..1

    def cell(self, row: int, col: int) -> np.ndarray:
        return self.cells[row][col]


# --------------------------------------------------------------------------
# геометрия
# --------------------------------------------------------------------------
def _order_quad(pts: np.ndarray) -> np.ndarray:
    """Упорядочивает 4 точки: TL, TR, BR, BL."""
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()          # y - x
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)],
                     pts[np.argmax(s)], pts[np.argmax(d)]], dtype=np.float32)


def _quad_area(q: np.ndarray) -> float:
    x, y = q[:, 0], q[:, 1]
    return 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def warp_board(img: np.ndarray, quad: np.ndarray, size: int = BOARD_PX) -> np.ndarray:
    """Перспективное выравнивание области quad в квадрат size x size."""
    dst = np.array([[0, 0], [size - 1, 0], [size - 1, size - 1], [0, size - 1]], np.float32)
    m = cv2.getPerspectiveTransform(np.asarray(quad, np.float32), dst)
    return cv2.warpPerspective(img, m, (size, size), flags=cv2.INTER_AREA)


def quad_from_box(x: int, y: int, w: int, h: int) -> np.ndarray:
    return np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], np.float32)


def draw_quad(img: np.ndarray, quad: np.ndarray, color=(0, 0, 255), thickness: int = 3) -> np.ndarray:
    out = img.copy()
    cv2.polylines(out, [quad.reshape(-1, 1, 2).astype(np.int32)], True, color, thickness)
    return out


# --------------------------------------------------------------------------
# признаки «это точно доска, и она нарезана верно»
# --------------------------------------------------------------------------
def _blocks(board: np.ndarray) -> np.ndarray:
    """Доска 8x8 клеток как массив (8, b, 8, b, 3)."""
    n = board.shape[0]
    b = n // 8
    return board[:8 * b, :8 * b].reshape(8, b, 8, b, 3)


def _cell_corner_colors(board: np.ndarray) -> np.ndarray:
    """Цвета четырёх уголков каждой клетки, форма (8, 8, 4, 3).

    Углы клетки почти никогда не перекрыты фигурой, поэтому именно по ним
    видно и цвет поля, и правильность выравнивания: при сдвиге на полклетки
    углы попадают на разные поля и перестают совпадать.
    """
    blk = _blocks(board)
    b = blk.shape[1]
    inset = max(1, round(b * 0.06))
    p = max(3, round(b * 0.14))
    c0, c1 = inset, inset + p
    e0, e1 = b - inset - p, b - inset
    corners = [
        blk[:, c0:c1, :, c0:c1],
        blk[:, c0:c1, :, e0:e1],
        blk[:, e0:e1, :, c0:c1],
        blk[:, e0:e1, :, e0:e1],
    ]
    out = np.zeros((8, 8, 4, 3), np.float32)
    for i, patch in enumerate(corners):
        out[:, :, i] = np.median(patch.reshape(patch.shape[0], patch.shape[1],
                                              patch.shape[2], patch.shape[3], 3)
                                 .reshape(8, 8, -1, 3), axis=2)
    return out


def _cell_stats(board: np.ndarray, work: int = 128) -> Tuple[np.ndarray, np.ndarray]:
    """(доля клетки, не совпадающая с фоном; доля этой маски на краю клетки).

    Считается на уменьшенной копии доски — для этой метрики мелкие детали
    не нужны, а скорость важна: она вызывается тысячи раз при подгонке сетки.
    """
    small = cv2.resize(board, (work, work), interpolation=cv2.INTER_AREA)
    blk = _blocks(small)                                   # (8, b, 8, b, 3)
    b = blk.shape[1]
    flat = blk.transpose(0, 2, 1, 3, 4).reshape(8, 8, b * b, 3)
    kb = max(1, b // 16)
    ring = np.concatenate([
        blk[:, :kb].transpose(0, 2, 1, 3, 4).reshape(8, 8, -1, 3),
        blk[:, -kb:].transpose(0, 2, 1, 3, 4).reshape(8, 8, -1, 3),
        blk.transpose(0, 2, 1, 3, 4)[:, :, :, :kb].reshape(8, 8, -1, 3),
        blk.transpose(0, 2, 1, 3, 4)[:, :, :, -kb:].reshape(8, 8, -1, 3),
    ], axis=2)
    bg = np.median(ring, axis=2)
    mask = np.linalg.norm(flat - bg[:, :, None, :], axis=3) > 30   # (8,8,b*b)
    area = mask.mean(axis=2)
    border = np.zeros((b, b), bool)
    k = max(1, b // 20)
    border[:k, :] = True
    border[-k:, :] = True
    border[:, :k] = True
    border[:, -k:] = True
    border = border.ravel()
    total = mask.sum(axis=2)
    on_border = (mask * border[None, None]).sum(axis=2)
    return area, on_border / np.maximum(total, 1)


def cut_quality(board: np.ndarray) -> float:
    """Насколько фигуры «попали» в свои клетки (1 — идеально).

    При сдвинутой нарезке фигуры разрезаны границами клеток: у них заметная
    часть маски оказывается на краю клетки. Берём медиану по клеткам с
    фигурами — рамки, координаты и артефакты перспективы её не сбивают.
    """
    area, ratio = _cell_stats(board)
    sel = (area >= 0.12) & (area <= 0.62)
    if sel.sum() < 2:
        return 1.0
    med = float(np.median(ratio[sel]))
    return float(np.clip(1.0 - max(0.0, med - 0.22) / 0.30, 0.0, 1.0))


def grid_consistency(board: np.ndarray, rows: Optional[np.ndarray] = None) -> float:
    """Проверка, что границы клеток лежат на границах полей.

    На настоящих границах полей перепад яркости есть почти всегда, а если
    нарезка сдвинута, «граница» проходит по середине поля. Считается только
    по видимым строкам: перекрытый кусок доски не должен портить оценку.
    """
    n = board.shape[0]
    b = n // 8
    gray = cv2.cvtColor(board, cv2.COLOR_BGR2GRAY).astype(np.float32)
    step = max(2, n // 64)
    col_e = np.abs(np.diff(gray, axis=1))
    row_e = np.abs(np.diff(gray, axis=0))
    if rows is None or int(np.sum(rows)) < 2:
        rows = np.ones(8, bool)
    rows = np.asarray(rows, bool)
    rsel = np.concatenate([np.arange(r * b, (r + 1) * b) for r in range(8) if rows[r]])
    col_e = col_e[rsel].mean(axis=0)

    def at(arr, pos):
        pos = min(max(pos, 0), len(arr) - 1)
        lo, hi = max(pos - step, 0), min(pos + step + 1, len(arr))
        return float(arr[lo:hi].max())

    lines = [c * b for c in range(1, 8)]
    # достаточно вертикальных границ: они есть внутри каждой видимой строки
    if float(np.mean(col_e)) < 1e-6:
        return 0.6
    base = float(np.mean(col_e)) + 1e-6
    on = min(at(col_e, p) for p in lines)
    off = max(1, b // 2)
    inside = max(at(col_e, p + off) for p in lines)
    return float(np.clip(0.55 + 0.45 * (on - inside) / (base * 0.5), 0.0, 1.0))


def _visible_rows(means: np.ndarray) -> np.ndarray:
    """Строки доски, где реально видно чередование полей."""
    lum = means @ np.array([0.114, 0.587, 0.299], np.float32)
    grid = lum.reshape(8, 8)
    return grid.std(axis=1) > 8.0


def checkerboard_score(board: np.ndarray) -> float:
    """Оценивает, правда ли на картинке ШАХМАТНАЯ доска 8x8, верно нарезанная.

    Главный признак — соседние клетки различаются по цвету: на настоящей
    доске это выполняется всегда, а при сдвинутой нарезке клетка попадает на
    два поля и «соседи» сливаются. Признак не зависит от темы оформления и
    подсветки ходов, поэтому работает на разных сайтах.

    Считается по видимой части: если низ доски закрыт другим окном
    (консолью, панелью), верхняя часть всё равно уверенно узнаётся.
    """
    corners = _cell_corner_colors(board)
    means = corners.reshape(-1, 4, 3).mean(axis=1)
    if means.std() < 2.0:
        return 0.0

    rows = _visible_rows(means)
    if rows.sum() < 2:
        return 0.0
    grid = means.reshape(8, 8, 3)
    lum = means @ np.array([0.114, 0.587, 0.299], np.float32)
    lum = lum.reshape(8, 8)

    # контраст между соседними клетками, только в видимых строках
    pairs = []
    for r in range(8):
        if not rows[r]:
            continue
        for c in range(7):
            if abs(lum[r, c] - lum[r, c + 1]) > 6.0:
                pairs.append((grid[r, c], grid[r, c + 1]))
    for r in range(7):
        if not (rows[r] and rows[r + 1]):
            continue
        for c in range(8):
            if abs(lum[r, c] - lum[r + 1, c]) > 6.0:
                pairs.append((grid[r, c], grid[r + 1, c]))
    if len(pairs) < 8:
        return 0.0
    dists = np.array([np.linalg.norm(a - b) for a, b in pairs], np.float32)
    contrast = float(np.clip((np.median(dists) - 12.0) / 45.0, 0.0, 1.0))

    # насколько ровно нарезаны клетки: углы клетки одного цвета
    dev = np.median(np.linalg.norm(corners.reshape(-1, 4, 3) - means[:, None, :], axis=2),
                    axis=1).reshape(8, 8)
    dev_v = np.concatenate([dev[rows].ravel()]) if rows.any() else dev.ravel()
    consistency = float(np.mean(np.clip(1.0 - dev_v / 60.0, 0.0, 1.0) ** 2))

    coverage = 0.7 + 0.3 * float(rows.mean())     # видно мало — доверия меньше
    return float(contrast * (0.6 * consistency + 0.4) * coverage
                 * grid_consistency(board, rows))


def alignment_score(board: np.ndarray) -> float:
    """Итоговая оценка правильности нарезки доски (0..1)."""
    base = checkerboard_score(board)
    if base <= 0.0:
        return 0.0
    return float(base * (0.6 + 0.4 * cut_quality(board)))


# --------------------------------------------------------------------------
# поиск четырёхугольника доски
# --------------------------------------------------------------------------
def _candidate_quads(img: np.ndarray, max_colors: int = 10) -> Iterable[np.ndarray]:
    """Кандидаты на границы доски: области, закрашенные двумя доминирующими цветами."""
    h, w = img.shape[:2]
    total = h * w
    q = (img // 12) * 12
    colors, counts = np.unique(q.reshape(-1, 3), axis=0, return_counts=True)
    order = np.argsort(-counts)
    palette: List[np.ndarray] = []
    for i in order:
        if counts[i] < 0.01 * total:
            break
        c = colors[i].astype(np.float32)
        if any(np.linalg.norm(c - p) < 24 for p in palette):
            continue
        palette.append(c)
        if len(palette) >= max_colors:
            break

    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    for a, b in itertools.combinations(palette, 2):
        f = img.astype(np.float32)
        mask = (np.linalg.norm(f - a, axis=2) < 26) | (np.linalg.norm(f - b, axis=2) < 26)
        mask = (mask.astype(np.uint8)) * 255
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=3)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for cnt in contours:
            area = cv2.contourArea(cnt)
            if area < 0.05 * total:
                continue
            rect = cv2.minAreaRect(cnt)
            (_, _), (rw, rh), _ = rect
            if rw < 10 or rh < 10:
                continue
            if not 0.55 <= rw / rh <= 1.8:
                continue
            if area / max(rw * rh, 1e-6) < 0.8:
                continue
            peri = cv2.arcLength(cnt, True)
            approx = cv2.approxPolyDP(cnt, 0.02 * peri, True)
            if len(approx) == 4:
                yield _order_quad(approx.reshape(4, 2))
            else:
                yield _order_quad(cv2.boxPoints(rect))


def _separate_color_regions(img: np.ndarray) -> np.ndarray:
    """Метки «кто это по цвету» для каждого пикселя.

    Каждый пиксель отношу к ближайшему из доминирующих цветов кадра. Клетки
    доски — это отдельные квадратные области одного цвета; такая метка не
    зависит от точного оттенка (сглаживание при пересчёте), поэтому клетки
    не слипаются и их легко перечислить.
    """
    h, w = img.shape[:2]
    total = float(h * w)
    q = (img // 12) * 12
    colors, counts = np.unique(q.reshape(-1, 3), axis=0, return_counts=True)
    order = np.argsort(-counts)
    palette: List[np.ndarray] = []
    for i in order:
        if counts[i] < 0.005 * total:
            break
        color = colors[i].astype(np.float32)
        if any(np.linalg.norm(color - p) < 20 for p in palette):
            continue
        palette.append(color)
        if len(palette) >= 8:
            break
    if len(palette) < 2:
        return np.zeros((h, w, 2), np.int32), np.zeros((0, 3), np.float32)
    flat = img.reshape(-1, 3)
    nearest = np.zeros(len(flat), np.int32)
    best = np.full(len(flat), np.inf, np.float32)
    for i, color in enumerate(palette):
        d = np.linalg.norm(flat - color, axis=1)
        closer = d < best
        best[closer] = d[closer]
        nearest[closer] = i
    return (np.stack([nearest.reshape(h, w),
                      best.reshape((h, w)).astype(np.int32)], axis=-1),
            np.array(palette, np.float32))


def _cluster_positions(values: List[float], tol: float) -> List[float]:
    """Склеивает близкие координаты в одну (центры клеток одной линии)."""
    if not values:
        return []
    out: List[List[float]] = []
    for v in sorted(values):
        if out and abs(v - out[-1][-1]) <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [float(np.mean(g)) for g in out]


def _edge_profiles(img: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """Сила вертикальных и горизонтальных перепадов по кадру (края доски)."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    col = np.abs(np.diff(gray, axis=1)).mean(axis=0)
    row = np.abs(np.diff(gray, axis=0)).mean(axis=1)
    return col, row


def _edge_strength(profile: np.ndarray, pos: float, win: int = 3) -> float:
    if len(profile) == 0:
        return 0.0
    lo = max(int(round(pos)) - win, 0)
    hi = min(int(round(pos)) + win + 1, len(profile))
    if hi <= lo:
        return 0.0
    return float(profile[lo:hi].max())


def _grid_candidates(img: np.ndarray, max_colors: int = 8,
                     max_per_axis: int = 8) -> List[np.ndarray]:
    """Кандидаты на доску по «сетке из отдельных клеток».

    Клетки одного цвета — отдельные квадраты одинакового размера, стоящие
    через одну клетку доски. По расстоянию между ними точно известен размер
    клетки, а положение доски восстанавливается с точностью до одной клетки.

    Работает, когда доска занимает лишь часть экрана и даже когда её часть
    закрыта другим окном: хватает нескольких видимых клеток.
    """
    h, w = img.shape[:2]
    total = float(h * w)
    labels, palette = _separate_color_regions(img)
    nearest = labels[:, :, 0]
    result: List[np.ndarray] = []
    col_prof, row_prof = _edge_profiles(img)

    for color_id in range(min(len(palette), max_colors)):
        mask = (nearest == color_id).astype(np.uint8)
        if mask.sum() < 0.002 * total:
            continue
        # эрозия: после масштабирования клетки одного цвета смыкаются общим
        # угловым пикселем и без неё слипаются в одно пятно
        mask = cv2.erode(mask, np.ones((3, 3), np.uint8))
        n, _comp, stats, _centroids = cv2.connectedComponentsWithStats(mask, 4)
        cells = []
        for k in range(1, n):
            x, y, cw, ch, area = stats[k]
            if area < 0.00005 * total:
                continue
            if cw < 8 or ch < 8:
                continue
            if not 0.8 <= cw / ch <= 1.25:
                continue
            # клетка не должна быть сцеплена с соседкой сверху/снизу
            m = max(2, cw // 6)
            above = nearest[max(y - 2, 1):max(y - 1, 2), x + m:x + cw - m]
            below = nearest[y + ch + 1:y + ch + 2, x + m:x + cw - m]
            if color_id in above or color_id in below:
                continue
            cells.append((x + cw / 2.0, y + ch / 2.0, float(max(cw, ch))))
        if len(cells) < 3:
            continue

        side = float(np.median([c[2] for c in cells]))
        cells = [c for c in cells if abs(c[2] - side) <= 0.3 * side]
        if len(cells) < 3:
            continue

        xs = _cluster_positions([c[0] for c in cells], side * 0.45)
        ys = _cluster_positions([c[1] for c in cells], side * 0.45)
        if not xs:
            continue

        # шаг между клетками одного цвета — ровно две клетки доски
        dx = float(np.median(np.diff(xs))) if len(xs) > 1 else 0.0
        dy = float(np.median(np.diff(ys))) if len(ys) > 1 else 0.0
        pitches = []
        if dx and 0.75 <= dx / side <= 1.4:
            pitches.append(dx)
        elif dx and 1.7 <= dx / side <= 2.5:
            pitches.append(dx / 2.0)
        if dy and 0.75 <= dy / side <= 1.4:
            pitches.append(dy)
        elif dy and 1.7 <= dy / side <= 2.5:
            pitches.append(dy / 2.0)
        # эрозия убирает по пикселю с каждой стороны — добавляем их обратно
        pitch = float(np.median(pitches)) if pitches else side + 2.0
        if pitch < 6:
            continue
        size = 8 * pitch

        # возможные положения доски: видимая клетка может быть любой из восьми
        xs0 = [xs[0] - pitch / 2.0 - j * pitch for j in range(8)]
        ys0 = [ys[0] - pitch / 2.0 - j * pitch for j in range(8)] if ys else [0.0]
        xs0 = [x for x in xs0 if -pitch * 0.5 <= x and x + size <= w + pitch * 0.5]
        ys0 = [y for y in ys0 if -pitch * 0.5 <= y and y + size <= h + pitch * 0.5]
        if not xs0 or not ys0:
            continue

        def rank(vals, prof, is_x):
            scored = []
            for v in vals:
                end = v + (size if is_x else size)
                s = _edge_strength(prof, v) + _edge_strength(prof, end)
                scored.append((-s, v))
            scored.sort()
            return [v for _, v in scored[:max_per_axis]]

        for x0 in rank(xs0, col_prof, True):
            for y0 in rank(ys0, row_prof, False):
                quad = np.array([[x0, y0], [x0 + size, y0],
                                 [x0 + size, y0 + size], [x0, y0 + size]], np.float32)
                if _quad_area(quad) < 0.02 * total:
                    continue
                result.append(quad)
    return result


def refine_quad(img: np.ndarray, quad: np.ndarray, size: int = BOARD_PX,
                steps: Sequence[float] = (6.0, 3.0, 1.5),
                score_fn=None) -> Tuple[np.ndarray, float]:
    """Локально подгоняет 4 угла доски по максимуму оценки выравнивания."""
    score_fn = score_fn or alignment_score
    best = np.asarray(quad, np.float32).copy()
    best_score = score_fn(warp_board(img, best, size))
    h, w = img.shape[:2]
    for step in steps:
        improved = True
        while improved:
            improved = False
            for corner in range(4):
                for axis in range(2):
                    for sign in (-1, 1):
                        cand = best.copy()
                        cand[corner, axis] += sign * step
                        if not (0 <= cand[corner, 0] < w and 0 <= cand[corner, 1] < h):
                            continue
                        s = score_fn(warp_board(img, cand, size))
                        if s > best_score + 1e-4:
                            best, best_score = cand, s
                            improved = True
    return best, best_score


def align_on_grid(img: np.ndarray, quad: np.ndarray, score: float = 0.0,
                  fractions: Sequence[float] = (-0.5, -0.25, 0.25, 0.5)) -> Tuple[np.ndarray, float]:
    """Сдвигает четырёхугольник на доли клетки, если это улучшает оценку."""
    quad = np.asarray(quad, np.float32)
    if score <= 0.0:
        score = alignment_score(warp_board(img, quad))
    cell = float(np.linalg.norm(quad[1] - quad[0]) / 8.0)
    best_q, best_s = quad, score
    for fx in fractions:
        for fy in fractions:
            shifted = quad + np.array([[fx * cell, fy * cell]], np.float32)
            s = alignment_score(warp_board(img, shifted))
            if s > best_s + 1e-4:
                best_q, best_s = shifted, s
    return best_q, best_s


class _SmallScorer:
    """Быстрая оценка выравнивания по уменьшенному кадру (для перебора кандидатов)."""

    def __init__(self, small: np.ndarray, scale: float, size: int = BOARD_PX // 4):
        self.small = small
        self.scale = scale
        self.size = size

    def __call__(self, quad_full: np.ndarray) -> float:
        s = self.size
        q = np.asarray(quad_full, np.float32) * self.scale
        m = cv2.getPerspectiveTransform(q, np.array([[0, 0], [s - 1, 0],
                                                     [s - 1, s - 1], [0, s - 1]], np.float32))
        warped = cv2.warpPerspective(self.small, m, (s, s), flags=cv2.INTER_AREA)
        return alignment_score(cv2.resize(warped, (BOARD_PX, BOARD_PX), interpolation=cv2.INTER_AREA))


def _grid_variants(quad: np.ndarray) -> List[np.ndarray]:
    """Кандидат и его сдвиги на полклетки: контур доски иногда «садится» мимо."""
    cell = float(np.linalg.norm(quad[1] - quad[0]) / 8.0)
    out = [quad]
    for dx, dy in ((0.5, 0.0), (-0.5, 0.0), (0.0, 0.5), (0.0, -0.5)):
        out.append(quad + np.array([[dx * cell, dy * cell]], np.float32))
    return out


def border_contrast(img: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Перепад «внутри клетки → сразу за краем» для каждой из четырёх сторон.

    У настоящей доски за краем идёт фон страницы или панель, и перепад есть
    почти всегда. Если край «проходит по середине доски», по обе стороны
    будут одинаковые поля и перепад близок к нулю. Это помогает достроить
    доску, когда её низ закрыт другим окном.
    """
    q = np.asarray(quad, np.float32)
    h, w = img.shape[:2]
    center = q.mean(axis=0)
    result = np.zeros(4, np.float32)
    for i in range(4):
        a, b = q[i], q[(i + 1) % 4]
        direction = b - a
        length = float(np.linalg.norm(direction))
        if length < 4.0:
            continue
        direction = direction / length
        normal = np.array([-direction[1], direction[0]], np.float32)
        mid = (a + b) / 2.0
        if np.dot(mid + normal * 10.0 - center, normal) < 0:
            normal = -normal
        ts = np.linspace(0.15, 0.85, 24, dtype=np.float32)
        pts = a[None, :] + (b - a)[None, :] * ts[:, None]
        pa = pts - normal[None, :] * 6.0
        pb = pts + normal[None, :] * 10.0
        ok = ((pa[:, 0] >= 0) & (pa[:, 0] < w) & (pa[:, 1] >= 0) & (pa[:, 1] < h) &
              (pb[:, 0] >= 0) & (pb[:, 0] < w) & (pb[:, 1] >= 0) & (pb[:, 1] < h))
        if ok.sum() < 10:
            continue
        ia = img[pa[ok][:, 1].astype(np.int32), pa[ok][:, 0].astype(np.int32)].astype(np.float32)
        ib = img[pb[ok][:, 1].astype(np.int32), pb[ok][:, 0].astype(np.int32)].astype(np.float32)
        diff = np.linalg.norm(np.median(ia, axis=0) - np.median(ib, axis=0))
        result[i] = float(min(diff, 120.0))
    return result


def support_score(img: np.ndarray, quad: np.ndarray) -> float:
    """Сколько сторон четырёхугольника совпадают с настоящими краями доски."""
    return float(np.sum(border_contrast(img, quad) >= 60.0))


def _border_preferred(img: np.ndarray, quads, max_count: int = 6):
    """Из кандидатов выбирает те, что согласуются с краями на кадре.

    Возвращает исходный список, если ни один кандидат не похож на доску с
    видимыми краями: тогда решает обычная оценка чередования.
    """
    scored = []
    for quad in quads:
        support = support_score(img, quad)
        if support >= 2.0:
            height = float(np.linalg.norm(quad[3] - quad[0]))
            width = float(np.linalg.norm(quad[1] - quad[0]))
            square = min(height, width) / max(height, width, 1e-6)
            # настоящая доска — квадрат; вытянутый четырёхугольник отбрасываем
            if square < 0.85:
                continue
            val = support * 2.0 + 0.3 * alignment_score(warp_board(img, quad)) + square
            scored.append((val, quad))
    if not scored:
        return quads, False
    scored.sort(key=lambda t: -t[0])
    # Каждая доска в кадре даёт группу почти одинаковых кандидатов. Берём те
    # группы, где края настоящие: перекрытая доска узнаётся именно так.
    groups: List[Tuple[float, List[np.ndarray]]] = []
    for val, quad in scored:
        for gval, group in groups:
            if np.abs(quad - group[0]).max() < 8.0:
                group.append(quad)
                break
        else:
            groups.append((val, [quad]))
    groups.sort(key=lambda t: -t[0])
    out = [q for _, group in groups[:max_count] for q in group]
    return out, True


def border_contrast(img: np.ndarray, quad: np.ndarray) -> np.ndarray:
    """Перепад «внутри клетки → сразу за краем» для каждой из четырёх сторон.

    У настоящей доски за краем идёт фон страницы или панель, и перепад есть
    почти всегда. Если край «проходит по середине доски», по обе стороны
    будут одинаковые поля и перепад близок к нулю. Это помогает достроить
    доску, когда её низ закрыт другим окном.
    """
    q = np.asarray(quad, np.float32)
    h, w = img.shape[:2]
    center = q.mean(axis=0)
    result = np.zeros(4, np.float32)
    for i in range(4):
        a, b = q[i], q[(i + 1) % 4]
        direction = b - a
        length = float(np.linalg.norm(direction))
        if length < 4.0:
            continue
        direction = direction / length
        normal = np.array([-direction[1], direction[0]], np.float32)
        mid = (a + b) / 2.0
        if np.dot(mid + normal * 10.0 - center, normal) < 0:
            normal = -normal
        ts = np.linspace(0.15, 0.85, 24, dtype=np.float32)
        pts = a[None, :] + (b - a)[None, :] * ts[:, None]
        pa = pts - normal[None, :] * 6.0
        pb = pts + normal[None, :] * 10.0
        ok = ((pa[:, 0] >= 0) & (pa[:, 0] < w) & (pa[:, 1] >= 0) & (pa[:, 1] < h) &
              (pb[:, 0] >= 0) & (pb[:, 0] < w) & (pb[:, 1] >= 0) & (pb[:, 1] < h))
        if ok.sum() < 10:
            continue
        ia = img[pa[ok][:, 1].astype(np.int32), pa[ok][:, 0].astype(np.int32)].astype(np.float32)
        ib = img[pb[ok][:, 1].astype(np.int32), pb[ok][:, 0].astype(np.int32)].astype(np.float32)
        diff = np.linalg.norm(np.median(ia, axis=0) - np.median(ib, axis=0))
        result[i] = float(min(diff, 120.0))
    return result


def support_score(img: np.ndarray, quad: np.ndarray) -> float:
    """Сколько сторон четырёхугольника совпадают с настоящими краями доски."""
    return float(np.sum(border_contrast(img, quad) >= 60.0))


def find_board(img: np.ndarray, min_score: float = 0.6) -> Optional[BoardView]:
    """Ищет доску на кадре. Возвращает BoardView или None."""
    if img is None or img.size == 0:
        return None
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)

    h, w = img.shape[:2]
    scale = min(1.0, 520.0 / max(h, w))
    small = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) if scale < 1 else img
    inv = 1.0 / scale
    score_small = _SmallScorer(small, scale)

    candidates: List[Tuple[float, np.ndarray]] = []
    for quad_small in _candidate_quads(small):
        quad = quad_small * inv
        if _quad_area(quad) < 0.03 * h * w:
            continue
        candidates.append((0.0, quad))

    # дополнительно — доска как решётка отдельных клеток: так она находится,
    # даже если занимает лишь часть экрана или её низ перекрыт другим окном
    for quad in _grid_candidates(small):
        candidates.append((0.0, quad * inv))

    if not candidates:
        return None
    # если часть доски закрыта чужим окном, по клеткам не понять, какая её
    # строка видна — тогда положение уточняем по краям доски на кадре
    quads = [q for _, q in candidates]
    quads, borders_ok = _border_preferred(img, quads)
    # ранжируем по быстрой оценке, берём несколько лучших
    scored = [(score_small(q), q) for q in quads]
    scored.sort(key=lambda x: -x[0])

    best_score, best_quad = 0.0, None
    if borders_ok:
        # края доски уже задают её границы, а подгонка «по клеткам» на
        # перекрытом кадре только перекосила бы четырёхугольник. Из кандидатов
        # с настоящими краями берём тот, где лучше чередование клеток.
        best_val = -1.0
        for quad in quads:
            score = alignment_score(warp_board(img, quad))
            val = score + 0.05 * support_score(img, quad)
            if val > best_val:
                best_val, best_quad, best_score = val, quad, score
    else:
        tried = 0
        seen: List[np.ndarray] = []
        # сколько кандидатов уточнять: до 2, плюс ещё, если пока ничего не нашли
        max_tries = 2
        for base_score, quad in scored:
            if tried >= max_tries or best_score >= 0.93:
                break
            if any(np.abs(quad - q).max() < 3.0 for q in seen):
                continue
            seen.append(quad)
            tried += 1
            if tried == max_tries and best_score < min_score:
                max_tries += 2
            refined, rs = refine_quad(small, quad * scale, size=BOARD_PX // 2,
                                      score_fn=lambda b: alignment_score(
                                          cv2.resize(b, (BOARD_PX, BOARD_PX))),
                                      steps=(3.0, 1.5))
            cand = refined * inv
            final = alignment_score(warp_board(img, cand))
            if final > best_score:
                best_quad, best_score = cand, final
        if best_quad is None:
            best_quad = scored[0][1]
            best_score = alignment_score(warp_board(img, best_quad))
        best_quad, best_score = align_on_grid(img, best_quad, best_score)
        if best_score >= min_score:
            best_quad, best_score = refine_quad(img, best_quad, steps=(1.0, 0.75))

    if best_score < min_score:
        return None
    return build_view(img, best_quad, best_score)


class BoardLocator:
    """Поиск доски с кэшированием: если доска не двигалась, полный поиск не нужен."""

    def __init__(self, min_score: float = 0.6):
        self.min_score = min_score
        self.quad: Optional[np.ndarray] = None
        self._shape: Optional[Tuple[int, int]] = None
        self.last_score = 0.0

    def reset(self) -> None:
        self.quad = None
        self._shape = None

    def locate(self, img: np.ndarray) -> Optional[BoardView]:
        if self.quad is not None and self._shape == img.shape[:2]:
            score = alignment_score(warp_board(img, self.quad))
            if score >= self.min_score:
                self.last_score = score
                return build_view(img, self.quad, score)
        view = find_board(img, self.min_score)
        if view is not None:
            self.quad = view.quad
            self._shape = img.shape[:2]
            self.last_score = view.score
        else:
            self.quad = None
        return view


# --------------------------------------------------------------------------
def build_view(img: np.ndarray, quad: np.ndarray, score: float = 1.0) -> BoardView:
    """Строит BoardView по известным углам доски."""
    board = warp_board(img, quad)
    cells = [[board[r * CELL_PX:(r + 1) * CELL_PX, c * CELL_PX:(c + 1) * CELL_PX].copy()
              for c in range(8)] for r in range(8)]
    return BoardView(image=board, quad=np.asarray(quad, np.float32), cells=cells, score=score)
