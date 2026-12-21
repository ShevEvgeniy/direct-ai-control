from datetime import datetime, timezone
from unittest.mock import Mock
import pytest
from packages.bridge.scoped import rehearse


def test_scope_and_retry(tmp_path):
    reader = Mock()
    rows = [dict(ID='1', TYPE_ID='1', OWNER_ID='7', STATUS_ID='NEW',
                 CREATED_TIME='2026-12-10T08:00:00Z'),
            dict(ID='2', TYPE_ID='2', OWNER_ID='7', STATUS_ID='CONVERTED',
                 CREATED_TIME='2026-12-10T09:00:00Z')]
    reader.read.return_value = rows, {'pagination_complete': True}
    lead = dict(ID='7', STATUS_ID='CONVERTED', DATE_CREATE=rows[0]['CREATED_TIME'],
                UF_CRM_LEAD_YM_UID='1234567890')
    source = [(lead, {'business_direction':dict(value=v, confidence=c)}) for v,c in
              [('TD_VZTM','CONFIRMED'), ('MIKIZOL','TENTATIVE'), ('UNKNOWN','INSUFFICIENT'),
               ('CONFLICT','CONFLICT'), ('MIKIZOL','CONFIRMED')]]
    review = Mock(return_value=dict(request_key='sample', manager_confirmed=True,
        unique_request=True, commercial=True, sender_exclusive=True, never_sent=True))
    visits = Mock(return_value=[dict(client_id='1234567890', counter='123',
        unambiguous=True, time='2026-12-10T07:59:00Z')])

    def check():
        return rehearse(source, reader, review, visits, complete=True,
            now=datetime(2026,12,11,tzinfo=timezone.utc), db=tmp_path/'journal.db',
            secret=b'z'*32, portal='demo', counter='123', start='2026-12-01T00:00:00Z')

    report = check()
    assert report['counts'] == {'SIMULATED':1}
    assert report['excluded_before_history'] == {'OUT_OF_SCOPE':4}
    assert reader.read.call_count == visits.call_count == review.call_count == 1
    assert check()['counts'] == {'ALREADY_SIMULATED':1}
    visits.return_value *= 2
    assert check()['counts'] == {'REVIEW_VISIT':1}
    rows[0]['OWNER_ID'] = '8'
    with pytest.raises(ValueError):
        check()
    reader.read.return_value = [], {'pagination_complete':False}
    with pytest.raises(ValueError):
        check()
