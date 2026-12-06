"""Определение очереди хода и последнего сыгранного хода по истории кадров.

FEN, собранный из картинки, не содержит информации о том, чей ход. Но её
можно вывести: сравниваем две последовательные позиции и проверяем, какая
сторона могла бы сделать ход, превращающий первую позицию во вторую.
Так как пешки назад не ходят, такая проверка почти всегда однозначна.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import chess


def placement(board: chess.Board) -> str:
    return board.board_fen()


def placement_from_fen(fen: str) -> str:
    return fen.split()[0]


def _board_from_placement(p: str, turn: bool) -> chess.Board:
    return chess.Board(f"{p} {'w' if turn else 'b'} - - 0 1")


def _castling_variants(prev: str, cur: str) -> bool:
    """Грубое распознавание рокировки (в FEN из картинки прав на рокировку нет)."""
    prev_rows = prev.split("/")
    cur_rows = cur.split("/")
    return prev_rows != cur_rows and ("K" in prev or "k" in prev) and ("R" in prev or "r" in prev)


def move_leading_to(prev_placement: str, cur_placement: str,
                    turn: chess.Color) -> Optional[chess.Move]:
    """Ход стороны `turn`, после которого позиция `prev` превращается в `cur`."""
    board = _board_from_placement(prev_placement, turn)
    if not board.is_valid():
        # позиция могла быть собрана с ошибкой — всё равно пробуем перебор
        pass
    target = cur_placement
    for move in board.legal_moves:
        board.push(move)
        ok = placement(board) == target
        board.pop()
        if ok:
            return move
    # рокировка: король и ладья прыгают одновременно
    if _castling_variants(prev_placement, cur_placement):
        for move in board.pseudo_legal_moves:
            if board.is_castling(move):
                board.push(move)
                ok = placement(board) == target
                board.pop()
                if ok:
                    return move
    return None


@dataclass
class Snapshot:
    placement: str
    turn: chess.Color = chess.WHITE
    confidence: float = 0.0
    last_move: Optional[chess.Move] = None
    uncertain_turn: bool = False

    def board(self) -> chess.Board:
        b = _board_from_placement(self.placement, self.turn)
        b.turn = self.turn
        return b

    def fen(self) -> str:
        return f"{self.placement} {'w' if self.turn else 'b'} - - 0 1"


@dataclass
class TurnTracker:
    """Ведёт историю позиций и выводит очередь хода."""

    default_turn: chess.Color = chess.WHITE
    history: List[Snapshot] = field(default_factory=list)
    misses: int = 0                 # сколько раз подряд позиция «прыгнула»

    @property
    def last(self) -> Optional[Snapshot]:
        return self.history[-1] if self.history else None

    def reset(self, turn: Optional[chess.Color] = None) -> None:
        self.history.clear()
        self.misses = 0
        if turn is not None:
            self.default_turn = turn

    def update(self, placement_str: str, confidence: float = 0.0) -> Snapshot:
        prev = self.last
        if prev is None:
            snap = Snapshot(placement=placement_str, turn=self.default_turn,
                            confidence=confidence)
            self.history.append(snap)
            return snap

        if prev.placement == placement_str:
            snap = Snapshot(placement=placement_str, turn=prev.turn,
                            confidence=confidence, last_move=prev.last_move,
                            uncertain_turn=prev.uncertain_turn)
            self.history[-1] = snap
            return snap

        # кто мог сделать ход? пробуем обе версии
        mover_w = move_leading_to(prev.placement, placement_str, chess.WHITE)
        mover_b = move_leading_to(prev.placement, placement_str, chess.BLACK)

        if mover_w is not None and mover_b is None:
            turn = chess.BLACK
            move = mover_w
        elif mover_b is not None and mover_w is None:
            turn = chess.WHITE
            move = mover_b
        elif mover_w is not None and mover_b is not None:
            # крайне редко: берём противоположную прошлому ходу сторону
            turn = not prev.turn
            move = mover_w if prev.turn == chess.WHITE else mover_b
        else:
            # Позиция изменилась, но хода, который бы её объяснил, нет.
            # Обычно это ошибка распознавания (блик, подсветка, фигура уехала
            # на пиксель). Не переворачиваем очередь из-за этого: иначе
            # программа «решает», что ходить должен соперник, хотя он уже
            # сходил. Для игрока ничего не меняется — просто тот же ход.
            snap = Snapshot(placement=placement_str, turn=prev.turn,
                            confidence=confidence, last_move=prev.last_move,
                            uncertain_turn=True)
            self.history[-1] = snap
            self.misses += 1
            return snap

        self.misses = 0
        snap = Snapshot(placement=placement_str, turn=turn, confidence=confidence,
                        last_move=move, uncertain_turn=move is None)
        self.history.append(snap)
        if len(self.history) > 32:
            self.history.pop(0)
        return snap

    def undo(self) -> None:
        if self.history:
            self.history.pop()


def last_move_squares(snap: Snapshot) -> Optional[Tuple[chess.Square, chess.Square]]:
    if snap.last_move is not None:
        return snap.last_move.from_square, snap.last_move.to_square
    return None
