from __future__ import annotations

import importlib

_pkg = importlib.import_module("TurnStile-Solve")

TurnstileError = _pkg.TurnstileError
TurnstileSolver = _pkg.TurnstileSolver
solve = _pkg.solve
__version__ = _pkg.__version__

__all__ = ["TurnstileError", "TurnstileSolver", "solve", "__version__"]
