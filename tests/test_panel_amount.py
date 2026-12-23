"""输入光标、缩写精度和保守游云问号报价，纯离线测试。"""
import unittest
from unittest.mock import Mock, patch

from autoplayer.player import AutoPlayer, _SafeStop
from autoplayer.presets import make_strategy_params, active_params
from autoplayer.strategy import decide_bid
from autoplayer.vision import _panel_fields, normalize


def field(text):
    return [{'norm':normalize(text), 'conf':.99}] if text else []


class PanelTests(unittest.TestCase):
    def test_auto_boundaries_and_reset(self):
        p = make_strategy_params('auto','奇珍之夜','游云')
        p.absolute_cap = 1800000
        def select(memory, text='', conf=.98, **kw):
            frame = dict(round=1,ocr=[{'text':text,'conf':conf}],**kw)
            return active_params(p,frame,memory,'奇珍之夜','游云')
        for text in ['藏品共占129格','紫、金、红藏品合计30件','最高品质：红色','红色藏品均价：130,000']:
            self.assertEqual(select({},text).uncertainty_weight,.12)
        self.assertEqual(select({},'藏品共占130格',.72).uncertainty_weight,.12)
        self.assertEqual(select({},visual={'red_3x3':True},range_unknown=True).uncertainty_weight,.12)
        self.assertEqual(select({},'最高品质：金色',visual={'red_3x3':True}).uncertainty_weight,.12)
        for frame in [dict(text='藏品共占130格'), dict(text='紫、金、红藏品合计31件'),
                      dict(visual={'red_3x3':True}),dict(preview_visual={'red_3x3':True})]:
            m = {}
            q = select(m,**frame)
            self.assertEqual(q.uncertainty_weight,.32)
            self.assertEqual(q.absolute_cap,1800000)
            self.assertTrue(m['mode_trigger'])
            self.assertEqual(select(m).uncertainty_weight,.32)
            self.assertEqual(select({}).uncertainty_weight,.12)
        self.assertEqual(p.confirmed_loss_budget,0)

    def test_cursor_and_abbreviated_rows(self):
        for top, short, expected in [('106,000','10.6万',106000), ('936,000','93.6万',936000),
                                     ('1,014,000<','101万',1014000), ('１，０１４，０００＜','１０１万',1014000),
                                     ('3,600|','0.36万',3600), ('36,000','3.60万',36000)]:
            result = _panel_fields(field(top), field(short))
            self.assertEqual(result['panel_amount'], expected)
            self.assertEqual(result['panel_check'], 'upper+short')

    def test_safe_round_keeps_trio_before_switch(self):
        p=make_strategy_params('auto','奇珍之夜','游云')
        m={}
        base=dict(venue='奇珍之夜',partner='游云',screen='bidding',funds=9000000)
        first=dict(base,round=1,range_unknown=True,range=None,
                   ocr=[{'text':'紫、金、红藏品合计9件；红色藏品均价:454,400；金色藏品共2件','conf':.99}])
        d1=decide_bid(first,m,active_params(p,first,m,'奇珍之夜','游云'))
        second=dict(base,round=2,range=[58100,71100],ocr=[{'text':'紫色藏品共6件','conf':.99}])
        d2=decide_bid(second,m,active_params(p,second,m,'奇珍之夜','游云'))
        self.assertEqual(d1.estimate,824400)
        self.assertEqual(d2.cap,794400)
        self.assertFalse(m.get('mode_trigger'))
        self.assertIn('含费预算生效=0',d2.reason)

    def test_invalid_or_conflicting_amounts(self):
        for top, short in [('1,020,000','101万'), ('10,14,000<','101万'), ('1,014,000','100万'),
                           ('100<0','0.10万'), ('','101万'), ('1,014,000','可输入范围:0~2000000'),
                           ('1,014,000<8','101万'), ('1,014,000<<','101万')]:
            self.assertIsNone(_panel_fields(field(top),field(short))['panel_amount'])

    def test_short_can_corroborate_crop_not_replace_it(self):
        with patch('autoplayer.vision._panel_recheck', return_value='1,014,000<'):
            d = _panel_fields([],field('101万'),'fixture.png')
            self.assertEqual(d['panel_amount'],1014000)
            self.assertEqual(d['panel_check'],'upper_crop+short')
            self.assertIsNone(_panel_fields([],field('102万'),'fixture.png')['panel_amount'])

    def test_same_short_but_different_exact_amount_stops(self):
        p = Mock()
        p.capture.return_value = _panel_fields(field('1,013,000'),field('101万'))
        with self.assertRaises(_SafeStop):
            AutoPlayer._verify_panel(p,{},3,1014000)
        self.assertEqual(p.capture.call_count,1)

    @patch('autoplayer.player.time.sleep')
    def test_retry_only_reads(self, _):
        p = Mock()
        p._window.return_value.expired.return_value=False
        p.capture.side_effect = [_panel_fields([],field('101万')),
                                 _panel_fields(field('1,014,000<'),field('101万'))]
        AutoPlayer._verify_panel(p,{},3,1014000)
        self.assertEqual(p.capture.call_count,2)
        self.assertFalse(p.bridge.mock_calls)

    @patch('autoplayer.player.time.sleep')
    def test_retry_is_bounded(self, _):
        p = Mock()
        p._window.return_value.expired.side_effect=[False,False,False,False,False,True]
        p.capture.return_value = _panel_fields([],field('101万'))
        with self.assertRaises(_SafeStop):
            AutoPlayer._verify_panel(p,{},3,1014000)
        self.assertEqual(p.capture.call_count,3)
        self.assertFalse(p.bridge.mock_calls)

    def test_conservative_unknown_range(self):
        s = dict(venue='奇珍之夜',partner='游云',screen='bidding',round=1,range_unknown=True,
                 funds=10000000,range=None,ocr=[{'text':s,'conf':.99} for s in
                     ('红色藏品均价：474,14','0竞拍币','最高品质：红色','紫、金、红藏品合计34','件')])
        p = make_strategy_params('conservative','奇珍之夜','游云')
        self.assertFalse(p.large_red_mode)
        self.assertEqual(p.confirmed_loss_budget,0)
        d = decide_bid(s,{},p)
        self.assertEqual((d.amount,d.cap),(1800000,2500000))
        m = {}
        auto=active_params(make_strategy_params('auto','奇珍之夜','游云'),s,m,'奇珍之夜','游云')
        auto.absolute_cap=2500000
        self.assertEqual(decide_bid(s,m,auto).amount,2500000)
        self.assertIn('34',m['mode_trigger'])
        with self.assertRaises(ValueError):
            decide_bid(dict(s,range_unknown=False),{},p)
