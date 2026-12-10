"""CPU budget for planner work (plan §5.3.6).

A token bucket of CPU seconds: capacity ``pct/100 * window_s`` (2 % of one core over 60 s =
1.2 CPU-seconds), refilled at ``pct/100`` CPU-seconds per wall-clock second. Planner code
calls :meth:`CpuBudget.checkpoint` frequently; it charges the ``time.process_time()`` spent
since the last checkpoint, yields to the event loop at least every ~5 ms of wall time, and
sleeps (defers) while the bucket is empty. No threads, no processes.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable


class CpuBudget:
    def __init__(
        self,
        pct: float = 2.0,
        *,
        window_s: float = 60.0,
        yield_every_s: float = 0.005,
        cpu_clock: Callable[[], float] = time.process_time,
        wall_clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        self.pct = max(float(pct), 0.01)
        self.window_s = window_s
        self.yield_every_s = yield_every_s
        self._cpu = cpu_clock
        self._wall = wall_clock
        self._sleep = sleep
        self.tokens = self.capacity
        self._refilled_at = wall_clock()
        self._mark_cpu: float | None = None
        self._mark_wall = wall_clock()
        self.spent_total = 0.0
        self.deferrals = 0
        self.yields = 0

    @property
    def capacity(self) -> float:
        return self.pct / 100.0 * self.window_s

    @property
    def rate(self) -> float:
        return self.pct / 100.0

    def _refill(self) -> None:
        now = self._wall()
        self.tokens = min(self.capacity, self.tokens + (now - self._refilled_at) * self.rate)
        self._refilled_at = now

    def begin(self) -> None:
        """Start metering (call when planner code starts running)."""
        self._mark_cpu = self._cpu()
        self._mark_wall = self._wall()

    def charge(self, cpu_seconds: float) -> None:
        self._refill()
        self.tokens -= max(cpu_seconds, 0.0)
        self.spent_total += max(cpu_seconds, 0.0)

    def end(self) -> None:
        """Stop metering and charge what was spent since the last mark."""
        if self._mark_cpu is not None:
            self.charge(self._cpu() - self._mark_cpu)
        self._mark_cpu = None

    @property
    def available(self) -> bool:
        self._refill()
        return self.tokens > 0

    async def checkpoint(self) -> None:
        """Charge CPU spent so far; yield to the loop; defer while over budget."""
        if self._mark_cpu is None:
            self.begin()
            return
        now_cpu = self._cpu()
        self.charge(now_cpu - self._mark_cpu)
        self._mark_cpu = now_cpu
        if self.tokens <= 0:
            self.deferrals += 1
            wait = min(-self.tokens / self.rate + 0.001, self.window_s)
            await self._sleep(wait)
            self._refill()
            self._mark_cpu = self._cpu()  # time asleep is not ours
            self._mark_wall = self._wall()
        elif self._wall() - self._mark_wall >= self.yield_every_s:
            self.yields += 1
            await self._sleep(0)
            self._mark_cpu = self._cpu()  # other coroutines' CPU is not ours
            self._mark_wall = self._wall()

    def status(self) -> dict[str, float | int]:
        self._refill()
        return {
            "cpu_budget_pct": self.pct,
            "tokens_s": round(self.tokens, 4),
            "capacity_s": round(self.capacity, 4),
            "spent_total_s": round(self.spent_total, 4),
            "deferrals": self.deferrals,
            "yields": self.yields,
        }
