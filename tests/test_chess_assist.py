"""Тесты распознавания доски, фигур, определения очереди хода и движка."""

from __future__ import annotations

import random
import unittest
from pathlib import Path

import chess
import cv2
import numpy as np

from chess_assist.engine import (Analysis, BuiltinEngine, find_stockfish,
                                 make_engine)
from chess_assist.pieces import (PieceClassifier, TemplateSet, read_board,
                                 validate_position, BoardReading)
from chess_assist.positions import TurnTracker, move_leading_to
from chess_assist.synth import put_on_desktop, render_position
from chess_assist.vision import (BoardLocator, alignment_score, build_view,
                                 checkerboard_score, find_board, warp_board)

TEMPLATES = TemplateSet.load()


def board_image(board: chess.Board, theme: int = 1, frame: bool = False,
                perspective: bool = False, seed: int = 0) -> np.ndarray:
    img = render_position(TEMPLATES, board, theme=theme,
                          last_move=board.peek() if board.move_stack else None)
    if not frame:
        return img
    return put_on_desktop(img, seed=seed, perspective=perspective)


class TestBoardDetection(unittest.TestCase):
    def test_checkerboard_score_rewards_correct_crop(self):
        img = board_image(chess.Board())
        size = img.shape[0]
        quad = np.array([[0, 0], [size - 1, 0], [size - 1, size - 1], [0, size - 1]], np.float32)
        good = checkerboard_score(warp_board(img, quad))
        cell = size / 8.0
        shifted = checkerboard_score(warp_board(img, quad + np.array([[cell / 2, 0]], np.float32)))
        self.assertGreater(good, 0.8)
        self.assertLess(shifted, 0.2, "сдвиг на полклетки не должен считаться верной доской")

    def test_find_board_on_desktop(self):
        board = chess.Board()
        for san in ("e4", "c5", "Nf3", "d6"):
            board.push_san(san)
        frame = board_image(board, theme=2, frame=True)
        view = find_board(frame)
        self.assertIsNotNone(view)
        self.assertGreater(view.score, 0.7)

    def test_find_board_perspective(self):
        board = chess.Board()
        for san in ("e4", "e5", "Nf3", "Nc6", "Bb5"):
            board.push_san(san)
        frame = board_image(board, theme=1, frame=True, perspective=True)
        view = find_board(frame)
        self.assertIsNotNone(view)
        reading = read_board(view, PieceClassifier(TEMPLATES))
        self.assertEqual(reading.fen.split()[0], board.board_fen())

    def test_locator_caches_quad(self):
        frame = board_image(chess.Board(), frame=True)
        loc = BoardLocator()
        first = loc.locate(frame)
        second = loc.locate(frame)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        np.testing.assert_allclose(first.quad, second.quad, atol=1e-3)

    def test_board_occupies_part_of_the_screen(self):
        """Доска — лишь часть окна браузера (не на весь экран)."""
        board = chess.Board()
        for san in ("e4", "c5", "Nf3", "d6"):
            board.push_san(san)
        small = cv2.resize(render_position(TEMPLATES, board, theme=1), (522, 522))
        page = np.full((1030, 1624, 3), 245, np.uint8)
        # панель браузера и заголовок, как у настоящего окна
        page[:70] = (40, 44, 48)
        page[70:100] = (232, 232, 232)
        x, y = 340, 330
        page[y:y + 522, x:x + 522] = small

        view = find_board(page)
        self.assertIsNotNone(view)
        found = view.quad.astype(int)
        self.assertLess(abs(found[:, 0].min() - x), 20)
        self.assertLess(abs(found[:, 1].min() - y), 20)
        self.assertLess(abs(found[:, 0].max() - (x + 522)), 20)
        self.assertLess(abs(found[:, 1].max() - (y + 522)), 20)
        reading = read_board(view, PieceClassifier(TEMPLATES))
        self.assertEqual(reading.fen.split()[0], board.board_fen())

    def test_board_partly_covered_by_our_console(self):
        """Низ доски закрыт консолью — доска всё равно находится."""
        board = chess.Board()
        for san in ("e4", "c5", "Nf3", "d6"):
            board.push_san(san)
        small = cv2.resize(render_position(TEMPLATES, board, theme=1), (522, 522))
        page = np.full((1030, 1624, 3), 245, np.uint8)
        x, y = 340, 330
        page[y:y + 522, x:x + 522] = small
        # тёмное окно консоли поверх нижней трети доски
        page[y + 350:, 200:1500] = (32, 32, 32)

        view = find_board(page)
        self.assertIsNotNone(view, "доска видна наполовину — её надо найти")
        found = view.quad.astype(int)
        self.assertLess(abs(found[:, 0].min() - x), 24)
        self.assertLess(abs(found[:, 1].min() - y), 24)
        self.assertLess(abs(found[:, 0].max() - (x + 522)), 24)
        self.assertLess(abs(found[:, 1].max() - (y + 522)), 24)

    def test_move_arrow_does_not_create_piece(self):
        """Стрелка-подсказка на пустой клетке не должна читаться как фигура."""
        from chess_assist.overlay import overlay_moves
        from chess_assist.pieces import PieceClassifier, TemplateSet, read_board
        board = chess.Board()
        for san in ("e4", "c5"):
            board.push_san(san)
        img = render_position(TEMPLATES, board, theme=1, cell=88, last_move=board.peek())
        # стрелка последнего хода, как у chess.com: из c7 в c5
        img = overlay_moves(img, None, "c7c5", arrow=True, label="")
        view = find_board(img)
        self.assertIsNotNone(view)
        reading = read_board(view, PieceClassifier(TEMPLATES))
        self.assertEqual(reading.fen.split()[0], board.board_fen())

    def test_soft_highlight_is_not_a_piece(self):
        """Полупрозрачная заливка/луч в цвет поля не превращается в фигуру."""
        from chess_assist.pieces import PieceClassifier, TemplateSet
        board = chess.Board()
        img = render_position(TEMPLATES, board, theme=1, cell=88)
        # клетка e4 пустая: заливаем её «своим» оттенком поля, как подсветку
        x0 = 4 * 88 + 6
        y0 = 4 * 88 + 6
        patch = img[y0:y0 + 76, x0:x0 + 76].astype(np.int16)
        tint = np.array([130, 190, 120], np.int16)
        img[y0:y0 + 76, x0:x0 + 76] = np.clip(patch * 0.6 + tint * 0.4, 0, 255).astype(np.uint8)
        # и диагональный «луч» через соседнюю пустую клетку d4
        cv2.line(img, (3 * 88 + 10, 5 * 88 + 70), (4 * 88 + 70, 3 * 88 + 10),
                 (120, 200, 100), 9, cv2.LINE_AA)
        view = find_board(img)
        self.assertIsNotNone(view)
        reading = read_board(view, PieceClassifier(TEMPLATES))
        self.assertEqual(reading.fen.split()[0], board.board_fen())

    def test_tinted_square_keeps_piece_colour(self):
        """Заливка последнего хода не перекрашивает фигуру на клетке."""
        from chess_assist.pieces import PieceClassifier, TemplateSet
        board = chess.Board()
        for san in ("e4", "c5", "Nf3"):
            board.push_san(san)
        img = render_position(TEMPLATES, board, theme=1, cell=88)
        # chess.com красит клетку «откуда» жёлтым — вместе с конём на b8
        x0, y0, size = 88 + 6, 6, 76
        patch = img[y0:y0 + size, x0:x0 + size].astype(np.int16)
        tint = np.array([70, 200, 190], np.int16)
        img[y0:y0 + size, x0:x0 + size] = np.clip(
            patch * 0.6 + tint * 0.4, 0, 255).astype(np.uint8)
        view = find_board(put_on_desktop(img, seed=0))
        self.assertIsNotNone(view)
        reading = read_board(view, PieceClassifier(TEMPLATES))
        self.assertEqual(reading.fen.split()[0], board.board_fen())

    def test_no_board_on_plain_image(self):
        img = np.full((300, 300, 3), 128, np.uint8)
        self.assertIsNone(find_board(img))


