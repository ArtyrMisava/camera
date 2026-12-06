"""Шахматный движок: Stockfish, если он есть, иначе встроенный упрощённый.

Внешний движок ищется в таком порядке:
  1. переменная окружения ``STOCKFISH_PATH``;
  2. ``./bin/stockfish*`` рядом с проектом;
  3. ``stockfish`` в PATH.

Если ничего не нашлось, используется :class:`BuiltinEngine` — альфа-бета
поиск на python-chess. Он заметно слабее Stockfish, но находит тактические
ходы и маты в 1-3 хода, чего для подсказки новичку обычно достаточно.
"""

from __future__ import annotations

import glob
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

import chess
import numpy as np


@dataclass
class Analysis:
    fen: str
    best_move: Optional[chess.Move]
    score_cp: Optional[int] = None       # оценка в сантипешках с точки зрения ходящего
    mate_in: Optional[int] = None         # мат в N полуходов (положительный — мы ставим)
    pv: List[chess.Move] = field(default_factory=list)
    depth: int = 0
    engine: str = ""

    @property
    def best_san(self) -> str:
        if self.best_move is None:
            return "—"
        try:
            return chess.Board(self.fen).san(self.best_move)
        except Exception:
            return self.best_move.uci()

    @property
    def score_text(self) -> str:
        if self.mate_in is not None:
            return f"мат в {abs(self.mate_in)}"
        if self.score_cp is None:
            return "?"
        return f"{self.score_cp / 100:+.2f}"

    def is_winning(self) -> bool:
        if self.mate_in is not None:
            return self.mate_in > 0
        return self.score_cp is not None and self.score_cp >= 150


def find_stockfish() -> Optional[str]:
    env = os.environ.get("STOCKFISH_PATH")
    if env and Path(env).exists():
        return env
    root = Path(__file__).resolve().parent.parent
    for pattern in ("bin/stockfish*", "bin/*/stockfish*", "stockfish*"):
        for p in sorted(glob.glob(str(root / pattern))):
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
    return shutil.which("stockfish") or shutil.which("stockfish.exe")


# --------------------------------------------------------------------------
# внешний UCI-движок
# --------------------------------------------------------------------------
class StockfishEngine:
    name = "Stockfish"

    def __init__(self, path: str):
        self.path = path
        self._engine = None
        self._board = None

    def _ensure(self):
        if self._engine is None:
            import chess.engine
            self._engine = chess.engine.SimpleEngine.popen_uci(self.path)
        return self._engine

    def analyse(self, fen: str, movetime: float = 0.8, depth: Optional[int] = None) -> Analysis:
        import chess.engine
        eng = self._ensure()
        board = chess.Board(fen)
        limit = chess.engine.Limit(time=movetime) if depth is None else chess.engine.Limit(depth=depth)
        info = eng.analyse(board, limit)
        move = info.get("pv", [None])[0] if info.get("pv") else None
        score = info.get("score")
        cp = mate = None
        if score is not None:
            pov = score.pov(board.turn)
            cp = pov.score(mate_score=100000)
            if pov.is_mate():
                mate = pov.mate()
                cp = None
        return Analysis(fen=fen, best_move=move, score_cp=cp, mate_in=mate,
                        pv=list(info.get("pv", [])), depth=info.get("depth", 0),
                        engine=f"{self.name} ({Path(self.path).name})")

    def close(self):
        if self._engine is not None:
            try:
                self._engine.quit()
            except Exception:
                pass
            self._engine = None

    def __del__(self):
        self.close()


# --------------------------------------------------------------------------
# встроенный движок
# --------------------------------------------------------------------------
PIECE_VALUE = {
    chess.PAWN: 100, chess.KNIGHT: 320, chess.BISHOP: 330,
    chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0,
}

