"""Evidence from assertions, attached to the individual pytest report."""
import pytest


@pytest.fixture
def check(request):
    observed = set()

    def verify(result, rules, reason):
        assert result.ready_to_send is False
        assert "S01" in result.rules
        expected = set(rules.split())
        assert expected <= set(result.rules), (expected, result.rules)
        assert reason in result.reasons, result.reasons
        for row in getattr(result, "decisions", ()):
            assert "S01" in row.rules and row.ready_to_send is False
        observed.update(expected | {"S01"})

    yield verify
    assert observed, "missing decision and safety assertion"
    print("ARE_TRACE", request.node.name, ",".join(sorted(observed)))
