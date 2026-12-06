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


def grid_consistency(board: np.ndarray) -> float:
    """Проверка, что границы клеток лежат на границах полей.

    На настоящих границах полей перепад яркости есть почти всегда, а если
    нарезка сдвинута на полклетки, «граница» проходит по середине поля.
    """
    n = board.shape[0]
    gray = cv2.cvtColor(board, cv2.COLOR_BGR2GRAY).astype(np.float32)
    step = max(2, n // 64)
    col_e = np.abs(np.diff(gray, axis=1))[n // 8: -n // 8].mean(axis=0)
    row_e = np.abs(np.diff(gray, axis=0))[:, n // 8: -n // 8].mean(axis=1)
    lines = [int(round((i + 1) * n / 8)) for i in range(7)]
    off = int(round(n / 16))

    def at(arr, pos):
        pos = min(max(pos, 0), len(arr) - 1)
        lo, hi = max(pos - step, 0), min(pos + step + 1, len(arr))
        return float(arr[lo:hi].max())

    base = float(np.mean(col_e) + np.mean(row_e)) + 1e-6
    on = max(min(at(col_e, p) for p in lines), min(at(row_e, p) for p in lines))
    inside = max(at(col_e, p + off) for p in lines[:-1])
    return float(np.clip(0.55 + 0.45 * (on - inside) / (base * 0.5), 0.0, 1.0))


def checkerboard_score(board: np.ndarray) -> float:
    """Оценивает, правда ли на картинке ШАХМАТНАЯ доска 8x8, верно нарезанная.

    Доска узнаётся с точностью до клетки: нижняя левая клетка кадра всегда
    тёмная (a1, если белые внизу; h8, если доска перевёрнута — цвет тот же),
    поэтому сдвиг на полклетки даёт заметно худшую оценку. Без этой привязки
    фигуры читались бы со сдвигом.
    """
    corners = _cell_corner_colors(board)
    means = corners.reshape(-1, 4, 3).mean(axis=1)
    if means.std() < 2.0:
        return 0.0

    dev = np.median(np.linalg.norm(corners.reshape(-1, 4, 3) - means[:, None, :], axis=2), axis=1)
    if np.median(dev) > 14:
        return 0.0
    weights = np.clip(1.0 - dev / 45.0, 0.0, 1.0) ** 2
    consistency = float(np.sum(weights) / len(weights))

    data = np.float32(means)
    crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.2)
    _, labels, centers = cv2.kmeans(data, 2, None, crit, 4, cv2.KMEANS_PP_CENTERS)
    labels = labels.ravel()
    if min(np.bincount(labels, minlength=2)) < 20:
        return 0.0
    sep = float(np.linalg.norm(centers[0] - centers[1]))
    if sep < 10:
        return 0.0
    spread = float(np.mean(np.min(
        [np.linalg.norm(data - centers[0], axis=1),
         np.linalg.norm(data - centers[1], axis=1)], axis=0)))
    purity = float(np.clip(1.0 - spread / (sep * 0.45), 0.0, 1.0))

    dark_label = int(np.argmin(centers.mean(axis=1)))
    is_dark = labels == dark_label
    expected_dark = np.array([(r + c) % 2 == 1 for r in range(8) for c in range(8)])
    agree = float(np.mean(is_dark == expected_dark))
    return float(agree * (0.55 * consistency + 0.45 * purity) * grid_consistency(board))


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

    def __init__(self, small: np.ndarray, scale: float, size: int = BOARD_PX // 2):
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


def find_board(img: np.ndarray, min_score: float = 0.5) -> Optional[BoardView]:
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

    if not candidates:
        return None
    # ранжируем по быстрой оценке, берём несколько лучших
    scored = [(score_small(q), q) for _, q in candidates]
    scored.sort(key=lambda x: -x[0])

    best_score, best_quad = 0.0, None
    tried = 0
    seen: List[np.ndarray] = []
    # сколько кандидатов уточнять: до 3 штук, плюс ещё, если пока ничего не нашли
    max_tries = 3
    for base_score, quad in scored:
        if tried >= max_tries or best_score >= 0.93:
            break
        if any(np.abs(quad - q).max() < 3.0 for q in seen):
            continue
        seen.append(quad)
        tried += 1
        if tried == max_tries and best_score < min_score:
            max_tries += 2
        for variant in _grid_variants(quad):
            refined, rs = refine_quad(small, variant * scale, size=BOARD_PX // 2,
                                      score_fn=lambda b: alignment_score(
                                          cv2.resize(b, (BOARD_PX, BOARD_PX))),
                                      steps=(4.0, 2.0, 1.0))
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

    def __init__(self, min_score: float = 0.5):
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