# таблицы позиции (для белых; для чёрных отражаются по вертикали)
PAWN_PST = [
    0, 0, 0, 0, 0, 0, 0, 0,
    5, 10, 10, -20, -20, 10, 10, 5,
    5, -5, -10, 0, 0, -10, -5, 5,
    0, 0, 0, 20, 20, 0, 0, 0,
    5, 5, 10, 25, 25, 10, 5, 5,
    10, 10, 20, 30, 30, 20, 10, 10,
    50, 50, 50, 50, 50, 50, 50, 50,
    0, 0, 0, 0, 0, 0, 0, 0,
]
KNIGHT_PST = [
    -50, -40, -30, -30, -30, -30, -40, -50,
    -40, -20, 0, 5, 5, 0, -20, -40,
    -30, 5, 10, 15, 15, 10, 5, -30,
    -30, 0, 15, 20, 20, 15, 0, -30,
    -30, 5, 15, 20, 20, 15, 5, -30,
    -30, 0, 10, 15, 15, 10, 0, -30,
    -40, -20, 0, 0, 0, 0, -20, -40,
    -50, -40, -30, -30, -30, -30, -40, -50,
]
BISHOP_PST = [
    -20, -10, -10, -10, -10, -10, -10, -20,
    -10, 5, 0, 0, 0, 0, 5, -10,
    -10, 10, 10, 10, 10, 10, 10, -10,
    -10, 0, 10, 10, 10, 10, 0, -10,
    -10, 5, 5, 10, 10, 5, 5, -10,
    -10, 0, 5, 10, 10, 5, 0, -10,
    -10, 0, 0, 0, 0, 0, 0, -10,
    -20, -10, -10, -10, -10, -10, -10, -20,
]
KING_PST = [
    -30, -40, -40, -50, -50, -40, -40, -30,
    -30, -40, -40, -50, -50, -40, -40, -30,
    -30, -40, -40, -50, -50, -40, -40, -30,
    -30, -40, -40, -50, -50, -40, -40, -30,
    -20, -30, -30, -40, -40, -30, -30, -20,
    -10, -20, -20, -20, -20, -20, -20, -10,
    20, 20, 0, 0, 0, 0, 20, 20,
    20, 30, 10, 0, 0, 10, 30, 20,
]
ROOK_PST = [0] * 64
QUEEN_PST = [0] * 64
PST = {
    chess.PAWN: PAWN_PST, chess.KNIGHT: KNIGHT_PST, chess.BISHOP: BISHOP_PST,
    chess.ROOK: ROOK_PST, chess.QUEEN: QUEEN_PST, chess.KING: KING_PST,
}

MATE = 100000


def evaluate(board: chess.Board) -> int:
    """Оценка позиции в сантипешках с точки зрения стороны, которая ходит."""
    if board.is_checkmate():
        return -MATE
    if board.is_stalemate() or board.is_insufficient_material():
        return 0
    total = 0
    for sq, piece in board.piece_map().items():
        idx = sq if piece.color == chess.WHITE else chess.square_mirror(sq)
        val = PIECE_VALUE[piece.piece_type] + PST[piece.piece_type][idx]
        total += val if piece.color == chess.WHITE else -val
    return total if board.turn == chess.WHITE else -total


