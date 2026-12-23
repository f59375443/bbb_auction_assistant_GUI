"""使用独立生成的情报卡和假滚轮，绝不调用真实桥。"""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from PIL import Image, ImageDraw
from autoplayer import player as pm
from autoplayer.intel_scroll import displaced,refresh_issue,card_displacement
from autoplayer.presets import make_strategy_params
from autoplayer.strategy import decide_bid,_paired_floor


class CenterTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.now=100.
        def sleep(seconds):self.now+=seconds
        for key,fn in [('monotonic',lambda:self.now),('sleep',sleep)]:
            p=patch.object(pm.time,key,fn);p.start();self.addCleanup(p.stop)
        player=self.p=object.__new__(pm.AutoPlayer)
        player.layout=Mock(error_wait_timeout=15);player.layout.paused_at.return_value=None
        player.memory=dict(pending_bid=True,choice_verified=3,control_round=3,entry_funds=12000000,
                           confirmed_history=[],choice_request={'round':3})
        player.bridge=Mock();player.log=Mock();player.bridge.ping.return_value={'ok':True,'rect':pm.HALL_RECT}
        player.bridge.to_screen.side_effect=lambda x,y:(x+317,y+160)
        def frame(name,shift):
            im=Image.new('L',(3206,1840),200);d=ImageDraw.Draw(im)
            for j in range(12):
                d.rectangle((1160+j*40,450+j*7-shift,1180+j*40,536+j*7-shift),fill=55)
                d.ellipse((1400+j*20,715+j*8-shift,1440+j*20,820+j*8-shift),fill=100)
                d.rectangle((2100+j*60,450,2120+j*60,1000),fill=80)
            f=Path(tmp.name)/(name+'.png');im.save(f,compress_level=1)
            return dict(image=str(f),screen='bidding',funds=12000000,round=None if shift else 3,
                        timer=30,_deadline=130,personal_ready=not shift,pass_button=[2244,1648],
                        range=[383100,486500],run_id='test',venue='奇珍之夜',partner='松雀',
                        ocr=[dict(text='个人情报',box=[1300,406-shift,1510,465-shift],conf=.99)])
        self.before=frame('before',0);self.shift=frame('after',125);self.restored=frame('restored',0)
        self.scan={'scan_complete':True}

    def test_detect_and_restore(self):
        self.assertEqual(card_displacement(self.before,self.shift),125)
        self.assertTrue(displaced(self.before,self.shift,self.p.memory))
        self.p.capture=Mock(side_effect=[self.shift,dict(self.shift,timer=29),dict(self.restored,timer=28)])
        out=self.p._bid_refresh(self.before,self.scan)
        self.assertEqual(out['round'],3)
        self.p.bridge.wheel.assert_called_once_with(1777,1040,120,1)
        self.p.bridge.click.assert_not_called()

    def test_unchanged_after_scroll_never_retries(self):
        self.p.layout.error_wait_timeout=5
        self.p.capture=Mock(return_value=self.shift)
        with self.assertRaisesRegex(pm._SafeStop,'intel_restore_unverified'):
            self.p._bid_refresh(self.before,self.scan)
        self.p._abandon('intel_restore_unverified')
        self.assertEqual(self.p.bridge.wheel.call_count,1)
        self.p.bridge.click.assert_not_called();self.p.bridge.type_text.assert_not_called()

    def test_reject_unsafe_or_changed_frame(self):
        for change in [dict(round=2),dict(funds=500),dict(range=[1,2]),dict(timer=55),dict(_deadline=109),
                       dict(notice_present=True),dict(run_id='another'),dict(screen='bid_panel'),dict(pass_button=None),
                       dict(image=self.before['image']),dict(ocr=[])]:
            self.assertFalse(displaced(self.before,dict(self.shift,**change),self.p.memory),change)
        for change in [dict(control_round=4),dict(choice_verified=None),dict(panel_started=True),dict(submitted_round=3),
                       dict(awaiting_confirmation={'round':3}),dict(pending_bid=False),dict(pass_requested=3)]:
            self.assertFalse(displaced(self.before,self.shift,dict(self.p.memory,**change)),change)

    def test_no_historical_title_even_after_wheel(self):
        self.p.capture=Mock(side_effect=[self.shift,self.shift,dict(self.restored,round=2)])
        with self.assertRaisesRegex(pm._SafeStop,'bid_turn_changed'):
            self.p._bid_refresh(self.before,self.scan)
        self.assertEqual(self.p.bridge.wheel.call_count,1)
        self.p.bridge.click.assert_not_called()

    def test_separate_field_labels_and_no_wheel(self):
        for key in ('timer','round','funds','range'):
            self.assertEqual(refresh_issue(self.before,dict(self.before,**{key:None})),'bid_refresh_missing_'+key)
        self.p.capture=Mock(side_effect=[dict(self.before,round=None),self.restored])
        self.p._bid_refresh(self.before,self.scan)
        self.p.bridge.wheel.assert_not_called()


