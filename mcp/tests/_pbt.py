"""Zero-dependency reusable Property-Based Testing (PBT) helper with shrinking.

Usage:
    from _pbt import forall, st

    @forall(cases=80, seed=20261223, x=st.unsafe_html_text(), n=st.integers(1, 5))
    def test_invariant(self, x, n):
        ...
"""
from __future__ import annotations

from dataclasses import dataclass
import functools
import os
import random
from typing import Any, Callable


@dataclass(frozen=True)
class Strategy:
    draw: Callable[[random.Random], Any]
    shrink_fn: Callable[[Any], list[Any]] | None = None

    def shrink(self, value: Any) -> list[Any]:
        return self.shrink_fn(value) if self.shrink_fn else []


def _shrink_str(s: str) -> list[str]:
    if not s:
        return []
    candidates = ['']
    if len(s) > 1:
        mid = len(s) // 2
        candidates.extend([s[:mid], s[mid:], s[:-1], s[1:]])
    return list(dict.fromkeys(c for c in candidates if len(c) < len(s)))


def _shrink_list(items: list[Any], elem_strat: Strategy) -> list[list[Any]]:
    if not items:
        return []
    out: list[list[Any]] = []
    if len(items) > 1:
        mid = len(items) // 2
        out.extend([items[:mid], items[mid:], items[:-1], items[1:]])
    else:
        out.append([])
    for i, item in enumerate(items[:4]):
        for smaller in elem_strat.shrink(item)[:2]:
            out.append(items[:i] + [smaller] + items[i + 1:])
    return out


class _Strategies:
    @staticmethod
    def integers(min_value: int = 0, max_value: int = 100) -> Strategy:
        def draw(rng: random.Random) -> int:
            return rng.randint(min_value, max_value)

        def shrink(v: int) -> list[int]:
            if v == min_value:
                return []
            target = 0 if min_value <= 0 <= max_value else min_value
            if v == target:
                return []
            mid = (v + target) // 2
            return list(dict.fromkeys(c for c in (target, mid) if c != v))

        return Strategy(draw, shrink)

    @staticmethod
    def booleans() -> Strategy:
        return Strategy(lambda rng: rng.choice([False, True]), lambda v: [False] if v else [])

    @staticmethod
    def sampled_from(values) -> Strategy:
        seq = list(values)
        if not seq:
            raise ValueError('sampled_from requires a non-empty sequence')
        return Strategy(lambda rng: rng.choice(seq), lambda v: [seq[0]] if v != seq[0] else [])

    @staticmethod
    def text(alphabet: str, min_size: int = 0, max_size: int = 32) -> Strategy:
        def draw(rng: random.Random) -> str:
            n = rng.randint(min_size, max_size)
            return ''.join(rng.choice(alphabet) for _ in range(n))

        return Strategy(draw, lambda s: [c for c in _shrink_str(s) if len(c) >= min_size])

    @staticmethod
    def cjk_text(min_size: int = 1, max_size: int = 30) -> Strategy:
        alphabet = '人工智能算法架构知识库检索评测语音打断多轮对话数字人后端工程苏州上海无锡园区PythonMCPFastAPI '
        return _Strategies.text(alphabet, min_size=min_size, max_size=max_size)

    @staticmethod
    def unsafe_html_text(min_size: int = 0, max_size: int = 60) -> Strategy:
        tokens = [
            '<script>alert(1)</script>',
            '<img src=x onerror=alert(1)>',
            '<b>重点</b>',
            '<b>未闭合',
            '</b>',
            '&amp;',
            '"引号"',
            "'单引号'",
            'A & B < C > D',
            'AI应用开发',
            'LangGraph/MCP',
            '多轮对话',
            '\n换行',
        ]

        def draw(rng: random.Random) -> str:
            k = rng.randint(1 if min_size > 0 else 0, 5)
            out = ''.join(rng.choice(tokens) for _ in range(k))
            return out[:max_size] if max_size else out

        return Strategy(draw, lambda s: [c for c in _shrink_str(s) if len(c) >= min_size])

    @staticmethod
    def lists(element: Strategy, min_size: int = 0, max_size: int = 6, unique: bool = False) -> Strategy:
        def draw(rng: random.Random) -> list[Any]:
            n = rng.randint(min_size, max_size)
            out: list[Any] = []
            attempts = 0
            while len(out) < n and attempts < n * 10 + 10:
                attempts += 1
                v = element.draw(rng)
                if unique and v in out:
                    continue
                out.append(v)
            return out

        def shrink(val: list[Any]) -> list[list[Any]]:
            res = []
            for cand in _shrink_list(val, element):
                if len(cand) < min_size:
                    continue
                if unique and len(set(cand)) != len(cand):
                    continue
                res.append(cand)
            return res

        return Strategy(draw, shrink)


st = _Strategies()


def forall(*, cases: int = 60, seed: int = 20261223, **strategies: Strategy):
    """Run a test method across randomized generated inputs and shrink any failure."""
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            actual_seed = int(os.environ.get('JOB_AGENT_PBT_SEED', seed))
            rng = random.Random(actual_seed)
            for idx in range(cases):
                sample = {name: strat.draw(rng) for name, strat in strategies.items()}
                try:
                    fn(self, *args, **sample, **kwargs)
                except AssertionError as exc:
                    minimal = _shrink_sample(self, fn, args, kwargs, strategies, sample)
                    raise AssertionError(
                        f'PBT failure on case #{idx} (seed={actual_seed})\n'
                        f'Minimal counterexample: {minimal!r}\n'
                        f'Original error: {exc}'
                    ) from exc
        return wrapper
    return decorator


def _shrink_sample(self, fn, args, kwargs, strategies: dict[str, Strategy], failing: dict[str, Any]) -> dict[str, Any]:
    current = dict(failing)
    for _ in range(25):
        improved = False
        for name, strat in strategies.items():
            for cand in strat.shrink(current[name]):
                trial = dict(current)
                trial[name] = cand
                try:
                    fn(self, *args, **trial, **kwargs)
                except AssertionError:
                    current = trial
                    improved = True
                    break
            if improved:
                break
        if not improved:
            break
    return current
