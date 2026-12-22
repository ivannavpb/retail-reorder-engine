"""Configuration models and domain defaults for the reorder engine."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class GlobalEngineConfig:
    """Global parameters controlling a reorder point calculation run."""

    lookback_days: int = 60
    default_lead_time_days: int = 7
    default_safety_stock_days: int = 10
    default_ideal_coverage_days: int = 30
    use_display_floor: bool = True
    reference_date: date | None = None

    def validate(self) -> None:
        if self.lookback_days <= 0:
            raise ValueError("lookback_days must be greater than 0")
        if self.default_lead_time_days < 0:
            raise ValueError("default_lead_time_days cannot be negative")
        if self.default_safety_stock_days < 0:
            raise ValueError("default_safety_stock_days cannot be negative")
        if self.default_ideal_coverage_days <= 0:
            raise ValueError("default_ideal_coverage_days must be greater than 0")
