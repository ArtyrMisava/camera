"""Стенд оценки распознавания: много синтетических досок, ошибка по клеткам.

Запуск:

    python -m chess_assist.evaluate            # краткий отчёт
    python -m chess_assist.evaluate --verbose  # с разбором ошибок
"""

from __future__ import annotations

import argparse
import random
import time
from typing import List, Tuple

import chess
import cv2
import numpy as np

from .pieces import TemplateSet
from .synth import put_on_desktop, render_position
from .vision import BoardLocator, build_view, find_board
from .pieces import PieceClassifier, read_board


def random_positions(count: int, seed: int = 7, max_plies: int = 60) -> List[chess.Board]:
    """Случайные легальные позиции из игры «сама с собой» (плюс несколько этюдов)."""
    rng = random.Random(seed)
    boards: List[chess.Board] = [chess.Board()]
    while len(boards) < count:
        b = chess.Board()
        plies = rng.randint(4, max_plies)
        for _ in range(plies):
            moves = list(b.legal_moves)
            if not moves or b.is_game_over(claim_draw=False):
                break
            b.push(rng.choice(moves))
        if not b.is_game_over(claim_draw=False):
            boards.append(b.copy())
    return boards


def evaluate(count: int = 12, seed: int = 7, verbose: bool = False,
             perspective: bool = False, themes: Tuple[int, ...] = (0, 1, 2, 3)):
    templates = TemplateSet.load()
    classifier = PieceClassifier(templates)
    positions = random_positions(count, seed)

    locator = BoardLocator()
    total_cells = 0
    bad_cells = 0
    board_found = 0
    full_ok = 0
    t0 = time.time()
    for i, board in enumerate(positions):
        theme = themes[i % len(themes)]
        img = render_position(templates, board, theme=theme,
                              last_move=board.peek() if board.move_stack else None)
        frame = put_on_desktop(img, seed=i, perspective=perspective)
        locator.reset()
        view = locator.locate(frame) if i % 3 else find_board(frame)   # часть — «холодный» поиск
        if view is None:
            board_found += 1 if False else 0
            if verbose:
                print(f"[{i}] доска не найдена (theme={theme})")
            bad_cells += 64
            total_cells += 64
            continue
        board_found += 1
        reading = read_board(view, classifier)
        got = reading.fen.split()[0]
        exp = board.board_fen()
        if got == exp:
            full_ok += 1
        else:
            g = chess.Board(exp + " w - - 0 1")
            h = chess.Board(got + " w - - 0 1")
            diff = [(sq, g.piece_at(sq), h.piece_at(sq)) for sq in chess.SQUARES
                    if g.piece_at(sq) != h.piece_at(sq)]
            bad_cells += len(diff)
            if verbose:
                print(f"[{i}] theme={theme}: ошибок {len(diff)}")
                for sq, a, b in diff[:8]:
                    print(f"    {chess.square_name(sq)}: ожидали {a} — получили {b}")
        total_cells += 64

    dt = time.time() - t0
    print(f"позиций: {len(positions)}, доска найдена: {board_found}/{len(positions)}")
    print(f"полностью верных позиций: {full_ok}/{len(positions)}")
    print(f"ошибок по клеткам: {bad_cells}/{total_cells} "
          f"({100.0 * (total_cells - bad_cells) / max(total_cells, 1):.1f}% верных клеток)")
    print(f"время: {dt:.1f} c ({dt / len(positions):.2f} c на позицию)")
    return bad_cells, total_cells


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Оценка качества распознавания досок")
    p.add_argument("--count", type=int, default=12)
    p.add_argument("--seed", type=int, default=7)
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--perspective", action="store_true")
    args = p.parse_args(argv)
    evaluate(args.count, args.seed, args.verbose, args.perspective)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
