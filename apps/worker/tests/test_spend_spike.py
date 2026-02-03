from worker.detectors.spend_spike import SpendSpikeDetector


def test_spend_spike_warn():
    detector = SpendSpikeDetector(min_spend_warn=30, min_clicks=30)
    current = {"spend": 160, "clicks": 50}
    baseline = {"spend": 100, "clicks": 50}
    result = detector.evaluate(current, baseline)
    assert result.is_incident is True
    assert result.severity == "WARN"


def test_spend_spike_crit():
    detector = SpendSpikeDetector(min_spend_warn=30, min_clicks=30)
    current = {"spend": 230, "clicks": 50}
    baseline = {"spend": 100, "clicks": 50}
    result = detector.evaluate(current, baseline)
    assert result.is_incident is True
    assert result.severity == "CRIT"


def test_spend_spike_not_enough_clicks():
    detector = SpendSpikeDetector(min_spend_warn=30, min_clicks=30)
    current = {"spend": 200, "clicks": 10}
    baseline = {"spend": 100, "clicks": 10}
    result = detector.evaluate(current, baseline)
    assert result.is_incident is False
