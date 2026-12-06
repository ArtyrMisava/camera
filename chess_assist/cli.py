"""CLI шахматного ассистента: читает доску с экрана/картинки и подсказывает ход.

Примеры:

    # один скриншот-файл
    python -m chess_assist analyze shot.png --out hint.png

    # скриншот из буфера обмена (xclip / wl-paste / PowerShell)
    python -m chess_assist analyze --source clipboard

    # следить за областью экрана в реальном времени
    python -m chess_assist watch --region 100,80,820,820 --player white

    # подсказать ход по FEN
    python -m chess_assist fen "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5N2/PPPP1PPP/RNBQK2R"

    # сделать шаблоны фигур из скриншота своего стиля
    python -m chess_assist calibrate my_style.png --name my_style

Клавиши в окне watch: q/Esc — выход, f — заморозить, s — сохранить кадр,
r — сбросить историю, ] / [ — переключить очередь хода вручную.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import List, Optional, Tuple

import chess
import cv2
import numpy as np

from .engine import Analysis, make_engine
from .overlay import overlay_moves
from .panel import ControlPanel, mouse_to_canvas as panel_mouse_to_canvas
from .pieces import (BoardReading, CellResult, PieceClassifier, TemplateSet, read_board,
                     reading_from_grid,
                     validate_position)
from .positions import Snapshot, TurnTracker, move_leading_to
from .vision import (BoardLocator, BoardView, build_view, find_board,
                     quad_from_box, warp_board)
from .window import (IS_WINDOWS, WindowInfo, WindowSource, find_window,
                     fit_preview, list_windows, pick_window, place_beside)

DEFAULT_TEMPLATES = Path(__file__).with_name("templates") / "classic"


# --------------------------------------------------------------------------
# источники кадров
# --------------------------------------------------------------------------
class Source:
    def grab(self) -> Optional[np.ndarray]:
        raise NotImplementedError

    def close(self) -> None:
        pass


class FileSource(Source):
    def __init__(self, path: str):
        self.frame = cv2.imread(path, cv2.IMREAD_COLOR)
        if self.frame is None:
            raise SystemExit(f"Не удалось открыть файл: {path}")

    def grab(self):
        return self.frame


class ScreenSource(Source):
    """Захват области экрана через mss."""

    def __init__(self, region: Optional[Tuple[int, int, int, int]] = None, monitor: int = 1):
        try:
            import mss
        except ImportError as e:  # pragma: no cover
            raise SystemExit("Нужен пакет mss: pip install mss") from e
        self._mss = mss.mss()
        if region:
            x, y, w, h = region
            self.monitor = {"left": x, "top": y, "width": w, "height": h}
        else:
            self.monitor = self._mss.monitors[monitor]

    def grab(self):
        shot = self._mss.grab(self.monitor)
        img = np.asarray(shot, dtype=np.uint8)[:, :, :3]      # BGRA -> BGR
        return np.ascontiguousarray(img)

    def close(self):
        try:
            self._mss.close()
        except Exception:
            pass


class ClipboardSource(Source):
    """Один кадр из буфера обмена."""

    def __init__(self):
        self.frame = self._read_clipboard()
        if self.frame is None:
            raise SystemExit(
                "Не удалось прочитать картинку из буфера обмена. "
                "Linux: установите xclip или wl-clipboard; Windows PowerShell — работает из коробки."
            )

    @staticmethod
    def _read_clipboard() -> Optional[np.ndarray]:
        import shutil
        import subprocess
        import tempfile

        tmp = Path(tempfile.gettempdir()) / "chess_assist_clip.png"
        tmp.unlink(missing_ok=True)

        if shutil.which("wl-paste"):
            try:
                subprocess.run(["wl-paste", "--type", "image/png", "-o", str(tmp)],
                               check=True, capture_output=True, timeout=10)
            except Exception:
                pass
        if not tmp.exists() and shutil.which("xclip"):
            try:
                data = subprocess.run(["xclip", "-selection", "clipboard", "-t", "image/png", "-o"],
                                      check=True, capture_output=True, timeout=10).stdout
                if data:
                    tmp.write_bytes(data)
            except Exception:
                pass
        if not tmp.exists() and shutil.which("powershell"):
            try:
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command",
                     "Add-Type -AssemblyName System.Windows.Forms;"
                     "$img=[System.Windows.Forms.Clipboard]::GetImage();"
                     f"if ($img) {{ $img.Save('{tmp}') }}"],
                    check=True, capture_output=True, timeout=15)
            except Exception:
                pass
        if tmp.exists():
            img = cv2.imread(str(tmp), cv2.IMREAD_COLOR)
            tmp.unlink(missing_ok=True)
            return img
        return None

    def grab(self):
        return self.frame


# --------------------------------------------------------------------------
# конвейер
# --------------------------------------------------------------------------
class AnalysisWorker:
    """Считает подсказку в фоне, чтобы окно не замирало.

    Раньше распознавание доски, чтение клеток и поиск движка шли в том же
    потоке, что и показ кадра: на каждом ходе картинка «застывала» на 1-3
    секунды. Теперь главный поток только снимает кадр и рисует, а расчёт
    идёт здесь.

    На вход — кадр, на выходе — результат ``ChessAssistant.step``. Быстрые
    кадры не копятся: пока считается текущий, новые кадры заменяют друг
    друга, и в работу идёт самый свежий.
    """

    def __init__(self, assistant: "ChessAssistant", arrow: bool = True):
        import queue
        import threading

        self.assistant = assistant
        self.arrow = arrow
        self._queue = queue.Queue(maxsize=1)
        self._thread = threading.Thread(target=self._run, name="chess-assist-worker",
                                        daemon=True)
        self._result = None
        self._error: Optional[BaseException] = None
        self._busy = True
        self._stop = False
        self._lock = threading.Lock()
        self._thread.start()

    # -- из главного потока ------------------------------------------
    def submit(self, frame: np.ndarray) -> None:
        """Отдать свежий кадр; если рабочий ещё занят — заменить кадр в очереди."""
        if self._stop:
            return
        try:
            self._queue.get_nowait()        # старый кадр уже неактуален
        except Exception:
            pass
        try:
            self._queue.put_nowait(frame)
        except Exception:
            pass

    @property
    def busy(self) -> bool:
        return self._busy

    def poll(self):
        """Забрать готовый результат (или None). Ошибку расчёта возвращает наружу."""
        with self._lock:
            result, error = self._result, self._error
            self._result = self._error = None
        if error is not None:
            raise error
        return result

    def stop(self) -> None:
        self._stop = True
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass
        self._thread.join(timeout=2.0)

    # -- в фоне ------------------------------------------------------
    def _run(self) -> None:
        while not self._stop:
            try:
                frame = self._queue.get(timeout=0.2)
            except Exception:
                self._busy = False
                continue
            if frame is None or self._stop:
                break
            self._busy = True
            try:
                result = self.assistant.step(frame, arrow=self.arrow)
                error = None
            except BaseException as e:      # расчёт упал — сообщим главному потоку
                result, error = None, e
            with self._lock:
                self._result, self._error = result, error
            self._busy = False


class ChessAssistant:
    def __init__(self, templates: Path = DEFAULT_TEMPLATES, engine: str = "auto",
                 depth: Optional[int] = None, movetime: float = 1.0,
                 player: str = "white", flip: bool = False, fast_mate: bool = False):
        self.templates = TemplateSet.load(templates)
        if not self.templates:
            raise SystemExit(f"Шаблоны фигур не найдены в {templates}")
        self.classifier = PieceClassifier(self.templates)
        self.fast_mate = fast_mate
        self.engine = make_engine(engine, depth=depth, fast_mate=fast_mate)
        self.engine_error = ""
        self.movetime = movetime
        self.player = player
        self.flip = flip
        start_turn = player == "white"
        self.tracker = TurnTracker(default_turn=start_turn)
        self.locator = BoardLocator()
        self._analysis: Optional[Analysis] = None
        self._thumb_cache: Optional[np.ndarray] = None

    # -- чтение доски ------------------------------------------------
    def read(self, frame: np.ndarray, quad: Optional[np.ndarray] = None):
        view: Optional[BoardView] = build_view(frame, quad) if quad is not None else self.locator.locate(frame)
        if view is None:
            return None, None
        reading = read_board(view, self.classifier,
                             orientation="black" if (self.flip or self.player == "black") else "white")
        return view, reading

    # -- анализ ------------------------------------------------------
    def analyse(self, fen: str) -> Analysis:
        key = (fen, self.movetime, self.engine.name)
        if self._analysis is not None and getattr(self, "_key", None) == key:
            return self._analysis
        try:
            self._analysis = self.engine.analyse(fen, movetime=self.movetime)
            self.engine_error = ""          # движок ожил (например, перезапустился)
        except Exception as e:
            # движок умер насовсем (не помог ни перезапуск, ни запасной) —
            # не роняем партию, а показываем это в подсказке
            self.engine_error = f"{type(e).__name__}: {e}"
            self._analysis = Analysis(fen=fen, best_move=None,
                                      engine=self.engine.name)
        self._key = key if not self.engine_error else None
        return self._analysis

    def hint_for(self, snap: Snapshot) -> Analysis:
        """Анализ позиции с точки зрения игрока (если его ход) или поиск ответа."""
        return self.analyse(snap.fen())

    # -- быстрая проверка «доска та же» ------------------------------
    def same_as_last(self, frame: np.ndarray) -> bool:
        """Не изменилась ли доска с прошлого кадра (дёшево, без распознавания).

        Фигуры ходят редко — большую часть времени на экране одно и то же.
        Сравниваем маленький эскиз области доски: если он не изменился,
        распознавать и считать заново нечего. Но одно и то же сравнение на
        настоящем экране даёт мелкий «дрожащий» шум отрисовки, поэтому
        смотрим на долю заметно изменившихся пикселей, а не на среднюю
        разницу: одиночный ход двигает всего пару клеток.
        """
        quad = getattr(self.locator, "quad", None)
        if quad is None:
            return False
        thumb = self._thumb(frame, quad)
        if thumb is None:
            return False
        prev = self._thumb_cache
        self._thumb_cache = thumb
        if prev is None or prev.shape != thumb.shape:
            return False
        changed = float(np.mean(np.abs(thumb.astype(np.int16) -
                                       prev.astype(np.int16)) > 12))
        return changed < 0.02

    @staticmethod
    def _thumb(frame: np.ndarray, quad: np.ndarray) -> Optional[np.ndarray]:
        try:
            warped = warp_board(frame, quad)
        except Exception:
            return None
        small = cv2.resize(warped, (32, 32), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)

    # -- один шаг ----------------------------------------------------
    def step(self, frame: np.ndarray, quad: Optional[np.ndarray] = None,
             arrow: bool = True) -> Optional[dict]:
        view, reading = self.read(frame, quad)
        if view is None or reading is None:
            return None
        placement = reading.fen.split()[0]
        # снимок с ошибкой распознавания не должен ломать очередь хода:
        # сперва чиним заведомо невозможные позиции, а если изменение позиции
        # не объясняется ходом — пробуем убрать одну сомнительную фигуру
        if not self._plausible(placement):
            reading = self._repair(placement, reading)
            placement = reading.fen.split()[0]
        snap = self.tracker.update(placement, reading.confidence)
        if snap.uncertain_turn:
            prev = self.tracker.history[-2] if len(self.tracker.history) > 1 else None
            if prev is not None:
                fixed = self._explain(prev.placement, reading)
                if fixed is not None and fixed.fen.split()[0] != placement:
                    reading = fixed
                    snap = self.tracker.update(reading.fen.split()[0], reading.confidence)
        analysis = self.hint_for(snap)

        my_turn = (snap.turn == (self.player == "white"))
        side_ru = "Белые" if snap.turn else "Чёрные"
        label = f"{side_ru}: {analysis.best_san}  [{analysis.score_text}]"
        if not my_turn:
            label = f"Ответ соперника (не ваш ход): {analysis.best_san}"
        if analysis.mate_in is not None and analysis.mate_in > 0:
            label = f"Мат в {analysis.mate_in}: {analysis.best_san}"
        if analysis.best_move is None:
            label = "Движок недоступен — перезапустите программу"
        annotated = overlay_moves(frame, view.quad,
                                  analysis.best_move.uci() if analysis.best_move else None,
                                  arrow=arrow, label=label,
                                  highlight=[snap.last_move.uci()[2:4]] if snap.last_move else None)
        return {
            "view": view,
            "reading": reading,
            "snapshot": snap,
            "analysis": analysis,
            "fen": snap.fen(),
            "my_turn": my_turn,
            "flipped": self.flip or self.player == "black",
            "label": label,
            "annotated": annotated,
        }

    # -- защита от ошибок распознавания ------------------------------
    def _plausible(self, placement: str) -> bool:
        """Похожа ли позиция с картинки на настоящую доску.

        Подсветка, стрелки и смазанные фигуры иногда дают «лишнюю» фигуру.
        Тогда очередь хода определить нельзя, и лучше поправить одну-две
        клетки, чем перевернуть ход и подсказать за соперника.
        """
        try:
            board = chess.Board(f"{placement} w - - 0 1")
        except ValueError:
            return False
        if not board.is_valid():
            return False
        if len(board.pieces(chess.PAWN, chess.WHITE)) > 8 or \
                len(board.pieces(chess.PAWN, chess.BLACK)) > 8:
            return False
        return True

    def _variants(self, reading, limit: int = 6):
        """Снимки с одной выброшенной фигурой — от самой сомнительной."""
        cells = [cell for row in reading.grid for cell in row]
        order = [i for i in sorted(range(64), key=lambda i: cells[i].score)
                 if cells[i].piece is not None][:limit]
        for idx in order:
            # idx — номер клетки 0..63 в порядке строк сверху вниз
            grid = [[CellResult(None, None, 1.0)
                     if (r * 8 + c) == idx else cell
                     for c, cell in enumerate(row)]
                    for r, row in enumerate(reading.grid)]
            yield idx, reading_from_grid(grid, reading.confidence)

    def _repair(self, placement: str, reading) -> "BoardReading":
        """Чинит заведомо невозможную позицию (9 пешек, два короля и т. п.)."""
        if self._plausible(placement):
            return reading
        for _idx, fixed in self._variants(reading, limit=4):
            if self._plausible(fixed.fen.split()[0]):
                return fixed
        return reading

    def _explain(self, prev_placement: str, reading) -> Optional["BoardReading"]:
        """Ищет снимок, изменение которого объясняется ходом с прошлого кадра.

        Если на клетку легла стрелка-подсказка, подсветка или блик, программа
        видит «лишнюю» фигуру: позиция меняется так, как не может. Тогда
        выбрасываем самую сомнительную фигуру и смотрим, объясняется ли
        изменение обычным ходом.
        """
        for _idx, fixed in self._variants(reading):
            cand = fixed.fen.split()[0]
            if cand == prev_placement:
                continue
            if move_leading_to(prev_placement, cand, chess.WHITE) is not None or \
                    move_leading_to(prev_placement, cand, chess.BLACK) is not None:
                return fixed
        return None

    def close(self):
        if hasattr(self.engine, "close"):
            self.engine.close()


# --------------------------------------------------------------------------
# вспомогательные функции
# --------------------------------------------------------------------------
def parse_region(s: Optional[str]) -> Optional[Tuple[int, int, int, int]]:
    if not s:
        return None
    try:
        parts = tuple(int(float(p)) for p in s.replace(" ", "").split(","))
    except ValueError:
        raise SystemExit("Регион задаётся как X,Y,ШИРИНА,ВЫСОТА")
    if len(parts) != 4:
        raise SystemExit("Регион задаётся как X,Y,ШИРИНА,ВЫСОТА")
    return parts  # type: ignore[return-value]


def pv_line_san(fen: str, moves: List) -> List[str]:
    board = chess.Board(fen)
    out = []
    for m in moves:
        try:
            out.append(board.san(m))
        except Exception:
            break
        board.push(m)
    return out


def print_report(res: dict, problems: List[str], elapsed: float) -> None:
    snap: Snapshot = res["snapshot"]
    a: Analysis = res["analysis"]
    print(f"FEN         : {res['fen']}")
    print(f"Ход         : {'белые' if snap.turn else 'чёрные'}")
    if snap.last_move:
        print(f"Последний   : {snap.last_move.uci()}")
    print(f"Доска       : уверенность {res['view'].score:.2f}, клетки {res['reading'].confidence:.2f}")
    print(f"Подсказка   : {a.best_san}   оценка {a.score_text}   глубина {a.depth}   {a.engine}")
    pv = pv_line_san(res["fen"], a.pv)
    if pv:
        print("Вариант     : " + " ".join(pv))
    if res.get("my_turn") is False:
        print("Примечание  : сейчас не ваш ход — показан ожидаемый ход за соперника")
    if problems:
        print("ВНИМАНИЕ    : " + "; ".join(problems))
    print(f"Время       : {elapsed:.2f} c")
    print()
    print(chess_board_text(res["fen"], flipped=res.get("flipped", False)))


def chess_board_text(fen: str, flipped: bool = False) -> str:
    """ASCII-схема позиции; при игре чёрными переворачивается, как на экране."""
    board = chess.Board(fen)
    return str(board) if not flipped else str(board.transform(chess.flip_vertical))


# --------------------------------------------------------------------------
# команды
# --------------------------------------------------------------------------
def cmd_analyze(args) -> int:
    templates = Path(args.templates) if args.templates else DEFAULT_TEMPLATES
    region = parse_region(args.region)

    if args.source == "clipboard":
        src: Source = ClipboardSource()
    elif args.source == "screen":
        src = ScreenSource(region, args.monitor)
    else:
        if not args.image:
            raise SystemExit("Укажите файл со скриншотом или --source clipboard")
        src = FileSource(args.image)

    try:
        frame = src.grab()
    finally:
        src.close()
    if frame is None:
        raise SystemExit("Не удалось получить кадр")

    quad = None
    if region and args.source == "file":
        x, y, w, h = region
        frame = frame[y:y + h, x:x + w]

    assistant = ChessAssistant(templates=templates, engine=args.engine, depth=args.depth,
                               movetime=args.movetime, player=args.player, flip=args.flip,
                               fast_mate=getattr(args, "win_fast", False))
    t0 = time.time()
    try:
        res = assistant.step(frame, quad=quad, arrow=not args.no_arrows)
    finally:
        assistant.close()
    elapsed = time.time() - t0

    if res is None:
        print("Доска не найдена. Попробуйте --region X,Y,W,H, где доска занимает "
              "ровно эту область.", file=sys.stderr)
        return 2

    problems = validate_position(BoardReading(fen=res["fen"], grid=res["reading"].grid))
    print_report(res, problems, elapsed)

    out_path = args.out or "hint.png"
    cv2.imwrite(out_path, res["annotated"])
    print(f"\nКартинка с подсказкой: {out_path}")

    if args.json:
        payload = {
            "fen": res["fen"],
            "best_move": res["analysis"].best_move.uci() if res["analysis"].best_move else None,
            "best_san": res["analysis"].best_san,
            "score": res["analysis"].score_text,
            "turn": "white" if res["snapshot"].turn else "black",
            "problems": problems,
        }
        Path(args.json).write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
    return 0


def cmd_fen(args) -> int:
    board = chess.Board(args.fen)
    tpl = Path(args.templates) if args.templates else DEFAULT_TEMPLATES
    templates = TemplateSet.load(tpl)
    classifier = PieceClassifier(templates) if templates else None

    eng = make_engine(args.engine, depth=args.depth,
                      fast_mate=getattr(args, "win_fast", False))
    t0 = time.time()
    try:
        a = eng.analyse(args.fen, movetime=args.movetime)
    finally:
        if hasattr(eng, "close"):
            eng.close()

    print(board)
    print(f"\nХод      : {'белые' if board.turn else 'чёрные'}")
    print(f"Подсказка: {a.best_san}   оценка {a.score_text}   глубина {a.depth}   "
          f"{a.engine}   ({time.time() - t0:.2f} c)")
    if a.best_move:
        print(f"UCI      : {a.best_move.uci()}")
        print("Вариант  : " + " ".join(pv_line_san(args.fen, a.pv)))
        if a.is_winning():
            print("Это выигрывающее продолжение.")
    if classifier is None:
        print("\n(шаблоны фигур не найдены, но для анализа по FEN они не нужны)")
    return 0


# --------------------------------------------------------------------------
# выбор окна игры (Windows)
# --------------------------------------------------------------------------
CONFIG_DIR = Path.home() / ".chess-assist"


def config_path() -> Path:
    return CONFIG_DIR / "config.json"


def load_config() -> dict:
    try:
        return json.loads(config_path().read_text("utf-8"))
    except Exception:
        return {}


def save_config(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    config_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")


def open_window_source(title: Optional[str], interactive: bool = True,
                       saved: Optional[dict] = None,
                       capture_mode: str = "auto") -> Tuple[Optional[Source], Optional[WindowInfo]]:
    """Подбирает окно с игрой: по сохранённому выбору, по заголовку или спрашивает."""
    if not IS_WINDOWS:
        print("Выбор окна доступен только на Windows. "
              "На других ОС используйте --region X,Y,W,H.", file=sys.stderr)
        return None, None

    windows = list_windows()
    if not windows:
        print("Не вижу ни одного окна. Откройте игру и запустите снова.", file=sys.stderr)
        return None, None

    chosen: Optional[WindowInfo] = None
    if title:
        chosen = find_window(title, windows)
        if chosen is None:
            print(f"Окно с заголовком «{title}» не найдено — выберите вручную.")
    if chosen is None and saved and saved.get("title"):
        chosen = find_window(saved["title"], windows)
        if chosen is not None:
            print(f"Окно из прошлого запуска найдено: {chosen}")
    if chosen is None and interactive:
        chosen = pick_window(windows)
    if chosen is None:
        return None, None

    print(f"Следим за окном: {chosen}")
    return WindowSource(chosen, capture_mode=capture_mode), chosen


def check_frame(src: "WindowSource") -> None:
    """Проверяет, что в окне видна доска, и печатает понятную подсказку."""
    frame = src.grab()
    if frame is None:
        print("Окно свёрнуто — разверните его на время игры.")
        return
    templates = TemplateSet.load()
    if not templates:
        return
    view = find_board(frame)
    if view is None:
        print("В окне пока не видно доски целиком. Разверните игру так, "
              "чтобы доска была видна полностью, или выберите другое окно (пункт 3).")
        return
    reading = read_board(view, PieceClassifier(templates))
    problems = validate_position(reading)
    print(f"Доска найдена (уверенность {view.score:.2f}). "
          f"Клетки прочитаны на {reading.confidence:.2f}.")
    if problems:
        print("Проверьте позицию: " + "; ".join(problems))


def cmd_attach(args) -> int:
    """Запомнить окно игры, чтобы следующие запуски стартовали сразу."""
    saved = load_config()
    src, window = open_window_source(args.title, interactive=True, saved=saved)
    if window is None:
        return 2
    src.close()

    config = load_config()
    config["window_title"] = window.title
    if args.player:
        config["player"] = args.player
    save_config(config)

    frame = None
    try:
        src2 = WindowSource(window)
        frame = src2.grab()
        src2.close()
    except Exception:
        pass
    if frame is not None:
        view = find_board(frame)
        if view is None:
            print("Окно запомнено, но доска в нём сейчас не находится: "
                  "разверните игру на весь экран на время игры.")
        else:
            reading = read_board(view, PieceClassifier(TemplateSet.load()))
            print(f"Доска найдена, уверенность {view.score:.2f}. "
                  f"Клетки распознаны с уверенностью {reading.confidence:.2f}.")
            print(reading)
    print(f"\nГотово. Настройки сохранены в {config_path()}")
    print("Теперь просто запускайте start.bat — окно подхватится автоматически.")
    return 0


def _fit_copy(frame: np.ndarray, max_side: int) -> np.ndarray:
    """Уменьшенная копия кадра для компактного окна превью."""
    h, w = frame.shape[:2]
    scale = max_side / max(h, w)
    if scale >= 1.0:
        return frame
    return cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)


WINDOW_NAME = "chess-assist"
MISS_TEXT = "Доска не найдена"


class WatchActions:
    """Действия окна подсказок — общие для кнопок панели и клавиш.

    Кнопки и горячие клавиши делают одно и то же: держать логику в одном
    месте проще, чем повторять её для мыши и клавиатуры.
    """

    def __init__(self, assistant: "ChessAssistant"):
        self.assistant = assistant
        self.frozen: Optional[np.ndarray] = None
        self.quit = False
        self.saved_note = ""

    def do(self, action: str, res: Optional[dict], disp: np.ndarray) -> None:
        a = self.assistant
        if action == "quit":
            self.quit = True
        elif action == "freeze" and res is not None:
            self.frozen = res["annotated"].copy()
            self.saved_note = "frame frozen"
        elif action == "unfreeze":
            self.frozen = None
            self.saved_note = ""
        elif action == "flip_turn":
            a.tracker.default_turn = not a.tracker.default_turn
            if a.tracker.last:
                a.tracker.last.turn = a.tracker.default_turn
            self.saved_note = "turn: " + ("white" if a.tracker.default_turn else "black")
        elif action == "reset":
            a.tracker.reset()
            a.locator.reset()
            self.saved_note = "history reset"
        elif action == "save" and res is not None:
            fn = f"hint_{time.strftime('%H%M%S')}.png"
            cv2.imwrite(fn, disp)
            self.saved_note = f"saved: {fn}"
            print("Сохранено:", fn)

    def active(self) -> dict:
        return {"freeze": self.frozen is not None}


def _show(frame: np.ndarray, args, preview_pos: Optional[Tuple[int, int]],
          panel: Optional[ControlPanel] = None,
          active: Optional[dict] = None, note: str = "") -> None:
    """Показ кадра в окне превью (с уменьшением, если включено).

    Если передана панель, под кадром появляется полоса с кнопками.
    """
    if args.no_window:
        return
    disp = _fit_copy(frame, 520) if not args.full_preview else frame
    if panel is not None:
        panel.view_height = disp.shape[0]
        disp = panel.stack(disp, active, note)
    cv2.imshow(WINDOW_NAME, disp)
    if preview_pos is not None:
        cv2.moveWindow(WINDOW_NAME, preview_pos[0], preview_pos[1])


def _keyboard_hint(frame: np.ndarray, text: str = "Board not found") -> np.ndarray:
    out = frame.copy()
    cv2.putText(out, text, (12, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2)
    return out


#: что делают клавиши в окне подсказок (то же, что и кнопки панели)
KEY_TO_ACTION = {
    ord("f"): "freeze",
    ord("u"): "unfreeze",
    ord("s"): "save",
    ord("r"): "reset",
    ord("]"): "flip_turn",
    ord("["): "flip_turn",
    ord("q"): "quit",
}

_panel_action: Optional[str] = None


def _panel_callback(event, x, y, flags, panel: ControlPanel) -> None:
    """Клик мышью в окне подсказок: кнопка или пустое место."""
    global _panel_action
    if panel is None:
        return
    # клик ниже кадра — это клик по панели; выше кадра не интересует
    in_panel, px, py = panel_mouse_to_canvas(event, x, y, panel.view_height)
    if not in_panel and event != cv2.EVENT_MOUSEMOVE:
        return
    hit = panel.on_mouse(event, px, py if in_panel else -1)
    if hit is not None:
        _panel_action = hit


def _take_panel_action(panel: Optional[ControlPanel]) -> Optional[str]:
    global _panel_action
    if _panel_action is None:
        return None
    action, _panel_action = _panel_action, None
    return action


def gui_available() -> bool:
    """Умеет ли этот OpenCV открывать окна (не headless-сборка)."""
    try:
        info = cv2.getBuildInformation()
    except Exception:
        return True
    for line in info.splitlines():
        if "GUI:" in line:
            return not line.split("GUI:", 1)[1].strip().lower().startswith("none")
    return True


def cmd_watch(args) -> int:
    if not args.no_window and not gui_available():
        print("[!] Этот OpenCV собран без окон (opencv-python-headless):\n"
              "    окно подсказок и кнопки показать нельзя.\n"
              "    Поставьте обычный пакет:  pip install opencv-python\n"
              "    Пока работаю без окна — подсказки идут в консоль.\n",
              file=sys.stderr)
        args.no_window = True
    region = parse_region(args.region)
    templates = Path(args.templates) if args.templates else DEFAULT_TEMPLATES
    config = load_config()
    # сторона по умолчанию берётся из настроек (её задаёт attach / меню запуска)
    if args.player is None:
        args.player = config.get("player", "white")
    if args.player not in ("white", "black"):
        args.player = "white"

    window: Optional[WindowInfo] = None
    src: Optional[Source] = None

    if args.source == "window":
        if args.title:
            win = find_window(args.title)
        else:
            win = find_window(config["window_title"]) if config.get("window_title") else None
        if win is not None:
            window, src = win, WindowSource(win, capture_mode=args.capture)
            print(f"Окно: {window}")
        else:
            if args.title and not args.interactive:
                print(f"Окно «{args.title}» не найдено.", file=sys.stderr)
                return 2
            src, window = open_window_source(args.title, interactive=args.interactive,
                                             saved=config, capture_mode=args.capture)
            if src is None:
                print("Окно не выбрано — выход.", file=sys.stderr)
                return 2
            config["window_title"] = window.title
            save_config(config)
            try:
                check_frame(src)      # type: ignore[arg-type]
            except Exception:
                pass
    elif args.source == "file":
        src = FileSource(args.image or "")
    else:
        src = ScreenSource(region, args.monitor)

    assistant = ChessAssistant(templates=templates, engine=args.engine, depth=args.depth,
                               movetime=args.movetime, player=args.player, flip=args.flip,
                               fast_mate=getattr(args, "win_fast", False))

    # превью ставим рядом с окном игры
    preview_pos: Optional[Tuple[int, int]] = None
    if window is not None and hasattr(src, "screen_rect") and src.screen_rect:
        rect = src.screen_rect
        preview_pos = place_beside(rect, (560, 560))

    print("\nКнопки под кадром: Turn / Freeze / Resume / Reset / Save / Quit.")
    print("Клавиши: q/Esc — выход, f — заморозить, s — сохранить кадр, r — сброс.")
    print(f"Играем за {'белых' if args.player == 'white' else 'чёрных'}. "
          f"Движок: {assistant.engine.name}.")
    method_reported = False
    last_print = 0.0
    last_attempt = 0.0
    last_miss_print = 0.0
    res = None
    misses = 0
    last_disp: Optional[np.ndarray] = None
    worker = AnalysisWorker(assistant, arrow=not args.no_arrows)
    # панель кнопок под кадром: те же действия, что и по клавишам
    panel = None if (args.no_window or args.no_panel) else ControlPanel()
    actions = WatchActions(assistant)
    if panel is not None:
        cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_AUTOSIZE)
        cv2.setMouseCallback(WINDOW_NAME, _panel_callback, panel)
    frozen = actions.frozen
    try:
        while True:
            try:
                frame = frozen if frozen is not None else src.grab()
            except Exception as e:          # окно закрыли/перетащили во время снимка
                if args.once:
                    print(f"Не удалось снять кадр: {e}", file=sys.stderr)
                    break
                print(f"Кадр не получен ({type(e).__name__}) — пробую снова...", end="\r")
                time.sleep(0.5)
                continue
            if not method_reported:
                method_reported = True
                method = getattr(src, "last_method", "")
                if method == "window":
                    print("Кадры берутся из содержимого окна — наши окна "
                          "могут висеть поверх игры.")
                elif method == "screen":
                    print("Кадры берутся с области экрана: не перекрывайте "
                          "окно игры другими окнами.")
            if frame is None:
                if frozen is not None:
                    break
                if args.once:
                    print("Кадр не получен: окно свёрнуто или закрыто.")
                    break
                if hasattr(src, "alive") and not src.alive:
                    print("\nОкно игры закрыто — выхожу.")
                    break
                print("Окно свёрнуто или недоступно — жду...", end="\r")
                time.sleep(0.5)
                continue

            # 1) клики по кнопкам панели (картинка для «сохранить» — прошлый кадр)
            action = _take_panel_action(panel)
            if action is not None:
                actions.do(action, res, last_disp)
                frozen = actions.frozen

            # 2) забираем готовый результат фонового расчёта
            try:
                fresh = worker.poll()
            except Exception as e:
                # один плохой кадр не должен закрывать программу посреди партии
                print(f"\nСбой обработки кадра: {type(e).__name__}: {e}", file=sys.stderr)
                fresh = None
                res = None
                misses += 1
            if fresh is not None:
                res = fresh
                misses = 0

            # 3) решаем, нужно ли вообще считать этот кадр
            now = time.time()
            if frozen is None and not worker.busy and now - last_attempt >= args.interval:
                if res is not None and assistant.same_as_last(frame):
                    pass            # доска та же — распознавать и думать не нужно
                else:
                    last_attempt = now
                    worker.submit(frame.copy())

            if res is None:
                disp = _keyboard_hint(frame, MISS_TEXT)
                if not worker.busy and now - last_miss_print > 8.0:
                    print("Доска не найдена. Проверьте: окно игры не перекрыто, "
                          "доска видна хотя бы наполовину. Пункт 5 меню — выбрать окно.",
                          file=sys.stderr)
                    last_miss_print = now
            else:
                disp = res["annotated"]
                now = time.time()
                if getattr(assistant.engine, "fell_back", False) and \
                        not getattr(assistant, "_fallback_reported", False):
                    assistant._fallback_reported = True
                    print(f"\n[!] Stockfish упал ({assistant.engine.last_error}). "
                          "Считаю встроенным движком — подсказки слабее, "
                          "но программа работает.\n", file=sys.stderr)
                if now - last_print > 1.0:
                    side = "белые" if res["snapshot"].turn else "чёрные"
                    print(f"{res['fen']}  ->  {res['analysis'].best_san} "
                          f"[{res['analysis'].score_text}]  ход: {side}          ")
                    last_print = now

            if args.no_window:
                # без окна нечего рисовать, но опрос всё равно редкий:
                # работа идёт в фоне и главный поток не должен крутиться вхолостую
                time.sleep(0.02)
                if args.once and res is not None:
                    break
                continue

            last_disp = disp
            _show(disp, args, preview_pos, panel=panel,
                  active=actions.active(), note=actions.saved_note)
            preview_pos = None
            key = cv2.waitKey(1) & 0xFF
            hotkey_actions = KEY_TO_ACTION.get(key)
            if hotkey_actions is not None:
                actions.do(hotkey_actions, res, disp)
                frozen = actions.frozen
                if panel is not None:
                    panel.highlight(hotkey_actions, 0.25)
            if key in (ord("q"), 27) or actions.quit:
                break
            if args.once and res is not None and frozen is None:
                break
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop()
        src.close()
        assistant.close()
        if not args.no_window:
            cv2.destroyAllWindows()
    return 0


def cmd_calibrate(args) -> int:
    path = Path(args.image)
    img = cv2.imread(str(path))
    if img is None:
        raise SystemExit(f"Не удалось открыть {path}")
    region = parse_region(args.board_region)
    view = None
    if region:
        x, y, w, h = region
        img = img[y:y + h, x:x + w]
        view = build_view(img, quad_from_box(0, 0, w, h))
    else:
        view = find_board(img)
    if view is None:
        raise SystemExit("Доска не найдена. Укажите её границы: --board-region X,Y,W,H")

    name = args.name or "custom"
    out_dir = Path(args.out) if args.out else DEFAULT_TEMPLATES.parent / name
    ts = TemplateSet.from_standard_board(view.image, name=name, path=out_dir)
    ts.save()
    print(f"Шаблоны сохранены: {out_dir}")
    print("Состав:", ts.summary())
    print(f"Использовать: --templates {out_dir}")

    cls = PieceClassifier(ts)
    r = read_board(build_view(view.image, quad_from_box(0, 0, 511, 511)), cls)
    print("\nСамопроверка на исходной картинке:")
    print(r)
    return 0


# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="chess-assist",
        description="Шахматный ассистент: читает доску с экрана и подсказывает ход.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    def common(sp: argparse.ArgumentParser, default_player: Optional[str] = "white") -> None:
        sp.add_argument("--templates", help="папка с шаблонами фигур")
        sp.add_argument("--engine", default="auto", choices=["auto", "stockfish", "builtin"])
        sp.add_argument("--depth", type=int, default=None, help="глубина поиска (builtin)")
        sp.add_argument("--movetime", type=float, default=1.0, help="секунд на анализ")
        sp.add_argument("--player", default=default_player, choices=["white", "black"],
                        help="какой стороной играем (по умолчанию — из настроек)")
        sp.add_argument("--flip", action="store_true", help="доска перевёрнута (играем чёрными)")
        sp.add_argument("--no-arrows", action="store_true", help="без стрелки, только подсветка")
        sp.add_argument("--win-fast", action="store_true",
                        help="играть на мат как можно быстрее: при равной оценке "
                             "выбирает самый быстрый мат и шахи")

    a = sub.add_parser("analyze", help="разобрать картинку/скриншот")
    a.add_argument("image", nargs="?", help="файл со скриншотом")
    a.add_argument("--source", default="file", choices=["file", "clipboard", "screen"])
    a.add_argument("--region", help="X,Y,ШИРИНА,ВЫСОТА — область доски")
    a.add_argument("--monitor", type=int, default=1)
    a.add_argument("--out", "-o", help="куда сохранить картинку с подсказкой")
    a.add_argument("--json", help="сохранить результат в JSON")
    common(a)
    a.set_defaults(func=cmd_analyze)

    w = sub.add_parser("watch", help="следить за окном игры и подсказывать в реальном времени")
    w.add_argument("image", nargs="?", help="файл (если --source file)")
    w.add_argument("--source", default="window", choices=["window", "screen", "file"],
                   help="window — выбранное окно игры (Windows), screen — область экрана")
    w.add_argument("--title", help="часть заголовка окна игры")
    w.add_argument("--no-interactive", dest="interactive", action="store_false",
                   help="не спрашивать окно, если оно не найдено")
    w.add_argument("--region", help="X,Y,ШИРИНА,ВЫСОТА — область доски (для --source screen)")
    w.add_argument("--monitor", type=int, default=1)
    w.add_argument("--interval", type=float, default=0.3, help="пауза между кадрами, c")
    w.add_argument("--once", action="store_true", help="обработать один кадр")
    w.add_argument("--no-window", action="store_true", help="без окна превью (только консоль)")
    w.add_argument("--no-panel", action="store_true",
                   help="без панели кнопок под кадром (управление только клавишами)")
    w.add_argument("--capture", default="auto", choices=["auto", "window", "screen"],
                   help="auto — снимать содержимое окна, если ОС отдаёт его; "
                        "screen — копия области экрана")
    w.add_argument("--full-preview", action="store_true",
                   help="показывать превью в полный размер окна игры")
    common(w, default_player=None)
    w.set_defaults(func=cmd_watch)

    at = sub.add_parser("attach", help="выбрать и запомнить окно игры (Windows)")
    at.add_argument("--title", help="часть заголовка окна игры")
    at.add_argument("--player", default=None, choices=["white", "black"],
                    help="какой стороной играем")
    at.set_defaults(func=cmd_attach)

    f = sub.add_parser("fen", help="подсказать ход для позиции по FEN")
    f.add_argument("fen")
    common(f)
    f.set_defaults(func=cmd_fen)

    c = sub.add_parser("calibrate", help="сделать шаблоны из скриншота начальной позиции")
    c.add_argument("image")
    c.add_argument("--name", help="имя набора шаблонов")
    c.add_argument("--out", help="папка для сохранения")
    c.add_argument("--board-region", help="X,Y,ШИРИНА,ВЫСОТА")
    c.add_argument("--engine", default="builtin", choices=["auto", "stockfish", "builtin"])
    c.add_argument("--depth", type=int, default=None)
    c.add_argument("--movetime", type=float, default=1.0)
    c.add_argument("--templates", default=None)
    c.add_argument("--player", default="white", choices=["white", "black"])
    c.set_defaults(func=cmd_calibrate)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