class BuiltinEngine:
    name = "Builtin"

    def __init__(self, max_depth: int = 4):
        self.max_depth = max_depth
        self.nodes = 0

    # --- поиск --------------------------------------------------------
    def _order(self, board: chess.Board, moves: List[chess.Move]) -> List[chess.Move]:
        def key(m: chess.Move):
            score = 0
            if board.is_capture(m):
                victim = board.piece_at(m.to_square)
                attacker = board.piece_at(m.from_square)
                if victim and attacker:
                    score += 10 * PIECE_VALUE[victim.piece_type] - PIECE_VALUE[attacker.piece_type]
                else:
                    score += 100
            if m.promotion:
                score += 800
            if board.gives_check(m):
                score += 50
            return -score
        return sorted(moves, key=key)

    def _quiesce(self, board: chess.Board, alpha: int, beta: int, depth: int = 0) -> int:
        stand = evaluate(board)
        if stand >= beta:
            return beta
        if stand > alpha:
            alpha = stand
        if depth >= 4:
            return alpha
        moves = [m for m in board.legal_moves if board.is_capture(m) or m.promotion]
        for move in self._order(board, moves):
            self.nodes += 1
            board.push(move)
            score = -self._quiesce(board, -beta, -alpha, depth + 1)
            board.pop()
            if score >= beta:
                return beta
            if score > alpha:
                alpha = score
        return alpha

    def _negamax(self, board: chess.Board, depth: int, alpha: int, beta: int,
                 deadline: float, ply: int = 0) -> int:
        if self.nodes % 512 == 0 and time.time() > deadline:
            raise TimeoutError
        if board.is_game_over(claim_draw=False):
            if board.is_checkmate():
                return -MATE + ply
            return 0
        if depth == 0:
            return self._quiesce(board, alpha, beta)
        best = -MATE * 2
        for move in self._order(board, list(board.legal_moves)):
            self.nodes += 1
            board.push(move)
            try:
                score = -self._negamax(board, depth - 1, -beta, -alpha, deadline, ply + 1)
            finally:
                board.pop()
            if score > best:
                best = score
            if best > alpha:
                alpha = best
            if alpha >= beta:
                break
        return best

    def _search_root(self, board: chess.Board, depth: int, deadline: float):
        alpha, beta = -MATE * 2, MATE * 2
        scored = []
        for move in self._order(board, list(board.legal_moves)):
            self.nodes += 1
            board.push(move)
            try:
                score = -self._negamax(board, depth - 1, -beta, -alpha, deadline, 1)
            finally:
                board.pop()
            scored.append((score, move))
            if score > alpha:
                alpha = score
            if time.time() > deadline:
                raise TimeoutError
        scored.sort(key=lambda x: -x[0])
        return scored

    def analyse(self, fen: str, movetime: float = 1.0, depth: Optional[int] = None) -> Analysis:
        board = chess.Board(fen)
        if board.is_game_over(claim_draw=False):
            return Analysis(fen=fen, best_move=None, engine=self.name,
                            score_cp=0 if not board.is_checkmate() else None,
                            mate_in=0 if board.is_checkmate() else None)
        self.nodes = 0
        deadline = time.time() + max(movetime, 0.05)
        max_depth = depth or self.max_depth
        best_scored = []
        reached = 0
        for d in range(1, max_depth + 1):
            try:
                best_scored = self._search_root(board, d, deadline)
                reached = d
            except TimeoutError:
                break
            if best_scored and abs(best_scored[0][0]) > MATE - 100:
                break
        if not best_scored:
            move = next(iter(board.legal_moves), None)
            return Analysis(fen=fen, best_move=move, engine=self.name, depth=0)

        score, move = best_scored[0]
        mate = None
        cp = score
        if abs(score) > MATE - 100:
            plies = MATE - abs(score)
            mate = (plies + 1) // 2 * (1 if score > 0 else -1)
            cp = None
        pv = [move]
        # краткий PV: доигрываем лучшие ходы жадно ещё на пару полуходов
        b = board.copy()
        b.push(move)
        pv_deadline = time.time() + 0.2
        for _ in range(2):
            if b.is_game_over(claim_draw=False) or time.time() > pv_deadline:
                break
            try:
                scored = self._search_root(b, 2, pv_deadline)
            except TimeoutError:
                break
            if not scored:
                break
            b.push(scored[0][1])
            pv.append(scored[0][1])
        return Analysis(fen=fen, best_move=move, score_cp=cp, mate_in=mate,
                        pv=pv, depth=reached, engine=self.name)


# --------------------------------------------------------------------------
def make_engine(prefer: str = "auto", depth: Optional[int] = None) -> object:
    """Создаёт движок: 'auto' | 'stockfish' | 'builtin'."""
    if prefer in ("auto", "stockfish"):
        path = find_stockfish()
        if path:
            try:
                eng = StockfishEngine(path)
                eng._ensure()
                return eng
            except Exception:
                pass
        if prefer == "stockfish":
            raise RuntimeError(
                "Stockfish не найден. Положите бинарник в ./bin/stockfish "
                "или задайте STOCKFISH_PATH, либо используйте --engine builtin."
            )
    return BuiltinEngine(max_depth=depth or 4)
