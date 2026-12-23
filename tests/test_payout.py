"""分红 OCR 与账目核验，不连接游戏。"""
from unittest import TestCase
from autoplayer.vision import _dividend
from autoplayer.player import reconcile_settlement


class PayoutTests(TestCase):
    def parse(self,text):
        return _dividend([dict(norm='分红收益',box=[1412,1485,1621,1545],conf=.99),
                          dict(norm=text,box=[1427,1575,1765,1668],conf=.88)],6060000,5406800)

    def test_grouped_and_small(self):
        for raw in ('+163.300','+163,300','163300'):
            self.assertEqual(self.parse(raw)[:2],(163300,raw))
        self.assertEqual(self.parse('+500')[0],500)
        self.assertIsNone(self.parse('+163.30')[0])
        self.assertIsNone(self.parse('')[0])

    def test_verified_balance(self):
        data=dict(price=6060000,value=5406800,dividend=0)
        out=reconcile_settlement(data,9000000,9163300,'奇珍之夜',2475000)
        self.assertEqual((out['dividend'],out['net_after_fee'],out['dividend_ocr']),(163300,143300,0))
        self.assertEqual(out['account_check'],'corrected_by_balance')
        self.assertEqual(data['dividend'],0)

    def test_unknown_delta_and_winners(self):
        data=dict(price=6060000,value=5406800,dividend=0)
        mismatch=reconcile_settlement(data,9000000,9163200,'奇珍之夜',2475000)
        self.assertIsNone(mismatch['dividend'])
        self.assertEqual(mismatch['account_check'],'review')
        win=reconcile_settlement(data,10000000,9346800,'奇珍之夜',6060000)
        self.assertIsNone(win['dividend'])
        self.assertEqual(win['account_check'],'winner_balance')
