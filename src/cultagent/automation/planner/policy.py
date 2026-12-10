"""LinUCB contextual bandit with Sherman-Morrison updates (plan §5.3.4). Pure Python.

``score = theta.phi + alpha * sqrt(phi^T A^-1 phi)``, ``theta = A^-1 b``,
``alpha = alpha0 / sqrt(1 + n / 200)``. ``A^-1`` is maintained by rank-1 Sherman-Morrison
updates (O(d^2)). Selection is epsilon-greedy over the UCB ranking with recorded propensities
so decisions can be evaluated offline (IPS / doubly robust) in ``tools/planner_lab``.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass, field
from operator import mul
from typing import Any

Vector = list[float]
Matrix = list[list[float]]


def identity(d: int, scale: float = 1.0) -> Matrix:
    return [[scale if i == j else 0.0 for j in range(d)] for i in range(d)]


def matvec(m: Matrix, v: Sequence[float]) -> Vector:
    return [sum(map(mul, row, v)) for row in m]


def dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(map(mul, a, b))


def sherman_morrison(a_inv: Matrix, x: Sequence[float]) -> Matrix:
    """Return ``(A + x x^T)^-1`` given ``A^-1`` (A symmetric)."""
    u = matvec(a_inv, x)  # A^-1 x (= (x^T A^-1)^T by symmetry)
    denom = 1.0 + dot(x, u)
    d = len(x)
    return [[a_inv[i][j] - u[i] * u[j] / denom for j in range(d)] for i in range(d)]


@dataclass
class LinUCB:
    d: int
    alpha0: float = 1.0
    ridge: float = 1.0
    a_inv: Matrix = field(default_factory=list)
    b: Vector = field(default_factory=list)
    n: int = 0

    def __post_init__(self) -> None:
        if not self.a_inv:
            self.a_inv = identity(self.d, 1.0 / self.ridge)
        if not self.b:
            self.b = [0.0] * self.d

    @property
    def alpha(self) -> float:
        return self.alpha0 / math.sqrt(1.0 + self.n / 200.0)

    def theta(self) -> Vector:
        return matvec(self.a_inv, self.b)

    def scores(self, contexts: Sequence[Sequence[float]]) -> list[tuple[float, float, float]]:
        """``(ucb, mean, width)`` per context."""
        theta = self.theta()
        alpha = self.alpha
        a_inv = self.a_inv
        out = []
        for phi in contexts:
            mean = dot(theta, phi)
            u = matvec(a_inv, phi)
            width = math.sqrt(max(dot(phi, u), 0.0))
            out.append((mean + alpha * width, mean, width))
        return out

    def update(self, phi: Sequence[float], reward: float) -> None:
        if len(phi) != self.d:
            raise ValueError(f"context has {len(phi)} features, model expects {self.d}")
        self.a_inv = sherman_morrison(self.a_inv, phi)
        self.b = [bi + reward * xi for bi, xi in zip(self.b, phi, strict=True)]
        self.n += 1

    def to_json(self) -> dict[str, Any]:
        return {
            "d": self.d,
            "alpha0": self.alpha0,
            "ridge": self.ridge,
            "a_inv": [[round(x, 12) for x in row] for row in self.a_inv],
            "b": [round(x, 12) for x in self.b],
            "n": self.n,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any] | None, d: int, alpha0: float) -> LinUCB:
        if not raw or int(raw.get("d") or 0) != d:
            return cls(d=d, alpha0=alpha0)  # feature layout changed: start fresh
        return cls(
            d=d,
            alpha0=alpha0,
            ridge=float(raw.get("ridge") or 1.0),
            a_inv=[[float(x) for x in row] for row in raw["a_inv"]],
            b=[float(x) for x in raw["b"]],
            n=int(raw.get("n") or 0),
        )


@dataclass(frozen=True)
class Choice:
    index: int
    propensity: float
    explored: bool
    ranking: list[int]
    scores: list[tuple[float, float, float]]


def choose(
    model: LinUCB | None,
    contexts: Sequence[Sequence[float]],
    rng: random.Random,
    *,
    epsilon: float,
    fallback_scores: Sequence[float] | None = None,
) -> Choice:
    """Epsilon-greedy over the UCB ranking; returns the chosen index and its propensity.

    ``model=None`` ranks by ``fallback_scores`` (heuristic policy behind the flag, §6b).
    """
    k = len(contexts)
    if k == 0:
        raise ValueError("no candidates")
    if model is not None:
        scores = model.scores(contexts)
        keys = [s[0] for s in scores]
    else:
        keys = list(fallback_scores or [0.0] * k)
        scores = [(s, s, 0.0) for s in keys]
    ranking = sorted(range(k), key=lambda i: (-keys[i], i))
    epsilon = min(max(epsilon, 0.0), 1.0)
    explored = rng.random() < epsilon
    index = rng.randrange(k) if explored else ranking[0]
    propensity = epsilon / k + ((1.0 - epsilon) if index == ranking[0] else 0.0)
    return Choice(index, propensity, explored, ranking, scores)
