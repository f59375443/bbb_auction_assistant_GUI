"""只用合成图、模拟状态和临时目录，禁止连接实际游戏。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from autoplayer import player as pm
from autoplayer.vision import _table_overlay


class IntroTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.player=object.__new__(pm.AutoPlayer)
        self.player.memory={'control_round':0,'pending_bid':False,'awaiting_confirmation':None}
        self.player.log=Mock()
        self.player.layout=Mock(error_wait_timeout=15)
        self.player.bridge=Mock()
        self.addCleanup(self.assert_no_input)
        self.intro=dict(screen='round_intro',round=1,funds=12000000,timer=60,options=[])
        self.preview=dict(self.intro,screen='preview',info_button=[1460,1648])
        self.choice=dict(self.intro,screen='choice',timer=55,options=[{'title':x} for x in ('分类询价','重点辨识','独立鉴定')])

    def assert_no_input(self):
        self.assertFalse(self.player.bridge.mock_calls)

    def test_intro_overrides_background_prompt_and_button(self):
        from PIL import Image,ImageDraw
        path=self.root/'intro.png'
        texts=[dict(norm=t,conf=.99,cx=x,cy=y) for t,x,y in [('竞拍时刻',300,120),('请选择个人情报',1458,1470),('个人情报',1460,1648)]]
        im=Image.new('RGB',(3206,1840),(37,36,32));draw=ImageDraw.Draw(im)
        draw.rectangle((795,485,2400,1410),fill=(239,232,225),outline=(28,171,164),width=19)
        im.save(path)
        self.assertEqual(_table_overlay(texts,path),{'screen':'round_intro'})
        im=Image.new('RGB',(3206,1840),(220,215,200));im.save(path)
        self.assertEqual(_table_overlay(texts,path),{'screen':'preview','info_button':[1460,1648]})

    def test_intro_wait_does_not_authorize_bidding(self):
        p=self.player
        for frame in (self.intro,self.preview,dict(self.intro,screen='unknown'),dict(self.intro,screen='bidding'),
                      dict(self.choice,options=self.choice['options'][:2])):
            self.assertTrue(p._wait_round_intro(frame))
            self.assertFalse(p.memory['pending_bid'])
        self.assertFalse(p._wait_round_intro(self.choice))
        self.assertNotIn('intro_wait',p.memory)
        self.assertEqual(p.memory['control_round'],0)

    def test_stuck_preview_has_frame_and_time_limits(self):
        p=self.player
        with patch.object(pm.time,'monotonic',return_value=2):
            for _ in range(8):
                self.assertTrue(p._wait_round_intro(self.preview))
        with patch.object(pm.time,'monotonic',return_value=17):
            with self.assertRaisesRegex(pm._SafeStop,'round_intro_timeout'):
                p._wait_round_intro(self.preview)

    def test_round_or_balance_change_does_not_resume(self):
        p=self.player
        p._wait_round_intro(self.intro)
        for change in (dict(round=2),dict(funds=1)):
            with self.assertRaisesRegex(pm._SafeStop,'round_intro_changed'):
                p._wait_round_intro(dict(self.choice,**change))
        with self.assertRaisesRegex(pm._SafeStop,'round_intro_timeout'):
            p._wait_round_intro(dict(self.choice,timer=9))

    def test_does_not_bypass_pending_or_receipt_guard(self):
        for k in ('pending_bid','awaiting_confirmation'):
            self.player.memory[k]=True
            with self.assertRaisesRegex(pm._SafeStop,'intro_during_bid'):
                self.player._wait_round_intro(self.preview)
            self.player.memory[k]=False

    def test_main_loop_waits_until_choice(self):
        p=self.player
        p.layout=Mock(error_wait_timeout=15);p.layout.paused_at.return_value=None
        p.partner='游云';p.expected_lobby=None
        p.capture=Mock(side_effect=[self.intro,self.preview,dict(self.intro,screen='bidding'),self.choice])
        p._preview=Mock(side_effect=pm._SafeStop('test_choice_ready'))
        with patch.object(pm.time,'sleep'),patch.object(p.bridge,'ping',return_value={'ok':True}):
            with self.assertRaisesRegex(pm._SafeStop,'test_choice_ready'):
                p._play_one()
        self.assertEqual(p.capture.call_count,4)
        p._preview.assert_called_once_with(self.choice,1)


if __name__=='__main__':
    unittest.main()