class PairedFloorTests(unittest.TestCase):
    def frame(self,text,rnd=1,conf=.99):
        a=dict(run_id='sim',venue='奇珍之夜',partner='松雀',screen='bidding',round=rnd,timer=44,funds=12000000,
               image=f'old{rnd}',range=[500000,750000],personal_ready=True,ocr=[dict(text=text,conf=conf)])
        return dict(a,image=f'new{rnd}',timer=32,before_scan=a,visual={'scan_complete':True})

    def test_two_disjoint_shapes_and_coverage(self):
        p=make_strategy_params('auto','奇珍之夜','松雀');m={}
        decide_bid(self.frame('藏品共占141格；3×2藏品均价:164,450竞拍币'),m,p)
        d=decide_bid(self.frame('3×3藏品均价:614,400竞拍币；紫色藏品均价:78,866竞拍币',2),m,p)
        self.assertEqual((d.estimate,d.cap),(3881000,3851000))
        self.assertIn('形状',d.reason)
        self.assertIn('含费预算生效=0',d.reason)

    def test_different_colors_never_added_to_shapes(self):
        st=self.frame('蓝色藏品共17件；紫色藏品均价:66,300竞拍币；金色藏品均价:150,950竞拍币；红色藏品均价:1,100,000竞拍币；2×3藏品均价:47,800竞拍币')
        self.assertEqual(_paired_floor(st,{},1,12000000,'松雀')[0],3281500)

    def test_contradiction_and_missing_authorization(self):
        st=self.frame('3×3藏品均价:614,400竞拍币')
        for override in (dict(notice_present=True),dict(range_open=True),dict(visual={'scan_complete':False}),
                         dict(image='old1'),dict(run_id='other'),dict(ocr=[{'text':'3×3藏品均价:614,400竞拍币','conf':.80}]),
                         dict(ocr=[{'text':'3×3藏品均价:192,000竞拍币','conf':.99}])):
            self.assertEqual(_paired_floor(dict(st,**override),{},1,12000000,'松雀')[0],0)
        for txt in ('3×3藏品均价:614,400竞拍币；藏品共占40格','红色藏品均价:1,100,000竞拍币；最高品质:金色',
                    '3×3藏品均价:614,400竞拍币；3×3藏品共1件'):
            self.assertEqual(_paired_floor(self.frame(txt),{},1,12000000,'松雀')[0],0)

    def test_hard_cap_and_bankroll_preserved(self):
        p=make_strategy_params('auto','奇珍之夜','松雀');p.absolute_cap=1600000
        st=self.frame('3×3藏品均价:614,400竞拍币');self.assertEqual(decide_bid(st,{},p).cap,1600000)
        st['funds']=st['before_scan']['funds']=2000000
        self.assertLessEqual(decide_bid(st,{},p).cap,1400000)
