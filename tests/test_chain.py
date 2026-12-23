"""只用合成情报及模拟时间，不访问实机和个人资料。"""
import unittest
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import Mock, patch
from autoplayer.player import AutoPlayer, _SafeStop
from autoplayer.presets import make_strategy_params,active_params
from autoplayer.strategy import decide_bid, _remembered_intel


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.p=make_strategy_params('auto','奇珍之夜','游云')
        self.a=dict(run_id='first',venue='奇珍之夜',funds=12000000,screen='bidding',partner='游云',
                    range=None,range_unknown=True,round=1,ocr=[{'text':'金色藏品均价:150,060；最高品质:红色；紫、金、红藏品合计27件','conf':.99}])
        self.b=dict(self.a,round=2,ocr=[{'text':'紫色藏品均价:82,170；藏品共占175格；金色藏品均价:150,060','conf':.98}])
        self.m={}
        decide_bid(self.a,self.m,self.p)

    def test_trio_scrolled_away(self):
        p=active_params(self.p,self.b,self.m,'奇珍之夜','游云')
        d=decide_bid(self.b,self.m,p)
        self.assertIn('trio=27',d.reason)
        self.assertIn('user_floor=0',d.reason)
        self.assertEqual(d.estimate,2593700)
        self.assertEqual(self.m['_astra_a40']['cells'],175)

    def test_choice_requires_same_run(self):
        st = dict(self.b,intel_memory=self.m['_astra_a40'],screen='choice')
        self.assertIn('三色合计:27件', _remembered_intel(st,'游云'))
        self.assertEqual(_remembered_intel(dict(st, run_id='other'),'游云'),'')
        self.assertEqual(_remembered_intel(st,'松雀'),'')

    def test_cannot_borrow_across_run_or_conflict(self):
        for change in [dict(run_id='other'),dict(round=4),dict(funds=11000000),dict(ocr=[]),
                       dict(ocr=[dict(text='紫、金、红藏品合计28件；最高品质:红色',conf=.99)])]:
            with self.assertRaises(ValueError):
                decide_bid(dict(self.b,**change),self.m,self.p)
            self.assertEqual(self.m['_astra_a40']['trio'],27)

    def test_expired_authorization_never_scans(self):
        p=Mock()
        p.memory={'pending_bid':True,'pending_since':100,'control_round':2}
        p._remaining.side_effect=lambda state:state['timer']
        with patch('autoplayer.player.time.monotonic',return_value=101):
            for screen in ('choice','bidding'):
                with self.assertRaisesRegex(_SafeStop,'pending_round_advanced'):
                    AutoPlayer._guard_pending(p,dict(screen=screen,round=3,timer=58))
            with self.assertRaisesRegex(_SafeStop,'bid_fields_timeout'):
                AutoPlayer._guard_pending(p,dict(screen='bidding',round=2,timer=0))
        from autoplayer.recovery import Window
        with patch('autoplayer.player.time.monotonic',return_value=100):
            p.memory['error_window']=Window(15,'bid_fields_timeout')
        with patch('autoplayer.player.time.monotonic',return_value=115):
            with self.assertRaisesRegex(_SafeStop,'bid_fields_timeout'):
                AutoPlayer._guard_pending(p,dict(screen='bidding',round=2,timer=None))
        p.scan_board.assert_not_called()

    def test_stop_only_on_abnormal_started_game(self):
        with TemporaryDirectory() as tmp:
            p=Mock();p.layout.paused_at.return_value=None;p.stop_flag=Path(tmp)/'STOP'
            p.memory={'match_started':True,'pending_bid':True,'pending_since':100}
            p._drive.return_value={'status':'stopped_pending_round_advanced'}
            AutoPlayer.play_one(p)
            self.assertTrue(p.stop_flag.exists())
            self.assertFalse(p.memory['pending_bid'])
            self.assertNotIn('pending_since',p.memory)
            p.stop_flag.write_text('保留用户暂停',encoding='utf8')
            AutoPlayer.play_one(p)
            self.assertEqual(p.stop_flag.read_text(encoding='utf8'),'保留用户暂停')