class TestPieceRecognition(unittest.TestCase):
    def setUp(self):
        self.classifier = PieceClassifier(TEMPLATES)

    def _check(self, board: chess.Board, theme: int = 1, frame: bool = False):
        img = board_image(board, theme=theme, frame=frame)
        view = find_board(img) if frame else build_view(
            img, np.array([[0, 0], [img.shape[1] - 1, 0],
                           [img.shape[1] - 1, img.shape[0] - 1], [0, img.shape[0] - 1]], np.float32))
        self.assertIsNotNone(view)
        return read_board(view, self.classifier)

    def test_start_position(self):
        reading = self._check(chess.Board())
        self.assertEqual(reading.fen.split()[0], chess.STARTING_BOARD_FEN)

    def test_middlegame_positions(self):
        rng = random.Random(11)
        boards = []
        while len(boards) < 3:
            b = chess.Board()
            for _ in range(rng.randint(10, 40)):
                moves = list(b.legal_moves)
                if not moves or b.is_game_over(claim_draw=False):
                    break
                b.push(rng.choice(moves))
            if not b.is_game_over(claim_draw=False):
                boards.append(b.copy())
        for i, board in enumerate(boards):
            reading = self._check(board, theme=i)
            self.assertEqual(reading.fen.split()[0], board.board_fen())
            self.assertLess(len(validate_position(reading)), 3)

    def test_flipped_orientation(self):
        """Доска «за чёрных»: та же позиция, но перевёрнутая по вертикали."""
        board = chess.Board()
        for san in ("e4", "e5", "Qh5", "Nc6", "Bc4", "Nf6"):
            board.push_san(san)
        # так клиент рисует доску, когда играешь чёрными
        flipped = board.transform(chess.flip_vertical)
        img = board_image(flipped)
        view = build_view(img, np.array([[0, 0], [img.shape[1] - 1, 0],
                                        [img.shape[1] - 1, img.shape[0] - 1],
                                        [0, img.shape[0] - 1]], np.float32))
        reading = read_board(view, self.classifier)                      # белые внизу кадра
        self.assertEqual(reading.fen.split()[0], flipped.board_fen())
        # orientation="black" возвращает позицию в обычной ориентации (белые снизу)
        black_view = read_board(view, self.classifier, orientation="black")
        self.assertEqual(black_view.fen.split()[0], board.board_fen())


