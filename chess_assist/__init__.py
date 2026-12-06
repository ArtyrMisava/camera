"""Шахматный ассистент: распознаёт доску на скриншоте и подсказывает ход."""

__version__ = "0.1.0"

from .vision import find_board, build_view, BoardView          # noqa: F401
from .pieces import (TemplateSet, PieceClassifier, read_board,   # noqa: F401
                     BoardReading)
from .engine import make_engine, find_stockfish                  # noqa: F401
from .positions import TurnTracker                               # noqa: F401
from .overlay import overlay_moves                               # noqa: F401
