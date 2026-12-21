from pathlib import Path
import json

from packages.bridge import dry_run
from packages.bridge.metrika_source import VisitIndex
from packages.bridge.sources import BitrixSource
from test_sources import FakeReader, settings

NOW = dry_run.timestamp('2026-12-16T10:00:00Z')


def test_pilot(tmp_path, monkeypatch, settings):
    class Clock(dry_run.datetime):
        @classmethod
        def now(cls,tz=None):
            return NOW
    monkeypatch.setattr(dry_run,'datetime',Clock)
    monkeypatch.setattr(dry_run.Settings,'load',lambda path:settings)
    monkeypatch.setattr(dry_run,'read_env',lambda path:{'YANDEX_METRICA_TOKEN':'synthetic'})
    class CRM(BitrixSource):
        def __init__(self,settings):
            super().__init__(settings,reader=FakeReader())
            self.reader.deals[0]["DATE_CREATE"]="2026-12-12T10:01:00Z"
    class Metrika:
        attempts=0
        exports=[]
        def __init__(self,settings,token,**kwargs):self.settings=settings
        def validate(self):return {'123':{'available':True},'456':{'available':True}}
        def visits(self,first,last):
            index=VisitIndex(self.settings);index.complete=True
            index.add('123','1','1234567890123456789',dry_run.timestamp('2026-12-12T09:00:00Z'))
            index.coverage={'123':{'from':first,'to':last,'rows_read':1}}
            return index
    monkeypatch.setattr(dry_run,'BitrixSource',CRM)
    monkeypatch.setattr(dry_run,'MetrikaSource',Metrika)
    code=dry_run.main(['--acc005-3','--config',str(tmp_path/'config.env'),
        '--directory',str(tmp_path/'journals'),'--reports',str(tmp_path/'reports'),
        '--cjm-root',str(tmp_path/'cjm'),'--date-from','2026-12-01',
        '--date-to','2026-12-14','--visits-from','2026-10-20'])
    assert code==0
    output=next((tmp_path/'reports').iterdir())
    assert len(list(output.iterdir()))==15
    summary=json.loads((output/'10-journal-summary.json').read_text())
    assert summary['live']['events']==0
    assert summary['live']['runs']==2
    assert summary['live']['checkpoint']==NOW.isoformat()
    assert summary['sent']==0
    text='\n'.join(p.read_text(encoding='utf-8-sig') for p in output.iterdir())
    assert '1234567890123456789' not in text
    result=json.loads((output/'15-qualification.json').read_text())
    assert result['historical']['commercial']==1
    assert result['historical']['level3']==0
    quality = (output/'12-data-quality.md').read_text(encoding='utf-8')
    assert 'вычисляются' in quality
    assert 'Все пять бизнес-признаков' not in quality
    assert 'sender_exclusive и never_sent остаются UNKNOWN' in quality
    assert 'могут пересекаться' in (output/'13-final-report.md').read_text(encoding='utf-8')


import pytest
from packages.bridge.qualification import reviews, qualify


@pytest.mark.parametrize('need,origin,visible,basis,expected', [
    ('NEW','MIK_AD',True,'CRM','TRANSFER_ORIGIN_UNPROVEN'),
    ('ATTACHED','MIK_AD',True,'CRM','ATTACHED'),
    ('CONFLICT','MIK_AD',True,'BOTH','CONFLICT'),
    ('NEW','UNKNOWN',True,'BOTH','TRANSFER_ORIGIN_UNPROVEN'),
    ('NEW','MIK_AD',False,'BOTH','HANDOFF_LINK_UNPROVEN'),
    ('NEW','MIK_AD',False,'ROISTAT','HANDOFF_LINK_UNPROVEN'),
    ('NEW','OTHER',False,'BOTH','HANDOFF_LINK_UNPROVEN'),
])
def test_review(settings,tmp_path,need,origin,visible,basis,expected):
    def make():
        return dict(business_evidence={},business='MIKIZOL',confidence='CONFIRMED',
                    history_complete=True,no_reversal=True,status='CONVERTED',entries=1,
                    first='2026-12-12T10:01:00Z',created='2026-12-12T10:00:00Z',
                    request_key='lead:1',sender_exclusive=None,never_sent=None)
    deal=dict(ID='11',LEAD_ID='1',CATEGORY_ID='19',DATE_CREATE=make()['first'])
    links={'lead:1':[deal]} if visible else {}
    event=make()
    qualify([event],links,settings,{},NOW)
    row=dict(ref=event['qualification']['ref'],relationship='EXISTING',need=need,
             origin=origin,recipient='TD_VZTM',basis=basis)
    path=tmp_path/'review.jsonl'
    path.write_text(json.dumps(row))
    event=make()
    qualify([event],links,settings,reviews(path),NOW)
    assert event['qualification']['reason']==expected
    assert event['qualification']['revenue']=='UNKNOWN'
    assert event['sender_exclusive'] is event['never_sent'] is None
    if expected in ('NEW_NEED','REVIEWED_HANDOFF'):
        assert event['commercial'] is event['manager_confirmed'] is event['unique_request'] is True
    path.write_text((json.dumps(row)+'\n')*2)
    with pytest.raises(ValueError):
        reviews(path)
    for changes in (dict(entries=2),dict(no_reversal=False),dict(history_complete=False)):
        event=dict(make(),**changes)
        qualify([event],links,settings,{},NOW)
        assert event['qualification']['ref'] is None
    for deals,reason in (([deal,deal],'INVALID_OR_SHARED_LINK'),
                         ([dict(deal,DATE_CREATE='2026-10-01T00:00:00Z')],'EXISTING_DEAL')):
        event=make()
        qualify([event],{'lead:1':deals},settings,{},NOW)
        assert event['qualification']['reason']==reason