class TestTurnTracking(unittest.TestCase):
    def test_turn_inferred_from_moves(self):
        tracker = TurnTracker()
        board = chess.Board()
        tracker.update(board.board_fen())
        for san in ("e4", "e5", "Nf3", "Nc6"):
            board.push_san(san)
            snap = tracker.update(board.board_fen())
            self.assertEqual(snap.turn, board.turn, f"после {san}")
            self.assertIsNotNone(snap.last_move)

    def test_unexplained_change_keeps_turn(self):
        """Ошибка распознавания не должна отдавать ход сопернику."""
        tracker = TurnTracker()
        board = chess.Board()
        tracker.update(board.board_fen())
        board.push_san("e4")
        snap = tracker.update(board.board_fen())
        self.assertEqual(snap.turn, chess.BLACK)          # ход перешёл к чёрным
        board.push_san("e5")
        snap = tracker.update(board.board_fen())
        self.assertEqual(snap.turn, chess.WHITE)          # мой ход
        # на кадре «появился» лишний белый слон на c6 — так быть не может
        broken = chess.Board()
        for move in ("e4", "e5"):
            broken.push_san(move)
        broken.set_piece_at(chess.C6, chess.Piece(chess.BISHOP, chess.WHITE))
        snap = tracker.update(broken.board_fen())
        self.assertEqual(snap.turn, chess.WHITE,
                         "непонятное изменение позиции не переворачивает очередь")
        self.assertTrue(snap.uncertain_turn)

    def test_move_leading_to(self):
        before = chess.Board().board_fen()
        b = chess.Board()
        b.push_san("e4")
        move = move_leading_to(before, b.board_fen(), chess.WHITE)
        self.assertEqual(move.uci(), "e2e4")
        self.assertIsNone(move_leading_to(before, b.board_fen(), chess.BLACK))


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.engine = BuiltinEngine(max_depth=3)

    def test_finds_mate_in_one(self):
        a = self.engine.analyse("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", movetime=0.5)
        self.assertEqual(a.best_move.uci(), "a1a8")
        self.assertEqual(a.mate_in, 1)

    def test_takes_free_queen(self):
        a = self.engine.analyse("4k3/8/8/3q4/4P3/8/8/4K3 w - - 0 1", movetime=0.5)
        self.assertEqual(a.best_move.uci(), "e4d5")

    def test_finds_mate_in_two(self):
        fen = "2rr3k/pp3pp1/1nnqbN1p/3pN3/2pP4/2P3Q1/PPB4P/R4RK1 w - - 0 1"
        a = self.engine.analyse(fen, movetime=2.0)
        self.assertEqual(a.best_move.uci(), "g3g6")
        self.assertEqual(a.mate_in, 2)

    def test_factory_falls_back_to_builtin(self):
        engine = make_engine("auto")
        self.assertIn(engine.__class__.__name__,
                      ("BuiltinEngine", "StockfishEngine", "SafeEngine"))
        if find_stockfish() is None:
            self.assertIsInstance(engine, BuiltinEngine)

    def test_dead_engine_switches_to_builtin(self):
        """Упавший Stockfish не роняет программу: подсказки идут встроенным."""
        from chess_assist.engine import SafeEngine

        class Dead:
            name = "Dead"

            def __init__(self):
                self.calls = 0

            def analyse(self, fen, movetime=1.0, depth=None):
                self.calls += 1
                raise RuntimeError("engine process died unexpectedly")

            def close(self):
                pass

        dead, backup = Dead(), BuiltinEngine(max_depth=2)
        engine = SafeEngine(dead, backup)
        a = engine.analyse("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", movetime=0.5)
        self.assertTrue(engine.fell_back)
        self.assertEqual(a.best_move.uci(), "a1a8")
        self.assertEqual(dead.calls, 1)        # второй раз уже не дёргаем
        engine.analyse("4k3/8/8/3q4/4P3/8/8/4K3 w - - 0 1", movetime=0.3)
        self.assertEqual(dead.calls, 1)

    def test_stockfish_restarts_after_crash(self):
        """Движок перезапускается, если процесс умер, — и отвечает."""
        import chess.engine as ce
        from chess_assist.engine import StockfishEngine

        class Flaky(StockfishEngine):
            def __init__(self):
                super().__init__("nope")
                self.runs = 0

            def _ensure(self):
                return None

            def _analyse_once(self, fen, movetime, depth):
                self.runs += 1
                if self.runs == 1:
                    raise ce.EngineTerminatedError("engine process died")
                return Analysis(fen=fen, best_move=chess.Move.from_uci("a1a8"),
                                mate_in=1, depth=1)

        eng = Flaky()
        a = eng.analyse("6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1", movetime=0.5)
        self.assertEqual(eng.runs, 2)
        self.assertEqual(a.best_move.uci(), "a1a8")

    def test_win_fast_prefers_shortest_mate(self):
        """Режим «выиграть как можно быстрее» выбирает мат в 1, а не в 2."""
        fen = "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"
        plain = BuiltinEngine(max_depth=3).analyse(fen, movetime=0.5)
        fast = BuiltinEngine(max_depth=3, fast_mate=True).analyse(fen, movetime=0.5)
        self.assertEqual(plain.mate_in, 1)
        self.assertEqual(fast.mate_in, 1)
        self.assertTrue(fast.fast_mate)

    def test_win_fast_prefers_check_among_equal_moves(self):
        """Из равных по оценке ходов режим берёт шах, а не размен."""
        fen = "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"
        board = chess.Board(fen)
        quiet = chess.Move.from_uci("a1a2")
        check = chess.Move.from_uci("a1a8")
        scored = [(0, quiet), (0, check)]          # оценки равны
        plain = BuiltinEngine(max_depth=2)._prefer(board, scored)
        fast = BuiltinEngine(max_depth=2, fast_mate=True)._prefer(board, scored)
        self.assertEqual(plain[0][1], quiet)       # без режима порядок не меняем
        self.assertEqual(fast[0][1], check)

    def test_win_fast_keeps_mat_distance(self):
        """Режим не ломает поиск: мат в 2 так и остаётся матом в 2."""
        fen = "2rr3k/pp3pp1/1nnqbN1p/3pN3/2pP4/2P3Q1/PPB4P/R4RK1 w - - 0 1"
        a = BuiltinEngine(max_depth=4, fast_mate=True).analyse(fen, movetime=3.0)
        self.assertEqual(a.mate_in, 2)
        self.assertEqual(a.best_move.uci(), "g3g6")


