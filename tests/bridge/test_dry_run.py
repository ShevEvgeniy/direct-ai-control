from pathlib import Path
import json

from packages.bridge import dry_run
from packages.bridge.metrika_source import VisitIndex
from packages.bridge.sources import BitrixSource
from test_sources import FakeReader, settings

NOW = dry_run.timestamp('2026-12-16T10:00:00Z')


def test_full_dry_run_reports_and_same_snapshot_replay(tmp_path, monkeypatch, settings):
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
    code=dry_run.main(['--config',str(tmp_path/'config.env'),
        '--directory',str(tmp_path/'journals'),'--reports',str(tmp_path/'reports'),
        '--cjm-root',str(tmp_path/'cjm'),'--date-from','2026-12-01',
        '--date-to','2026-12-14','--visits-from','2026-10-20'])
    assert code==0
    output=next((tmp_path/'reports').iterdir())
    assert len(list(output.iterdir()))==14
    summary=json.loads((output/'10-journal-summary.json').read_text())
    assert summary['live']['events']==0
    assert summary['live']['runs']==2
    assert summary['live']['checkpoint']==NOW.isoformat()
    assert summary['sent']==0
    text='\n'.join(p.read_text(encoding='utf-8-sig') for p in output.iterdir())
    assert '1234567890123456789' not in text
    assert 'UNKNOWN_MANAGER_CONFIRMED' in text

