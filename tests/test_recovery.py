"""只读恢复和模拟动作。无真实桥、无桌面输入。"""
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock,patch

from autoplayer import player as pm
from autoplayer.bridge import BridgePaused
from autoplayer.deployment import resolve_layout
from autoplayer.recovery import Window,clear_notice,try_pass
from autoplayer.vision import _round,_pass_dialog
from autoplayer.strategy import _intel,decide_bid
from autoplayer.presets import make_strategy_params


def row(text,x,y):
    return dict(norm=text,conf=.99,cx=x,cy=y)


class Recovery(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)
        self.now=0.
        def advance(t):self.now+=t
        for obj,key,fn in [(pm.time,'monotonic',lambda:self.now),(pm.time,'sleep',advance)]:
            mock=patch.object(obj,key,fn);mock.start();self.addCleanup(mock.stop)
        self.bridge=Mock();self.bridge.to_screen.side_effect=lambda x,y:(317+x,160+y)
        self.bridge.ping.return_value={'ok':True,'rect':pm.HALL_RECT}
        with patch.object(pm,'Bridge',return_value=self.bridge),patch.object(pm,'resolve_layout',return_value=resolve_layout(self.root,frozen=True)),redirect_stdout(io.StringIO()):
            self.p=pm.AutoPlayer(preview_info=False,exit_hall=False)
        self.p.log=Mock()
        self.frame=dict(screen='bidding',round=2,funds=12340000,timer=38,personal_ready=True,pass_button=[2244,1648],range=[100000,200000])
        self.notice=dict(self.frame,notice_present=True,notice_close=[2372,287],round=None)

    def test_config(self):
        self.assertEqual(self.p.layout.error_wait_timeout,15)
        for n in [8,15,30,False,0,-1,'5']:
            (self.root/'config.json').write_text(json.dumps(dict(error_wait_timeout=n)),encoding='utf8')
            if type(n) is int and n>0:
                self.assertEqual(resolve_layout(self.root,frozen=True).error_wait_timeout,n)
            else:
                with self.assertRaises(RuntimeError):resolve_layout(self.root,frozen=True)

    def test_notice_verified_once(self):
        read=Mock(side_effect=[self.notice,self.frame]);latch={}
        result=clear_notice(self.notice,read,self.p.layout,self.bridge,self.p.log,Window(15,'notice'),latch,2)
        self.assertIs(result,self.frame)
        self.bridge.click.assert_called_once_with(2689,447)

    def test_stuck_notice_and_missing_cross(self):
        for point in (None,[0,0],[2372,287]):
            self.now=0.;self.bridge.reset_mock();s=dict(self.notice,notice_close=point)
            self.assertIsNone(clear_notice(s,lambda:s,self.p.layout,self.bridge,self.p.log,Window(15,'notice'),{},2))
            self.assertEqual(self.now,15)
            self.assertEqual(self.bridge.click.call_count,int(point==[2372,287]))

    def test_notice_wrong_turn(self):
        self.assertIsNone(clear_notice(self.notice,lambda:dict(self.frame,round=3),self.p.layout,self.bridge,self.p.log,Window(15,'notice'),{},2))
        self.assertEqual(self.bridge.click.call_count,1)

    def test_external_stop_always_wins(self):
        self.p.stop_flag.touch()
        with self.assertRaises(BridgePaused):
            clear_notice(self.notice,Mock(),self.p.layout,self.bridge,self.p.log,Window(15,'notice'),{},2)
        self.bridge.click.assert_not_called()

    def test_history_title_is_not_current_round(self):
        self.assertIsNone(_round([row('第1回合',1455,706),row('第2回合',1455,996)]))
        self.assertEqual(_round([row('第3回合',1455,310),row('第1回合',1455,706)]),3)

    def test_abandon_exact_dialog_once(self):
        self.p.memory.update(control_round=2,pending_bid=True,choice_verified=2,entry_funds=self.frame['funds'],last_frame=self.frame)
        dialog=dict(screen='pass_dialog',pass_confirm=[1983,1243])
        self.p._read_frame=Mock(side_effect=[self.frame,dialog,dict(self.frame,pass_zero=True,pass_button=None)])
        self.p._window('bad_range');self.now=15
        self.p._abandon('bid_fields_timeout')
        self.assertEqual(self.bridge.click.call_count,2)
        self.assertTrue(self.p.log.call_args.args[1]['pass_verified'])
        self.assertEqual(self.p.memory['skip_round'],2)
        self.assertFalse(try_pass(self.p,2,self.frame))
        self.assertEqual(self.bridge.click.call_count,2)
        self.bridge.type_text.assert_not_called()

    def test_wrong_dialog_or_already_attempted(self):
        self.p.memory.update(control_round=2,pending_bid=True,choice_verified=2,entry_funds=self.frame['funds'])
        self.p._read_frame=Mock(side_effect=[self.frame,dict(screen='choice')])
        self.p.memory['panel_started']=True
        self.assertFalse(try_pass(self.p,2,self.frame));self.bridge.click.assert_not_called()
        self.p.memory['panel_started']=False
        self.assertFalse(try_pass(self.p,2,self.frame));self.assertEqual(self.bridge.click.call_count,1)
        text=[row('放弃出价',1603,451),row('确认',1983,1243),row('取消',1225,1243)]
        self.assertIsNone(_pass_dialog(text+[row('确定退出整局？',1600,820)]))
        self.assertEqual(_pass_dialog(text+[row('是否确认放弃出价？放弃后无法参与本回合竞拍',1600,820)]),[1983,1243])

    def test_unconfirmed_closes_round_without_input(self):
        self.p.memory.update(control_round=2,awaiting_confirmation={'amount':44000,'started_at':0},last_frame=self.frame)
        self.now=15;self.p._abandon('unconfirmed_bid',unconfirmed=True)
        self.assertTrue(self.p.memory['settle_only']);self.bridge.click.assert_not_called()
        self.assertIsNone(self.p.memory.get('awaiting_confirmation'))

    def test_shared_deadline_and_last_safe_frame(self):
        w=self.p._window('bad_round');self.now=14.9
        self.assertIs(self.p._window('bad_range'),w)
        self.p.capture=Mock(return_value=self.frame)
        self.assertEqual(self.p._read_until('retry',lambda s:s['round']==2,'bad_round'),self.frame)
        self.assertNotIn('error_window',self.p.memory)
        self.p._window('bad_round');self.now+=15.01
        with self.assertRaises(pm._SafeStop):self.p._read_until('retry',lambda s:True,'bad_round')

    def test_matching_no_fee_return_does_not_retry(self):
        hall=dict(screen='hall',funds=12000000,hall_start=[2800,1700])
        self.p.capture=Mock(side_effect=[hall,dict(hall,matching=True)]+[hall]*40)
        self.assertEqual(self.p.play_one()['status'],'match_timeout')
        self.bridge.click.assert_called_once_with(*pm.START)
        self.assertFalse(self.p.stop_flag.exists())

    def test_missing_round_never_clicks_choice_then_next_round_recovers(self):
        p=self.p;p.exit_hall=True
        hall=dict(screen='hall',funds=12350000,hall_start=[2800,1700])
        choice=dict(screen='choice',round=None,timer=55,funds=12340000,options=[dict(index=i,title='独立鉴定',text='独立鉴定',click_screen=[870,1467]) for i in (1,2,3)])
        frames=iter([hall]+[choice]*65+[dict(choice,round=2,timer=58),dict(self.frame,timer=53),
                     dict(self.frame,timer=48,ocr=[dict(text='10万',box=[2700,1550,2900,1650])]),
                     dict(screen='settlement',funds=12340000,result=dict(price=1000000,value=1200000,dividend=0)),hall])
        def capture(prefix):
            if prefix in ('bid_open','bid_typed'):
                return dict(screen='bid_panel',panel_amount=0 if prefix=='bid_open' else 100000)
            return next(frames)
        p.capture=capture;p.scan_board=Mock(return_value=None);p._bid=Mock(return_value=(100000,dict(amount=100000,cap=200000)))
        result=p.play_one()
        self.assertEqual(result['status'],'completed_with_skips')
        self.assertEqual(result['skipped_rounds'],[1])
        self.assertEqual(result['bids_confirmed'],1)
        self.assertEqual(self.bridge.type_text.call_count,1)
        self.assertEqual([c.args[1]['round'] for c in p.log.call_args_list if c.args[0]=='choice_requested'],[2])
        self.assertFalse(p.stop_flag.exists())

    def test_no_retype_or_abandon_click_on_unconfirmed_bid(self):
        p=self.p;p.exit_hall=True
        hall=dict(screen='hall',funds=12350000,hall_start=[2800,1700])
        p.memory.update(match_started=True,entered_table=True,control_round=2,bids_attempted=1,
                        last_attempt=100000,entry_funds=self.frame['funds'],awaiting_confirmation=dict(amount=100000,round=2,before_count=2,started_at=0))
        reveal=dict(self.frame,timer=None,ocr=[dict(text='10万',box=[2700,1550,2900,1650])])
        p.capture=Mock(side_effect=[reveal]*66+[dict(screen='settlement',funds=self.frame['funds'],result=dict(price=1000000,value=1200000,dividend=0)),hall])
        res=p.play_one()
        self.assertEqual((res['status'],res['bids_confirmed']),('completed_with_skips',0))
        self.bridge.click.assert_not_called();self.bridge.type_text.assert_not_called()
        self.assertIn('bid_reveal_evidence',[c.args[0] for c in p.log.call_args_list])
        self.assertFalse(p.stop_flag.exists())

    def test_grouped_mean_only_with_unit_and_reachable(self):
        s=dict(ocr=[dict(text=t,conf=.98) for t in ['金色藏品均价：205.31','2竞拍币','4.40万','紫、金、红合计20件']])
        self.assertIn('205,312竞拍币4.40万',_intel(s))
        self.assertIn('205.312',_intel(dict(ocr=[{'text':'金色藏品均价：205.312'}])))
        self.assertIn('999.999',_intel(dict(ocr=[{'text':'金色藏品均价：999.999竞拍币'}])))
        p=make_strategy_params('auto','奇珍之夜','游云');m={}
        s.update(round=1,screen='bidding',venue='奇珍之夜',partner='游云',funds=10000000,range_unknown=True)
        self.assertEqual(decide_bid(s,m,p).amount,1463000)
        decide_bid(dict(s,round=2,ocr=[dict(text='藏品共占175格',conf=.99)]),m,p)
        self.assertEqual(m['_astra_a40']['groups']['金色']['rounds'],[1])