if __name__ == "__main__":
    unittest.main()


class TestAssistantResilience(unittest.TestCase):
    """Сбои движка и кадров не должны останавливать подсказки."""

    def _assistant(self, engine):
        from chess_assist.cli import ChessAssistant
        a = ChessAssistant.__new__(ChessAssistant)
        from chess_assist.pieces import PieceClassifier
        a.templates = TEMPLATES
        a.classifier = PieceClassifier(TEMPLATES)
        a.fast_mate = False
        a.engine = engine
        a.engine_error = ""
        a.movetime = 0.3
        a.player = "white"
        a.flip = False
        from chess_assist.positions import TurnTracker
        a.tracker = TurnTracker(default_turn=chess.WHITE)
        a.locator = BoardLocator()
        a._analysis = None
        return a

    def test_step_survives_engine_crash(self):
        class Boom:
            name = "Boom"

            def analyse(self, fen, movetime=1.0, depth=None):
                raise RuntimeError("engine process died unexpectedly")

        a = self._assistant(Boom())
        board = chess.Board()
        for san in ("e4", "c5"):
            board.push_san(san)
        frame = put_on_desktop(render_position(TEMPLATES, board), seed=0)
        res = a.step(frame)
        self.assertIsNotNone(res)                    # кадр обработан
        self.assertIsNone(res["analysis"].best_move)  # подсказки нет...
        self.assertIn("недоступен", res["label"])     # ...и это сказано словами
        self.assertIn("RuntimeError", a.engine_error)

    def test_engine_recovers_on_next_frame(self):
        """После падения следующий кадр снова считается (движок поднялся)."""
        from chess_assist.engine import SafeEngine

        class Once:
            name = "Once"

            def __init__(self):
                self.n = 0

            def analyse(self, fen, movetime=1.0, depth=None):
                self.n += 1
                if self.n == 1:
                    raise RuntimeError("boom")
                return Analysis(fen=fen, best_move=chess.Move.from_uci("e2e4"))

            def close(self):
                pass

        a = self._assistant(SafeEngine(Once(), BuiltinEngine(max_depth=2)))
        frame = put_on_desktop(render_position(TEMPLATES, chess.Board()), seed=0)
        res = a.step(frame)
        self.assertIsNotNone(res["analysis"].best_move)
        self.assertEqual(a.engine_error, "")


