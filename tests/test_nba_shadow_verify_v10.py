import importlib.util
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('shadow_v10',ROOT/'nba_shadow_verify_v10.py')
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


def pick(game='123', kind='讓分', official='Boston Celtics -5.5', shadow='主隊',status='推薦', level='主推'):
    return {
      '球季':'2027', '預測目標日期':'2026-12-01', 'game_id':game, '台灣開賽時間':'2026-12-01T08:00:00+08:00',
      '影子建立時間台灣':'2026-11-30T16:00:00+08:00','球員快照時間台灣':'2026-11-30T15:00:00+08:00',
      '正式預測建立時間台灣':'2026-11-30T14:30:00+08:00', '推薦等級':level,
      '推薦類型':kind,'客隊':'New York Knicks','主隊':'Boston Celtics','客隊縮寫':'NYK','主隊縮寫':'BOS',
      '正式推薦狀態':status,'正式推薦內容':official,'影子候選方向':shadow,
      '主隊讓分盤':'-5.5','大小分盤':'221.5', '正式主隊預測分差':'9','影子主隊預測分差':'6',
      '正式預測總分':'225','影子預測總分':'222','實驗版本':'unvalidated'
    }

def score(game='123', h=110,a=100, done=True):
    return {'game_id':game,'completed':'True' if done else 'False','status':'Final' if done else 'In Progress',
            'home_score':str(h),'away_score':str(a),'主隊縮寫':'BOS','客隊縮寫':'NY'}

class VerifyTests(unittest.TestCase):
    def test_spread_home_and_shadow_away(self):
        r=v.evaluate([pick(shadow='客隊')],[score()])[0]
        self.assertEqual(r['正式原候選結果'],'過')
        self.assertEqual(r['影子候選結果'],'沒過')
        self.assertEqual(r['正式主隊分差絕對誤差'],'1.00')
        self.assertEqual(r['影子主隊分差絕對誤差'],'4.00')
        summ=v.make_summary([r])
        self.assertEqual(summ['正式推薦_Top3_原版']['命中'],1)
        self.assertEqual(summ['正式推薦_Top3_影子']['失敗'],1)
        self.assertEqual(summ['同樣本不同方向筆數'],1)
    def test_spread_push(self):
        p=pick();p['主隊讓分盤']='-10';r=v.evaluate([p],[score()])[0]
        self.assertEqual(r['正式原候選結果'],'走水')
        self.assertEqual(r['影子候選結果'],'走水')
        self.assertEqual(v.wins([r],'正式原候選結果')['有效筆數'],0)
    def test_totals_over_and_under(self):
        p=pick(kind='大小分',official='大分 221.5',shadow='小分')
        r=v.evaluate([p],[score(h=125,a=105)])[0]
        self.assertEqual(r['正式原候選結果'],'過')
        self.assertEqual(r['影子候選結果'],'沒過')
    def test_pending_not_graded(self):
        r=v.evaluate([pick()],[score(done=False)])[0]
        self.assertEqual(r['比賽驗證狀態'],'尚未取得最終比分')
        self.assertEqual(v.make_summary([r])['已取得Final且隊伍相符'],0)
    def test_team_mismatch_blocks(self):
        x=score();x['主隊縮寫']='SAS'
        r=v.evaluate([pick()],[x])[0]
        self.assertEqual(r['比賽驗證狀態'],'比分隊伍不符')
        self.assertNotIn('正式原候選結果',r)
    def test_reject_after_tip(self):
        p=pick();p['影子建立時間台灣']='2026-12-01T08:00:01+08:00'
        with self.assertRaisesRegex(ValueError,'非賽前'):
            v.evaluate([p],[score()])
    def test_reject_duplicated_forward(self):
        with self.assertRaisesRegex(ValueError,'重複'):
            v.evaluate([pick(),pick()],[score()])
    def test_conflicting_final_scores(self):
        with self.assertRaisesRegex(ValueError,'衝突'):
            v.evaluate([pick()],[score(),score(h=111)])
    def test_official_recommended_separate_from_not_recommended(self):
        r=v.evaluate([pick(),pick(game='124',kind='大小分',official='大分 221.5',shadow='大分',status='不推薦')],
                     [score(),score(game='124',h=109,a=103)])
        s=v.make_summary(r)
        self.assertEqual(s['正式推薦_Top3_原版']['有效筆數'],1)
        self.assertEqual(s['不推薦候選_原版_另計']['有效筆數'],1)
        self.assertEqual(s['不推薦候選_原版_另計']['失敗'],1)
        self.assertEqual(s['獨立賽事數'],2)
    def test_multiple_picks_same_game_do_not_inflate_mae(self):
        p1=pick()
        p2=pick(kind='大小分',official='大分 221.5',shadow='大分',level='副推 1')
        r=v.evaluate([p1,p2],[score()])
        self.assertEqual(v.make_summary(r)['獨立賽事數'],1)
        self.assertEqual(v.make_summary(r)['正式推薦_Top3_原版']['有效筆數'],2)
    def test_no_forward_still_empty_summary(self):
        table,js,summary=v.output_bytes([])
        self.assertEqual(summary['影子賽前紀錄總筆數'],0)
        self.assertIn('主隊讓分盤',table.decode('utf8'))
        self.assertIn('2027',js.decode('utf8'))

if __name__=='__main__':
    unittest.main()
