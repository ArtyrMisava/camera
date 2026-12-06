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
from .pieces import (BoardReading, PieceClassifier, TemplateSet, read_board,
                     validate_position)
from .positions import Snapshot, TurnTracker
from .vision import (BoardLocator, BoardView, build_view, find_board,
                     quad_from_box)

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
class ChessAssistant:
    def __init__(self, templates: Path = DEFAULT_TEMPLATES, engine: str = "auto",
                 depth: Optional[int] = None, movetime: float = 1.0,
                 player: str = "white", flip: bool = False):
        self.templates = TemplateSet.load(templates)
        if not self.templates:
            raise SystemExit(f"Шаблоны фигур не найдены в {templates}")
        self.classifier = PieceClassifier(self.templates)
        self.engine = make_engine(engine, depth=depth)
        self.movetime = movetime
        self.player = player
        self.flip = flip
        start_turn = player == "white"
        self.tracker = TurnTracker(default_turn=start_turn)
        self.locator = BoardLocator()
        self._analysis: Optional[Analysis] = None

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
        key = (fen, self.movetime, self.engine.__class__.__name__)
        if self._analysis is not None and getattr(self, "_key", None) == key:
            return self._analysis
        self._analysis = self.engine.analyse(fen, movetime=self.movetime)
        self._key = key
        return self._analysis

    def hint_for(self, snap: Snapshot) -> Analysis:
        """Анализ позиции с точки зрения игрока (если его ход) или поиск ответа."""
        return self.analyse(snap.fen())

    # -- один шаг ----------------------------------------------------
    def step(self, frame: np.ndarray, quad: Optional[np.ndarray] = None,
             arrow: bool = True) -> Optional[dict]:
        view, reading = self.read(frame, quad)
        if view is None or reading is None:
            return None
        snap = self.tracker.update(reading.fen.split()[0], reading.confidence)
        analysis = self.hint_for(snap)

        my_turn = (snap.turn == (self.player == "white"))
        side_ru = "Белые" if snap.turn else "Чёрные"
        label = f"{side_ru}: {analysis.best_san}  [{analysis.score_text}]"
        if not my_turn:
            label = f"Ответ соперника (не ваш ход): {analysis.best_san}"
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
                               movetime=args.movetime, player=args.player, flip=args.flip)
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

    eng = make_engine(args.engine, depth=args.depth)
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


def cmd_watch(args) -> int:
    region = parse_region(args.region)
    templates = Path(args.templates) if args.templates else DEFAULT_TEMPLATES

    if args.source == "screen":
        src: Source = ScreenSource(region, args.monitor)
    else:
        src = FileSource(args.image or "")

    assistant = ChessAssistant(templates=templates, engine=args.engine, depth=args.depth,
                               movetime=args.movetime, player=args.player, flip=args.flip)
    print("q/Esc — выход, f — заморозить, s — сохранить, r — сброс, [ ] — очередь хода")
    last_print = 0.0
    frozen: Optional[np.ndarray] = None
    res = None
    try:
        while True:
            frame = frozen if frozen is not None else src.grab()
            if frame is None:
                break
            res = assistant.step(frame, arrow=not args.no_arrows)
            disp = res["annotated"] if res else frame.copy()
            if res is None:
                cv2.putText(disp, "Board not found", (12, 32), cv2.FONT_HERSHEY_SIMPLEX,
                            0.9, (0, 0, 255), 2)
            else:
                now = time.time()
                if now - last_print > 1.0:
                    print(f"{res['fen']}  ->  {res['analysis'].best_san} "
                          f"[{res['analysis'].score_text}]  "
                          f"({'white' if res['snapshot'].turn else 'black'})")
                    last_print = now

            if args.no_window:
                time.sleep(max(0.0, args.interval))
                if args.once:
                    break
                continue

            cv2.imshow("chess-assist", disp)
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                break
            if key == ord("f") and res is not None:
                frozen = res["annotated"].copy()
            if key == ord("u"):
                frozen = None
            if key == ord("s") and res is not None:
                fn = f"hint_{time.strftime('%H%M%S')}.png"
                cv2.imwrite(fn, disp)
                print("Сохранено:", fn)
            if key == ord("r"):
                assistant.tracker.reset()
            if key in (ord("]"), ord("[")):
                assistant.tracker.default_turn = not assistant.tracker.default_turn
                if assistant.tracker.last:
                    assistant.tracker.last.turn = assistant.tracker.default_turn
            if frozen is None:
                time.sleep(max(0.0, args.interval))
            if args.once and frozen is None:
                break
    except KeyboardInterrupt:
        pass
    finally:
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

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--templates", help="папка с шаблонами фигур")
        sp.add_argument("--engine", default="auto", choices=["auto", "stockfish", "builtin"])
        sp.add_argument("--depth", type=int, default=None, help="глубина поиска (builtin)")
        sp.add_argument("--movetime", type=float, default=1.0, help="секунд на анализ")
        sp.add_argument("--player", default="white", choices=["white", "black"],
                        help="какой стороной играем")
        sp.add_argument("--flip", action="store_true", help="доска перевёрнута (играем чёрными)")
        sp.add_argument("--no-arrows", action="store_true", help="без стрелки, только подсветка")

    a = sub.add_parser("analyze", help="разобрать картинку/скриншот")
    a.add_argument("image", nargs="?", help="файл со скриншотом")
    a.add_argument("--source", default="file", choices=["file", "clipboard", "screen"])
    a.add_argument("--region", help="X,Y,ШИРИНА,ВЫСОТА — область доски")
    a.add_argument("--monitor", type=int, default=1)
    a.add_argument("--out", "-o", help="куда сохранить картинку с подсказкой")
    a.add_argument("--json", help="сохранить результат в JSON")
    common(a)
    a.set_defaults(func=cmd_analyze)

    w = sub.add_parser("watch", help="следить за экраном и подсказывать в реальном времени")
    w.add_argument("image", nargs="?", help="файл (если --source file)")
    w.add_argument("--source", default="screen", choices=["screen", "file"])
    w.add_argument("--region", help="X,Y,ШИРИНА,ВЫСОТА — область доски")
    w.add_argument("--monitor", type=int, default=1)
    w.add_argument("--interval", type=float, default=0.3, help="пауза между кадрами, c")
    w.add_argument("--once", action="store_true", help="обработать один кадр")
    w.add_argument("--no-window", action="store_true", help="без окна (только консоль)")
    common(w)
    w.set_defaults(func=cmd_watch)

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