class TestResponsiveness(unittest.TestCase):
    """Расчёт идёт в фоне, а одинаковые кадры не пересчитываются."""

    def test_worker_keeps_main_thread_free(self):
        """Пока движок думает, главный поток успевает рисовать кадры."""
        import time as _t
        from chess_assist.cli import AnalysisWorker, ChessAssistant

        class Slow:
            name = "Slow"

            def analyse(self, fen, movetime=1.0, depth=None):
                _t.sleep(0.6)
                return Analysis(fen=fen, best_move=chess.Move.from_uci("e2e4"))

            def close(self):
                pass

        a = ChessAssistant.__new__(ChessAssistant)
        from chess_assist.pieces import PieceClassifier
        from chess_assist.positions import TurnTracker
        a.templates = TEMPLATES
        a.classifier = PieceClassifier(TEMPLATES)
        a.fast_mate = False
        a.engine = Slow()
        a.engine_error = ""
        a.movetime = 1.0
        a.player = "white"
        a.flip = False
        a.tracker = TurnTracker(default_turn=chess.WHITE)
        a.locator = BoardLocator()
        a._analysis = None
        a._thumb_cache = None

        frame = put_on_desktop(render_position(TEMPLATES, chess.Board()), seed=0)
        worker = AnalysisWorker(a)
        worker.submit(frame.copy())
        _t.sleep(0.05)
        self.assertTrue(worker.busy)          # расчёт идёт в фоне
        # главный поток за это время не блокируется
        started = _t.time()
        for _ in range(20):
            worker.poll()
            _t.sleep(0.01)
        self.assertLess(_t.time() - started, 0.4)
        result = None
        for _ in range(100):
            result = worker.poll()
            if result is not None:
                break
            _t.sleep(0.05)
        worker.stop()
        self.assertIsNotNone(result)
        self.assertEqual(result["analysis"].best_san, "e4")

    def test_same_frame_is_skipped(self):
        """Кадр с той же доской не требует повторного распознавания."""
        from chess_assist.cli import ChessAssistant
        a = ChessAssistant(engine="builtin", depth=2, movetime=0.2)
        frame = put_on_desktop(render_position(TEMPLATES, chess.Board()), seed=0)
        self.assertIsNotNone(a.step(frame))
        first = a.same_as_last(frame)             # первый раз — кэша ещё нет
        self.assertIsInstance(first, bool)
        self.assertTrue(a.same_as_last(frame))    # дальше — «доска та же»
        a.close()

    def test_changed_frame_is_detected(self):
        """Ход на доске не должен теряться из-за пропуска кадров."""
        from chess_assist.cli import ChessAssistant
        a = ChessAssistant(engine="builtin", depth=2, movetime=0.2)
        board = chess.Board()
        frame = put_on_desktop(render_position(TEMPLATES, board), seed=0)
        self.assertIsNotNone(a.step(frame))
        a.same_as_last(frame)                     # запоминаем кадр
        self.assertTrue(a.same_as_last(frame))
        board.push_san("e4")
        moved = put_on_desktop(render_position(TEMPLATES, board,
                                              last_move=board.peek()), seed=0)
        self.assertFalse(a.same_as_last(moved))
        a.close()


