"""大厅身份确认：使用人工构造的卡片、文字和模拟桥。"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch,call

from autoplayer import series
from autoplayer.deployment import resolve_layout
from autoplayer.identity import aliases,owner_box,lobby_nickname,verify_identity
from autoplayer.lobby import HALL_RECT,partner_menu


def lobby(name='星 ★ 砂',image='a',**overrides):
    state=dict(screen='hall',image=image,hall_balance=1200000,funds=1200000,hall_venue='跳蚤市场',
               hall_fee=5000,hall_partner='松雀',hall_labels={'跳蚤市场':[540,1350]},hall_start=[2797,1706],
               ocr=[dict(text=name,box=[2750,81,2962,149],conf=.99),dict(text='总资金',box=[2750,177,2890,233],conf=.99)])
    state.update(overrides)
    return state


class NicknameTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name);self.layout=resolve_layout(self.root,frozen=True)
        for key,context in [('env',patch.dict(os.environ,{'AUCTION_PLAYER_ALIASES':''})),
                ('resolve',patch.object(series,'resolve_layout',return_value=self.layout)),
                ('bridge_type',patch.object(series,'Bridge')),('player_type',patch.object(series,'AutoPlayer')),
                ('parse',patch.object(series,'parse_state')),('answer',patch('builtins.input',return_value='y')),
                ('sleep',patch.object(series.time,'sleep'))]:
            setattr(self,key,context.start());self.addCleanup(context.stop)
        self.br=self.bridge_type.return_value
        self.br.ping.return_value={'ok':True,'rect':HALL_RECT};self.br.to_screen.side_effect=lambda x,y:(x+317,y+160)
        self.player=self.player_type.return_value
        self.player.memory={'bids_attempted':1,'bids_confirmed':1}
        self.player.play_one.return_value={'status':'completed','hall_funds':1200000}

    def assert_cancelled(self):
        self.player_type.assert_not_called()
        for method in ('click','key','type_text','move','wheel'):
            getattr(self.br,method).assert_not_called()
        self.assertFalse(aliases())

    def test_manual_priority(self):
        os.environ['AUCTION_PLAYER_ALIASES']='示例A|示例B'
        self.parse.return_value=lobby()
        series.run_series(self.layout)
        self.assertEqual(aliases(),{'示例a','示例b'})
        self.answer.assert_not_called();self.assertEqual(self.br.shot.call_count,1)

    def test_accepted_once_per_task_and_memory_only(self):
        self.parse.side_effect=[lobby(),lobby('星★砂','b'),lobby(image='c')]
        def play():
            self.assertEqual(aliases(),{'星★砂'})
            self.assertEqual(os.environ['AUCTION_PLAYER_ALIASES'],'')
            self.assertIsNotNone(owner_box({'ocr':[dict(text='星★ 砂',box=[300,300,520,375],conf=.99)]},minimum=.92))
            with self.assertRaises(RuntimeError):verify_identity(lobby('星☆砂'))
            return dict(status='completed',hall_funds=1200000)
        self.player.play_one.side_effect=play
        self.assertEqual(series.run_series(self.layout,count=2)['completed_games'],2)
        self.answer.assert_called_once();self.assertIn('星 ★ 砂',self.answer.call_args.args[0])
        self.br.click.assert_not_called();self.assertFalse(aliases());self.assertFalse(list(self.root.iterdir()))

    def test_no_default_yes(self):
        self.parse.return_value=lobby();self.answer.side_effect=['','n','maybe',EOFError()]
        for _ in range(4):
            with self.assertRaisesRegex(RuntimeError,'未确认昵称'):series.run_series(self.layout)
        self.assertEqual(self.br.shot.call_count,4);self.assert_cancelled()

    def test_bad_anchor_multiple_candidates_confidence_and_screen(self):
        low=lobby();low['ocr'][0]['conf']=.95
        shifted=lobby();shifted['ocr'][1]['box']=[2500,177,2640,233]
        weak=lobby();weak['ocr'][1]['conf']=.75
        multiple=lobby();multiple['ocr'].append(dict(text='另一候选',box=[2990,80,3170,140],conf=.998))
        for frame in (low,shifted,weak,multiple,lobby(ocr=[]),lobby('123万'),lobby('危险\n内容'),
                      lobby(screen='choice'),lobby(notice_present=True,notice_close=[2372,287]),lobby(matching=True)):
            self.parse.return_value=frame
            with self.assertRaises(RuntimeError):series.run_series(self.layout)
            self.assert_cancelled()
        self.answer.assert_not_called()

    def test_changed_or_reused_capture(self):
        for other in (lobby('其他玩家','b'),lobby(),lobby(image='b',funds=1000000,hall_balance=1000000),lobby(image='b',notice_present=True)):
            self.parse.side_effect=[lobby(),other]
            with self.assertRaises(RuntimeError):series.run_series(self.layout)
            self.assert_cancelled()

    def test_stop_while_confirming(self):
        self.parse.return_value=lobby()
        def pause(_):self.layout.stop.touch();return 'y'
        self.answer.side_effect=pause
        self.assertEqual(series.run_series(self.layout)['status'],'stopped_by_flag')
        self.assertEqual(self.br.shot.call_count,1);self.assert_cancelled()

    def test_only_equipped_partner_never_selects_locked_card(self):
        from PIL import Image
        path=self.root/'sim.png';Image.new('RGB',(3206,1840),'gray').save(path)
        tokens=[dict(norm=t,cx=x,cy=y,conf=.99) for t,x,y in [('竞拍搭档',1600,118),('返回',312,118),('确定',1603,1674),
            ('松雀',332,1400),('掐指一算',332,1160),('游云',2237,1400),('同类项合并',2237,1160),('未解锁',2237,760),
            ('灯',967,1400),('灯下无影',967,1210),('1/5',967,880),('瑟莉姆',1602,1400),('揭示本场价值最高',1602,1200),('锁定',1602,650)]]
        menu=partner_menu(path,tokens);self.assertEqual(set(menu['cards']),{'松雀'})
        menu['equipped']='松雀'
        self.parse.side_effect=[lobby(),lobby(image='b',partner_switch=[3105,692]),menu,lobby(image='c')]
        series.run_series(self.layout)
        self.assertEqual(self.br.click.call_args_list,[call(3422,852),call(629,278)])
        self.assertEqual(self.player_type.call_args.kwargs['partner'],'松雀')
        self.assertEqual(self.player_type.call_args.kwargs['venue'],'跳蚤市场')

    def test_unverified_menu_never_selects(self):
        self.parse.side_effect=[lobby(),lobby(image='b',partner_switch=[3105,692]),dict(screen='partner_menu',equipped=None)]
        with self.assertRaisesRegex(RuntimeError,'无合格搭档'):series.run_series(self.layout)
        self.assertEqual(self.br.click.call_count,1);self.player_type.assert_not_called()
