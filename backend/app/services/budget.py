"""Credit and LLM-call budgets (review R11, O7).

Per scan: stage budgets for Scrapingdog credits (discovery / corroboration / revisit) and a
cap on LLM calls. Per day: a credit cap enforced against the credit_ledger table. Only one
scan runs at a time (R4), so a simple read-then-write under the scan lock is atomic enough.
"""
from __future__ import annotations

from dataclasses import dataclass, field


class BudgetExceeded(Exception):
    def __init__(self, kind: str, stage: str, needed: int, left: int):
        self.kind, self.stage, self.needed, self.left = kind, stage, needed, left
        super().__init__(f"{kind} budget reached for {stage}: need {needed}, left {left}")


@dataclass
class ScanBudget:
    stage_credits: dict[str, int]
    daily_left: int
    llm_calls_max: int
    used_credits: dict[str, int] = field(default_factory=dict)
    llm_calls: int = 0
    enforce: bool = True  # demo replay spends no real credits but still counts them

    def reserve_credits(self, stage: str, credits: int) -> None:
        used = self.used_credits.get(stage, 0)
        cap = self.stage_credits.get(stage, 0)
        if self.enforce:
            if used + credits > cap:
                raise BudgetExceeded("credit", stage, credits, cap - used)
            if credits > self.daily_left:
                raise BudgetExceeded("daily credit", stage, credits, self.daily_left)
        self.used_credits[stage] = used + credits
        self.daily_left -= credits

    def refund_credits(self, stage: str, credits: int) -> None:
        """A failed request is not charged (no response delivered); give the reservation back."""
        self.used_credits[stage] = max(0, self.used_credits.get(stage, 0) - credits)
        self.daily_left += credits

    def reserve_llm_call(self, step: str) -> None:
        if self.enforce and self.llm_calls + 1 > self.llm_calls_max:
            raise BudgetExceeded("llm call", step, 1, self.llm_calls_max - self.llm_calls)
        self.llm_calls += 1

    @property
    def total_credits(self) -> int:
        return sum(self.used_credits.values())