class TestControlPanel(unittest.TestCase):
    """Кнопки под кадром: раскладка, клики и действия."""

    def test_buttons_fit_the_frame_width(self):
        from chess_assist.panel import ControlPanel
        panel = ControlPanel()
        for width in (300, 520, 900):
            panel.reshape(width)
            last = panel.buttons[-1]
            self.assertLessEqual(last.x + last.w, width)
            self.assertGreater(last.w, 24)
            for b in panel.buttons:            # кнопки не наезжают друг на друга
                self.assertGreaterEqual(b.x, 0)
        self.assertEqual(panel.stack(np.zeros((100, 520, 3), np.uint8)).shape[0],
                         100 + panel.height)

    def test_click_on_button_returns_action(self):
        from chess_assist.panel import ControlPanel
        panel = ControlPanel()
        panel.reshape(560)
        y = panel.height // 2
        for b in panel.buttons:
            x = b.x + b.w // 2
            self.assertEqual(panel.on_mouse(cv2.EVENT_LBUTTONDOWN, x, y), b.key)
        self.assertIsNone(panel.on_mouse(cv2.EVENT_LBUTTONDOWN, 560 - 2, 2))

    def test_click_below_frame_goes_to_panel(self):
        from chess_assist.panel import mouse_to_canvas
        in_panel, _, y = mouse_to_canvas(cv2.EVENT_LBUTTONDOWN, 10, 410, 400)
        self.assertTrue(in_panel)
        self.assertEqual(y, 10)
        in_panel, _, y = mouse_to_canvas(cv2.EVENT_LBUTTONDOWN, 10, 100, 400)
        self.assertFalse(in_panel)
        self.assertEqual(y, 100)

    def test_every_button_has_a_job(self):
        """Кнопка панели и клавиша делают одно и то же действие."""
        from chess_assist.cli import KEY_TO_ACTION
        from chess_assist.panel import DEFAULT_BUTTONS
        keys = {b.key for b in DEFAULT_BUTTONS}
        self.assertEqual(keys, {"flip_turn", "freeze", "unfreeze", "reset",
                                "save", "quit"})
        self.assertEqual(set(KEY_TO_ACTION.values()), keys)

    def test_actions_change_state(self):
        from chess_assist.cli import ChessAssistant, WatchActions
        a = ChessAssistant(engine="builtin", depth=2, movetime=0.2)
        act = WatchActions(a)
        board = chess.Board()
        frame = put_on_desktop(render_position(TEMPLATES, board), seed=0)
        res = a.step(frame)
        self.assertIsNotNone(res)
        disp = res["annotated"]
        start_turn = a.tracker.default_turn
        act.do("flip_turn", res, disp)
        self.assertNotEqual(a.tracker.default_turn, start_turn)   # очередь сменилась
        self.assertIn("white" if a.tracker.default_turn else "black", act.saved_note)
        act.do("freeze", res, disp)
        self.assertIsNotNone(act.frozen)
        self.assertTrue(act.active()["freeze"])
        act.do("unfreeze", res, disp)
        self.assertIsNone(act.frozen)
        act.do("reset", res, disp)
        self.assertEqual(a.tracker.history, [])
        act.do("quit", res, disp)
        self.assertTrue(act.quit)
        a.close()


