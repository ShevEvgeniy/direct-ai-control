from dataclasses import dataclass
from typing import Any, Dict


@dataclass
class SpendSpikeResult:
    is_incident: bool
    severity: str | None
    reason: str
    evidence: Dict[str, Any]


class SpendSpikeDetector:
    def __init__(
        self,
        min_spend_warn: float = 30.0,
        min_clicks: int = 30,
        warn_ratio: float = 1.6,
        crit_ratio: float = 2.2,
    ) -> None:
        self.min_spend_warn = min_spend_warn
        self.min_clicks = min_clicks
        self.warn_ratio = warn_ratio
        self.crit_ratio = crit_ratio

    def evaluate(self, current: Dict[str, Any], baseline: Dict[str, Any]) -> SpendSpikeResult:
        current_spend = float(current.get("spend", 0))
        current_clicks = int(current.get("clicks", 0))
        baseline_spend = float(baseline.get("spend", 0))

        if current_clicks < self.min_clicks:
            return SpendSpikeResult(False, None, "not_enough_clicks", self._evidence(current, baseline))

        if current_spend < self.min_spend_warn:
            return SpendSpikeResult(False, None, "not_enough_spend", self._evidence(current, baseline))

        if baseline_spend <= 0:
            return SpendSpikeResult(False, None, "baseline_zero", self._evidence(current, baseline))

        ratio = current_spend / baseline_spend

        if ratio >= self.crit_ratio and current_spend >= self.min_spend_warn * 2:
            return SpendSpikeResult(True, "CRIT", "spend_spike_crit", self._evidence(current, baseline))

        if ratio >= self.warn_ratio:
            return SpendSpikeResult(True, "WARN", "spend_spike_warn", self._evidence(current, baseline))

        return SpendSpikeResult(False, None, "within_threshold", self._evidence(current, baseline))

    def _evidence(self, current: Dict[str, Any], baseline: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "current": current,
            "baseline": baseline,
        }
