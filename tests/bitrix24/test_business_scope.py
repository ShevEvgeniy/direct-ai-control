from types import SimpleNamespace as S
from packages.connectors.bitrix24.attribution_qualified import match_candidates, CLIENT


def test_business_scope():
    options = S(business_mapping={})
    good = S(acceptable=True, accepted_values=('123456789',))
    for value, confidence, count in [
        ('MIKIZOL', 'CONFIRMED', 1), ('MIKIZOL', 'TENTATIVE', 0),
        ('TD_VZTM', 'CONFIRMED', 0), ('UNKNOWN', 'INSUFFICIENT', 0),
        ('CONFLICT', 'CONFLICT', 0)
    ]:
        group = {'business_direction': {'value': value, 'confidence': confidence}}
        result = match_candidates(
            [{'ID': '1', 'DATE_CREATE': '2026-11-20T12:00:00+03:00', 'SOURCE_ID': 'WEB'}],
            {CLIENT: [good]}, [group], {'1': {'first_confirmed': 1}}, options)
        assert len(list(result)) == count