class TestWindowPicking(unittest.TestCase):
    """Логика выбора окна: без Windows проверяем разбор списка и заголовков."""

    def test_find_window_by_title(self):
        from chess_assist.window import WindowInfo, find_window
        windows = [
            WindowInfo(hwnd=1, title="Chess.com - Mozilla Firefox", x=0, y=0, w=1200, h=900),
            WindowInfo(hwnd=2, title="Блокнот", x=0, y=0, w=600, h=400),
        ]
        self.assertEqual(find_window("firefox", windows).hwnd, 1)
        self.assertEqual(find_window("Chess.com", windows).hwnd, 1)
        self.assertIsNone(find_window("discord", windows))

    def test_pick_window_by_number_and_title(self):
        from chess_assist.window import WindowInfo, pick_window
        windows = [
            WindowInfo(hwnd=10, title="Lichess", x=0, y=0, w=900, h=900),
            WindowInfo(hwnd=11, title="Steam", x=0, y=0, w=800, h=600),
        ]
        answers = iter(["2"])
        self.assertEqual(pick_window(windows, input_fn=lambda _p: next(answers)).hwnd, 11)
        answers = iter(["lichess"])
        self.assertEqual(pick_window(windows, input_fn=lambda _p: next(answers)).hwnd, 10)
        answers = iter(["", ""])
        self.assertEqual(pick_window(windows, input_fn=lambda _p: next(answers)).hwnd, 10)

    def test_pick_window_retries_on_bad_input(self):
        from chess_assist.window import WindowInfo, pick_window
        windows = [WindowInfo(hwnd=1, title="Board", x=0, y=0, w=500, h=500)]
        answers = iter(["99", "абракадабра", "1"])
        self.assertEqual(pick_window(windows, input_fn=lambda _p: next(answers)).hwnd, 1)

    def test_place_beside_keeps_window_on_screen(self):
        from chess_assist.window import place_beside
        x, y = place_beside((100, 100, 800, 800), (400, 300))
        self.assertGreaterEqual(x, 0)
        self.assertGreaterEqual(y, 0)
