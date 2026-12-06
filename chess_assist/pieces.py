"""Распознавание фигур на вырезанных клетках доски.

Идея: с клетки снимается «фон» по углам, всё, что отличается от фона, —
это фигура. Дальше по средней яркости фигурных пикселей определяется цвет
(белые/чёрные), а форма сравнивается с шаблонами из набора (template pack)
через masked template matching.

Набор шаблонов — обычные PNG-картинки клеток 64x64. По умолчанию берётся
набор, вырезанный из эталонного скриншота; но любой свой стиль фигур можно
сохранить командой `python -m chess_assist.calibrate`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from .vision import CELL_PX

PIECES = "KQRBNP"          # порядок шаблонов
DEFAULT_TEMPLATE_DIR = Path(__file__).with_name("templates") / "classic"

EMPTY_AREA_RATIO = 0.02    # меньше этой доли клетки — считаем клетку пустой


# --------------------------------------------------------------------------
# маски
# --------------------------------------------------------------------------
def background_color(cell: np.ndarray) -> np.ndarray:
    """Цвет фона клетки = самый частый цвет всей клетки.

    Фигура занимает не больше половины клетки, поэтому мода по всей клетке —
    всегда цвет поля. Это устойчивее, чем смотреть только на края: если
    нарезка чуть сдвинута, в краевую полосу попадает соседнее поле.
    """
    flat = cell.reshape(-1, 3)
    # сетка 32x32x32: мода по ней совпадает с точной, но считается одной
    # гистограммой (bincount) вместо сортировки всех 4096 пикселей
    q = (flat >> 3).astype(np.int32)
    key = (q[:, 0] << 10) | (q[:, 1] << 5) | q[:, 2]
    counts = np.bincount(key, minlength=32768)
    best = int(np.argmax(counts))
    return flat[key == best].mean(axis=0).astype(np.float32)


def piece_mask(cell: np.ndarray, threshold: float = 22.0,
               min_saturation: float = 0.0,
               bg: Optional[np.ndarray] = None) -> np.ndarray:
    """Бинарная маска фигуры для клетки 64x64.

    Фигура — это то, что отличается от цвета поля. Дополнительно отсекаем
    «цветной» мусор (например, подсветку координат или подсказки в цвет
    клетки), если задан ``min_saturation``.
    """
    if bg is None:
        bg = background_color(cell)
    dist = np.linalg.norm(cell.astype(np.float32) - bg.astype(np.float32), axis=2)
    mask = (dist > threshold).astype(np.uint8) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    # отрезаем рамку выделения хода/подсветку по краям клетки
    b = max(2, mask.shape[0] // 20)
    mask[:b, :] = 0
    mask[-b:, :] = 0
    mask[:, :b] = 0
    mask[:, -b:] = 0
    return _drop_text_specks(mask)


def _drop_text_specks(mask: np.ndarray, min_area_frac: float = 0.035,
                      corner_frac: float = 0.30) -> np.ndarray:
    """Убирает с маски мелкие «буквы» координат, которые клиенты рисуют в углу клетки.

    Буквы/цифры — это мелкие компоненты у края клетки; фигура — крупная и
    (почти всегда) в центре. Поэтому мелкие компоненты, лежащие у границы,
    просто выкидываем.
    """
    h, w = mask.shape[:2]
    n, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), 8)
    if n <= 1:
        return mask
    total = float(h * w)
    out = mask.copy()
    for i in range(1, n):
        area = float(stats[i, cv2.CC_STAT_AREA])
        x, y, ww, hh = (stats[i, cv2.CC_STAT_LEFT], stats[i, cv2.CC_STAT_TOP],
                        stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT])
        cx, cy = x + ww / 2.0, y + hh / 2.0
        near_border = (cx < corner_frac * w or cx > (1 - corner_frac) * w or
                       cy < corner_frac * h or cy > (1 - corner_frac) * h)
        if near_border and area < min_area_frac * total:
            out[labels == i] = 0
    return out


def _flatness(cell: np.ndarray, mask: np.ndarray, bg: np.ndarray) -> float:
    """Насколько пятно «плоское»: перепад внутри него к контрасту с полем.

    У настоящей фигуры всегда есть светотень и контур, поэтому внутри маски
    много мелких перепадов. У заливки подсветки и у стрелки внутри всё
    ровно — перепад остаётся только по самому краю пятна.
    """
    gray = cv2.cvtColor(cell, cv2.COLOR_BGR2GRAY).astype(np.float32)
    gx = cv2.Sobel(gray, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray, cv2.CV_32F, 0, 1, ksize=3)
    magnitude = np.hypot(gx, gy)
    inner = cv2.erode(mask, np.ones((3, 3), np.uint8)) > 0
    if np.count_nonzero(inner) < 20:
        return 1.0
    px = cell[mask > 0].astype(np.float32)
    contrast = float(np.linalg.norm(np.median(px, axis=0) - bg.astype(np.float32)))
    return float(np.mean(magnitude[inner]) / max(contrast, 1.0))


def is_highlight(cell: np.ndarray, mask: np.ndarray) -> bool:
    """Похоже ли «пятно» в клетке на подсветку хода, а не на фигуру.

    Клиенты (chess.com, lichess) показывают последний ход заливкой клетки и
    стрелкой в цвет темы. Такая заливка полупрозрачная и ровная: она
    отличается от поля по цвету, но внутри неё нет светотени, а сама она
    редко занимает больше половины клетки. У фигуры наоборот — внутри есть
    контур и тени. По этим двум признакам заливка и стрелка отличаются от
    фигуры с большим запасом.
    """
    h, w = mask.shape[:2]
    area = float(np.count_nonzero(mask)) / float(h * w)
    if area < EMPTY_AREA_RATIO or area > 0.6:
        return False
    if np.count_nonzero(mask) < 40:
        return False
    bg = background_color(cell)
    return _flatness(cell, mask, bg) < 0.33


# коэффициенты перевода BGR -> яркость (как cv2.COLOR_BGR2GRAY)
_LUMA_B, _LUMA_G, _LUMA_R = 0.114, 0.587, 0.299


def mask_luminance(cell: np.ndarray, mask: np.ndarray) -> float:
    """Средняя яркость пикселей под маской (быстро, без лишних копий)."""
    px = cell[mask > 0]
    if px.size == 0:
        return 0.0
    return float(px[:, 0].mean() * _LUMA_B + px[:, 1].mean() * _LUMA_G +
                 px[:, 2].mean() * _LUMA_R)


# --------------------------------------------------------------------------
# наборы шаблонов
# --------------------------------------------------------------------------
@dataclass
class TemplateSet:
    """Шаблоны фигур: по одному (или несколько) на каждый тип и цвет."""

    name: str
    path: Path
    # pieces[color][type] -> список (изображение 64x64, маска)
    pieces: Dict[str, Dict[str, List[Tuple[np.ndarray, np.ndarray]]]] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    def add(self, color: str, kind: str, cell: np.ndarray) -> None:
        cell = cv2.resize(cell, (CELL_PX, CELL_PX), interpolation=cv2.INTER_AREA)
        mask = piece_mask(cell)
        self.pieces.setdefault(color, {}).setdefault(kind, []).append((cell, mask))

    def save(self) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        for f in self.path.glob("*_*.png"):
            f.unlink()
        index = {"name": self.name, "types": {}}
        for color, kinds in self.pieces.items():
            for kind, variants in kinds.items():
                files = []
                for i, (img, _) in enumerate(variants):
                    fn = f"{color}_{kind}{'' if i == 0 else f'_{i}'}.png"
                    cv2.imwrite(str(self.path / fn), img)
                    files.append(fn)
                index["types"].setdefault(color, {})[kind] = files
        index["meta"] = self.meta
        (self.path / "index.json").write_text(json.dumps(index, indent=2, ensure_ascii=False), "utf-8")

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "TemplateSet":
        path = Path(path or DEFAULT_TEMPLATE_DIR)
        index_file = path / "index.json"
        ts = cls(name=path.name, path=path)
        if index_file.exists():
            index = json.loads(index_file.read_text("utf-8"))
            ts.name = index.get("name", path.name)
            ts.meta = index.get("meta", {})
            for color, kinds in index.get("types", {}).items():
                for kind, files in kinds.items():
                    for fn in files:
                        img = cv2.imread(str(path / fn))
                        if img is None:
                            continue
                        img = cv2.resize(img, (CELL_PX, CELL_PX), interpolation=cv2.INTER_AREA)
                        ts.pieces.setdefault(color, {}).setdefault(kind, []).append((img, piece_mask(img)))
            return ts
        # без индекса: читаем файлы по шаблону имени <color>_<kind>.png
        for f in sorted(path.glob("*.png")):
            stem = f.stem
            if "_" not in stem:
                continue
            color, kind = stem.split("_", 1)
            kind = kind.split("_")[0]
            img = cv2.imread(str(f))
            if img is None:
                continue
            img = cv2.resize(img, (CELL_PX, CELL_PX), interpolation=cv2.INTER_AREA)
            ts.pieces.setdefault(color, {}).setdefault(kind, []).append((img, piece_mask(img)))
        return ts

    @classmethod
    def from_standard_board(cls, board: np.ndarray, name: str = "custom",
                            path: Optional[Path] = None) -> "TemplateSet":
        """Строит набор шаблонов по картинке доски в начальной позиции (8x8 клеток)."""
        from .vision import build_view
        ts = cls(name=name, path=Path(path or (DEFAULT_TEMPLATE_DIR.parent / name)))
        view = build_view(board, np.array([[0, 0], [board.shape[1] - 1, 0],
                                           [board.shape[1] - 1, board.shape[0] - 1],
                                           [0, board.shape[0] - 1]], np.float32))
        back_rank = "rnbqkbnr"
        for col, ch in enumerate(back_rank):
            ts.add("black", ch.upper(), view.cells[0][col])
            ts.add("white", ch.upper(), view.cells[7][col])
        for col in range(8):
            ts.add("black", "P", view.cells[1][col])
            ts.add("white", "P", view.cells[6][col])
        ts.meta = {"source": "calibrated"}
        return ts

    def __bool__(self) -> bool:
        return bool(self.pieces)

    def summary(self) -> str:
        parts = []
        for color in ("white", "black"):
            kinds = self.pieces.get(color, {})
            parts.append(f"{color}: " + "".join(k for k in PIECES if k in kinds))
        return "; ".join(parts)


# --------------------------------------------------------------------------
# классификация клетки
# --------------------------------------------------------------------------
@dataclass
class CellResult:
    piece: Optional[str]         # 'P','N','B','R','Q','K' или None
    color: Optional[str]         # 'white' | 'black' | None
    score: float                 # уверенность 0..1

    @property
    def symbol(self) -> str:
        """Символ FEN: PNBRQK / pnbrqk / '.' для пустой клетки."""
        if self.piece is None:
            return "."
        return self.piece if self.color == "white" else self.piece.lower()


def _shape_descriptor(cell: np.ndarray, mask: np.ndarray, out: int = 24) -> np.ndarray:
    """Нормированное описание формы фигуры, независимое от масштаба.

    Берём bounding box фигуры, растягиваем до квадрата out x out и считаем
    расстояния до контура (distance transform). Дополнительно запоминаем
    пропорции фигуры: конь и пешка отличаются именно силуэтом.
    """
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return np.zeros((out, out, 2), np.float32)
    # оставляем самое крупное связное пятно: отсекает блики и края рамок
    n, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), 8)
    if n > 1:
        biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        keep = labels == biggest
        if keep.sum() >= 0.75 * (mask > 0).sum():
            mask = keep.astype(np.uint8) * 255
            ys, xs = np.nonzero(mask)
    y0, y1, x0, x1 = ys.min(), ys.max() + 1, xs.min(), xs.max() + 1
    crop = mask[y0:y1, x0:x1]
    h, w = crop.shape
    # заполнение: насколько силуэт «плотный» (у фигур разная доля пустот)
    crop = cv2.resize(crop, (out, out), interpolation=cv2.INTER_AREA)
    solid = (crop > 110).astype(np.uint8) * 255
    dist = cv2.distanceTransform(solid, cv2.DIST_L2, 3)
    dist = dist / max(float(dist.max()), 1.0)
    aspect = np.full((out, out), np.clip(h / max(w, 1) - 1.0, -1, 1), np.float32)
    return np.dstack([dist, aspect]).astype(np.float32)


def _normalized_mask(mask: np.ndarray, out: int = 32) -> np.ndarray:
    """Маска фигуры, растянутая по bounding box до out x out (инвариант к размеру)."""
    ys, xs = np.nonzero(mask)
    if len(ys) == 0:
        return np.zeros((out, out), np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats((mask > 0).astype(np.uint8), 8)
    if n > 1:
        biggest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        keep = labels == biggest
        if keep.sum() >= 0.75 * (mask > 0).sum():
            mask = keep.astype(np.uint8) * 255
            ys, xs = np.nonzero(mask)
    crop = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    crop = cv2.resize(crop, (out, out), interpolation=cv2.INTER_AREA)
    return (crop > 110).astype(np.uint8) * 255


def _template_shape(tpl_mask: np.ndarray) -> tuple:
    """Готовит шаблон к сравнению один раз (маска + карта расстояний)."""
    mask = _normalized_mask(tpl_mask)
    if not mask.any():
        return mask, np.zeros_like(mask, np.float32), 0.0
    dist = cv2.distanceTransform(mask, cv2.DIST_L2, 3)
    top = max(float(dist.max()), 1.0)
    dist = dist / top
    flat = dist.ravel()
    flat = flat - flat.mean()
    return mask, flat, float(np.linalg.norm(flat))


def _match_score(cell: np.ndarray, cell_mask: np.ndarray,
                 tpl: np.ndarray, tpl_mask: np.ndarray,
                 prepared: Optional[tuple] = None) -> float:
    """Похожесть формы клетки на шаблон (0..1).

    Сравниваются маски, растянутые по своим bounding box: так результат не
    зависит от того, нарисована фигура крупнее или мельче шаблона.
    """
    a_mask = _normalized_mask(cell_mask)
    if a_mask.sum() == 0:
        return 0.0
    if prepared is None:
        b_mask, vb, b_norm = _template_shape(tpl_mask)
    else:
        b_mask, vb, b_norm = prepared
    if not b_mask.any():
        return 0.0
    inter = np.count_nonzero((a_mask > 0) & (b_mask > 0))
    union = np.count_nonzero((a_mask > 0) | (b_mask > 0))
    iou = inter / union if union else 0.0
    # корреляция distance-transform карт — чувствительна к «толщине» силуэта
    da = cv2.distanceTransform(a_mask, cv2.DIST_L2, 3)
    da = da / max(float(da.max()), 1.0)
    va = da.ravel()
    va = va - va.mean()
    a_norm = float(np.linalg.norm(va))
    corr = float(np.sum(va * vb) / (a_norm * b_norm)) if a_norm > 0 and b_norm > 0 else 0.0
    return float(max(0.0, 0.6 * iou + 0.4 * corr))


def contour_edges_score(x: float) -> float:
    return x


class PieceClassifier:
    def __init__(self, templates: TemplateSet, min_score: float = 0.45):
        self.templates = templates
        self.min_score = min_score
        self._luma_cache: Dict[Tuple[str, str], float] = {}
        self._hist_cache: Dict[int, np.ndarray] = {}
        self._shape_cache: Dict[int, tuple] = {}

    # --- цвет ---------------------------------------------------------
    def _color_threshold(self) -> Optional[float]:
        """Порог яркости между белыми и чёрными фигурами данного набора."""
        if "color_threshold" in self.templates.meta:
            return float(self.templates.meta["color_threshold"])
        lumas = {}
        for color in ("white", "black"):
            vals = []
            for _, variants in self.templates.pieces.get(color, {}).items():
                for img, mask in variants:
                    vals.append(mask_luminance(img, mask))
            if vals:
                lumas[color] = float(np.mean(vals))
        if len(lumas) == 2:
            return 0.5 * (lumas["white"] + lumas["black"])
        return None

    def classify(self, cell: np.ndarray) -> CellResult:
        """Распознаёт клетку; если похоже на подсветку — считает её пустой."""
        res = self._classify(cell)
        if res.piece is None or res.score < 0.7:
            return res
        if cell.shape[0] != CELL_PX:
            cell = cv2.resize(cell, (CELL_PX, CELL_PX), interpolation=cv2.INTER_AREA)
        m = max(1, CELL_PX // 32)
        cell = cv2.resize(cell[m:CELL_PX - m, m:CELL_PX - m], (CELL_PX, CELL_PX),
                          interpolation=cv2.INTER_AREA)
        mask = piece_mask(cell)
        if is_highlight(cell, mask):
            # заливка последнего хода или стрелка в цвет темы — не фигура
            return CellResult(None, None, 0.55)
        return res

    def _classify(self, cell: np.ndarray) -> CellResult:
        if cell.shape[0] != CELL_PX:
            cell = cv2.resize(cell, (CELL_PX, CELL_PX), interpolation=cv2.INTER_AREA)
        # небольшой отступ: чужая клетка по краю не должна попасть в маску
        m = max(1, CELL_PX // 32)
        cell = cell[m:CELL_PX - m, m:CELL_PX - m]
        cell = cv2.resize(cell, (CELL_PX, CELL_PX), interpolation=cv2.INTER_AREA)
        mask = piece_mask(cell)
        area = np.count_nonzero(mask) / float(CELL_PX * CELL_PX)
        if area < EMPTY_AREA_RATIO:
            return CellResult(None, None, 1.0 if area < EMPTY_AREA_RATIO / 2 else 0.7)
        if is_highlight(cell, mask):
            # подсветка хода или стрелка в цвет темы — клетка на самом деле пуста
            return CellResult(None, None, 0.9)

        luma = mask_luminance(cell, mask)
        thr = self._color_threshold()
        if thr is None:
            color = "white" if luma > 128 else "black"
        else:
            color = "white" if luma >= thr else "black"

        best_kind, best_score = None, 0.0
        for kind, variants in self.templates.pieces.get(color, {}).items():
            for tpl, tpl_mask in variants:
                key = id(tpl_mask)
                prepared = self._shape_cache.get(key)
                if prepared is None:
                    prepared = self._shape_cache[key] = _template_shape(tpl_mask)
                s = _match_score(cell, mask, tpl, tpl_mask, prepared)
                if s > best_score:
                    best_kind, best_score = kind, s
        if best_kind is None:
            return CellResult(None, None, 0.0)
        if best_score < self.min_score:
            return CellResult(None, None, best_score)
        return CellResult(best_kind, color, best_score)


# --------------------------------------------------------------------------
# доска -> FEN
# --------------------------------------------------------------------------
@dataclass
class BoardReading:
    fen: str
    grid: List[List[CellResult]]
    side_to_move: str = "white"
    confidence: float = 0.0

    def __str__(self) -> str:  # компактная ASCII-схема
        rows = []
        for i, row in enumerate(self.grid):
            rank = 8 - i
            rows.append(f"{rank} " + " ".join(r.symbol for r in row))
        rows.append("  a b c d e f g h")
        return "\n".join(rows)


def _tint_shift(view, row: int, col: int, bgs) -> np.ndarray:
    """Насколько цвет поля в клетке уехал из-за подсветки хода."""
    neighbours = [bgs[r][c] for r, c in
                  ((row - 1, col - 1), (row - 1, col + 1),
                   (row + 1, col - 1), (row + 1, col + 1))
                  if 0 <= r < 8 and 0 <= c < 8]
    if not neighbours:
        return np.zeros(3, np.float32)
    same = np.median(np.array(neighbours, np.float32), axis=0)
    return same - bgs[row][col]


def _fix_tinted(grid: List[List[CellResult]], view, classifier) -> None:
    """Перекрашивает фигуры, стоящие на подсвеченных клетках.

    Клиенты подсвечивают последний ход полупрозрачной заливкой: цвет поля
    в такой клетке уезжает, и вместе с ним «уезжает» цвет фигуры на ней —
    чёрный конь читается как белый. Заливка лежит только на своей клетке,
    поэтому по соседям по диагонали (они всегда другого цвета поля) видно,
    насколько клетка смещена по цвету, и это смещение можно отыграть.
    """
    from .vision import BoardView

    assert isinstance(view, BoardView)
    bgs = [[background_color(view.cells[r][c]) for c in range(8)] for r in range(8)]
    for r in range(8):
        for c in range(8):
            cell_res = grid[r][c]
            if cell_res.piece is None:
                continue
            shift = _tint_shift(view, r, c, bgs)
            if float(np.linalg.norm(shift)) < 25.0:
                continue
            neutral = np.clip(view.cells[r][c].astype(np.float32) + shift, 0, 255)
            fixed = classifier.classify(neutral.astype(np.uint8))
            if fixed.piece == cell_res.piece and fixed.color != cell_res.color \
                    and fixed.score >= 0.8:
                grid[r][c] = fixed


def read_board(view, classifier: PieceClassifier,
               orientation: str = "white") -> BoardReading:
    """Распознаёт все 64 клетки и собирает FEN.

    orientation='white' — белые внизу (обычный вид доски),
    orientation='black' — доска перевёрнута: белые сверху, файлы идут h..a.
    """
    from .vision import BoardView

    assert isinstance(view, BoardView)
    grid: List[List[CellResult]] = []
    for row in range(8):
        line = []
        for col in range(8):
            line.append(classifier.classify(view.cells[row][col]))
        grid.append(line)
    _fix_tinted(grid, view, classifier)
    if orientation == "black":
        # кадр «за чёрных»: старшая горизонталь сверху, файлы h..a слева направо
        grid = [list(row) for row in reversed(grid)]

    fen_rows = []
    scores = []
    for row in grid:
        empty, out = 0, ""
        for cell in row:
            scores.append(cell.score)
            if cell.piece is None:
                empty += 1
            else:
                if empty:
                    out += str(empty)
                    empty = 0
                out += cell.symbol
        if empty:
            out += str(empty)
        fen_rows.append(out)
    placement = "/".join(fen_rows)
    return BoardReading(fen=f"{placement} w - - 0 1", grid=grid,
                        confidence=float(np.mean(scores)) if scores else 0.0)


def confidence_of(reading: BoardReading) -> float:
    return reading.confidence


def reading_from_grid(grid, confidence: float = 0.0) -> BoardReading:
    """Собирает BoardReading из готовой сетки клеток (для правки распознавания)."""
    fen_rows = []
    for row in grid:
        empty, out = 0, ""
        for cell in row:
            if cell.piece is None:
                empty += 1
            else:
                if empty:
                    out += str(empty)
                    empty = 0
                out += cell.symbol
        if empty:
            out += str(empty)
        fen_rows.append(out)
    placement = "/".join(fen_rows)
    return BoardReading(fen=f"{placement} w - - 0 1", grid=grid,
                        confidence=confidence)


def validate_position(reading: BoardReading) -> List[str]:
    """Простые проверки «похоже ли на правду» — ловят ошибки распознавания."""
    import chess

    problems: List[str] = []
    board = chess.Board(reading.fen)
    counts = {c: 0 for c in (chess.KING, chess.QUEEN, chess.ROOK, chess.BISHOP, chess.KNIGHT, chess.PAWN)}
    for sq in chess.SQUARES:
        p = board.piece_at(sq)
        if p:
            counts[p.piece_type] += 1
    if counts[chess.KING] != 2:
        problems.append(f"королей на доске: {counts[chess.KING]} (должно быть 2)")
    if counts[chess.PAWN] > 16:
        problems.append(f"пешек: {counts[chess.PAWN]}")
    if counts[chess.QUEEN] > 2:
        problems.append(f"ферзей: {counts[chess.QUEEN]}")
    if not board.is_valid():
        st = board.status()
        problems.append(f"позиция невалидна по правилам: {st}")
    return problems
