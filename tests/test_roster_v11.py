import csv
import datetime as dt
import tempfile
import unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parents[1]))
from nba_roster_power_v11 import load_index

TZ = dt.timezone(dt.timedelta(hours=8))
COLUMNS=['snapshot_tw','season','team','points_covered_proxy','quality']

class Tests(unittest.TestCase):
    def make_rows(self, folder, now, status='reviewable'):
        fn=Path(folder)/'data'/'shadow'/'team_signals_2027.csv'
        fn.parent.mkdir(parents=True,exist_ok=True)
        with fn.open('w',encoding='utf-8',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=COLUMNS)
            writer.writeheader()
            for i in range(30):
                writer.writerow({'snapshot_tw':now.isoformat(),'season':2027,'team':f'T{i:02d}',
                                 'points_covered_proxy':100+(i-15)*.5,'quality':status})
        return fn
    def test_current_and_caps(self):
        now=dt.datetime(2026,11,30,12,tzinfo=TZ)
        with tempfile.TemporaryDirectory() as d:
            self.make_rows(d, now)
            out,note=load_index(now=now,root=d)
            self.assertEqual(len(out),30)
            self.assertLessEqual(max(map(abs,out.values())),.75)
    def test_stale_fallback(self):
        now=dt.datetime(2026,11,30,12,tzinfo=TZ)
        with tempfile.TemporaryDirectory() as d:
            self.make_rows(d, now-dt.timedelta(days=3))
            out,note=load_index(now=now,root=d)
            self.assertIsNone(out)
    def test_missing_teams_fallback(self):
        now=dt.datetime(2026,11,30,12,tzinfo=TZ)
        with tempfile.TemporaryDirectory() as d:
            f=self.make_rows(d,now)
            lines=f.read_text().splitlines()
            f.write_text('\n'.join(lines[:-2])+'\n')
            self.assertIsNone(load_index(now=now,root=d)[0])
    def test_bad_quality_fallback(self):
        now=dt.datetime(2026,11,30,12,tzinfo=TZ)
        with tempfile.TemporaryDirectory() as d:
            self.make_rows(d,now,status='bad')
            self.assertIsNone(load_index(now=now,root=d)[0])
    def test_future_fallback(self):
        now=dt.datetime(2026,11,30,12,tzinfo=TZ)
        with tempfile.TemporaryDirectory() as d:
            self.make_rows(d,now+dt.timedelta(hours=2))
            self.assertIsNone(load_index(now=now,root=d)[0])
if __name__=='__main__':unittest.main()
