"""合成大厅和假桥，不连接游戏。"""
from unittest import TestCase
from unittest.mock import Mock, patch
from autoplayer import series
from autoplayer.lobby import LABELS,identity,lobby_fields,table_partner
from autoplayer.presets import make_strategy_params,active_params
from autoplayer.strategy import decide_bid, ENTRY_FEES, VENUE_CAPS
from autoplayer.exe_entry import parse_target


def hall(venue='奇珍之夜',partner='游云',funds=12345000):
    items = [dict(norm=n,cx=x,cy=y,conf=.99) for n,(x,y) in LABELS.items()]
    items += [dict(norm=n,cx=x,cy=y,conf=.99) for n,x,y in [
        (partner,2800,692),('入场消耗',2580,1520),(str(ENTRY_FEES[venue]),3000,1510),
        ('开始匹配',2800,1700),(str(funds),2970,285),('灯',100,100)]]
    return dict(screen='hall',**lobby_fields(items))


class LobbyTests(TestCase):
    def test_venue_by_fee_not_first_label(self):
        for venue,cap in VENUE_CAPS.items():
            for name in ('瑟莉姆','松雀','游云','科拉莉','灯'):
                self.assertEqual(identity(hall(venue,name)),(venue,name,12345000))
                p=make_strategy_params('auto',venue,name)
                self.assertEqual(p.absolute_cap,cap)
                self.assertEqual(active_params(p,dict(visual={'red_3x3':True}),{},venue,name).absolute_cap,cap)
        self.assertIsNone(identity(hall(partner='未知')))
        self.assertIsNone(identity(dict(hall(),hall_fee=5000)))
        self.assertIsNone(identity(dict(hall(),hall_start=None)))
        self.assertEqual(table_partner([dict(norm='游云',cx=1410,cy=798,conf=.98)]),'游云')

    def test_caps_are_real(self):
        for venue,cap in VENUE_CAPS.items():
            p=make_strategy_params('auto',venue,'游云')
            st=dict(venue=venue,partner='游云',range=[9100000,9600000],round=5,funds=20000000,screen='bidding')
            self.assertEqual(decide_bid(st,{},p).cap,cap)
        st.update(venue='奇珍之夜',range=None,range_unknown=True,ocr=[dict(conf=.99,text='红色藏品均价:474,140；紫、金、红合计34件；最高品质:红色')])
        p=active_params(make_strategy_params('auto','奇珍之夜','游云'),st,{},'奇珍之夜','游云')
        d=decide_bid(st,{},p)
        self.assertGreater(d.cap,4500000)
        self.assertLessEqual(d.cap,6000000)

    def test_target_formats(self):
        for raw in ('1500万','15000000','15,000,000','1500.0000万'):
            self.assertEqual(parse_target(raw),15000000)
        for raw in ('0','-1','1.1','1,00','3元','2e3','1.12345万'):
            self.assertEqual(parse_target(raw),0)


class SeriesTests(TestCase):
    def setUp(self):
        guard=patch.dict('os.environ',{'AUCTION_PLAYER_ALIASES':'模拟用户'});guard.start();self.addCleanup(guard.stop)
        self.layout=Mock()
        self.layout.paused_at.return_value=None
        for name,value in [('resolve_layout',Mock(return_value=self.layout)),('time',Mock()),
                           ('Bridge',Mock()),('AutoPlayer',Mock()),('read_lobby',Mock(return_value=hall()))]:
            p=patch.object(series,name,value);p.start();self.addCleanup(p.stop)
        self.client=series.Bridge.return_value
        self.client.to_screen.side_effect=lambda x,y:(x+317,y+160)
        self.player=series.AutoPlayer.return_value
        self.player.memory=dict(bids_attempted=1,bids_confirmed=1)
        self.player.play_one.return_value=dict(status='completed',hall_funds=12345000)

    def test_highest_and_confirmation(self):
        series.read_lobby.side_effect=[hall('跳蚤市场'),hall()]
        self.assertEqual(series.run_series(self.layout)['completed_games'],1)
        self.client.click.assert_called_once_with(2287,1150)
        args,kwargs=series.AutoPlayer.call_args
        self.assertEqual(args[0].absolute_cap,6000000)
        self.assertTrue(kwargs['preview_info'])
        self.assertEqual(kwargs['expected_lobby'],('奇珍之夜','游云',12345000))

    def test_switch_can_produce_new_verified_partner(self):
        series.read_lobby.side_effect=[hall('安禾信拍'),hall(partner='松雀')]
        series.run_series(self.layout)
        self.assertEqual(series.AutoPlayer.call_args.kwargs['expected_lobby'],('奇珍之夜','松雀',12345000))

    def test_unapproved_partner_never_starts(self):
        series.read_lobby.return_value=hall(partner='科拉莉')
        with self.assertRaises(RuntimeError):
            series.run_series(self.layout)
        series.AutoPlayer.assert_not_called()

    def test_youyun_is_already_first(self):
        self.assertEqual(series.PREFERENCE,('游云','瑟莉姆','灯','松雀'))
        series.read_lobby.return_value=dict(hall(),partner_switch=[3105,692])
        series.run_series(self.layout)
        self.client.click.assert_not_called()

    def test_unavailable_cards_fall_back_to_verified_lamp(self):
        series.read_lobby.side_effect=[dict(hall(partner='松雀'),partner_switch=[3105,692]),hall(partner='灯')]
        self.client.ping.return_value={'rect':series.HALL_RECT}
        menu=dict(screen='partner_menu',equipped='松雀',cards={'灯':[970,1400],'松雀':[333,1401]},
                  partner_ok=[1603,1674],partner_back=[312,118],highlight='松雀')
        with patch.object(series,'parse_state',side_effect=[menu,dict(menu,highlight='灯')]):
            series.run_series(self.layout)
        self.assertEqual(series.AutoPlayer.call_args.kwargs['partner'],'灯')
        self.assertEqual(self.client.click.call_count,3)

    def test_wrong_highlight_never_confirms(self):
        series.read_lobby.return_value=dict(hall(partner='松雀'),partner_switch=[3105,692])
        self.client.ping.return_value={'rect':series.HALL_RECT}
        menu=dict(screen='partner_menu',equipped='松雀',cards={'游云':[2237,1400]},
                  partner_ok=[1603,1674],partner_back=[312,118],highlight='松雀')
        with patch.object(series,'parse_state',return_value=menu),self.assertRaises(RuntimeError):
            series.run_series(self.layout)
        series.AutoPlayer.assert_not_called()
        self.assertEqual(self.client.click.call_count,2)

    def test_youyun_first_on_all_eligible_cards(self):
        self.client.ping.return_value={'rect':series.HALL_RECT}
        for name in ('松雀','瑟莉姆','灯','科拉莉'):
            series.read_lobby.side_effect=[dict(hall(partner=name),partner_switch=[3105,692]),hall()]
            menu=dict(screen='partner_menu',equipped=name,cards={k:[x,1400] for k,x in zip(('松雀','灯','瑟莉姆','游云'),(333,970,1602,2237))},
                      partner_ok=[1603,1674],partner_back=[312,118],highlight=name)
            with patch.object(series,'parse_state',side_effect=[menu,dict(menu,highlight='游云')]):
                series.run_series(self.layout)
            self.assertEqual(series.AutoPlayer.call_args.kwargs['partner'],'游云')

    def test_safe_partial_can_continue_without_counting_as_clean(self):
        self.player.play_one.side_effect=[dict(status='completed_with_skips',result={'price':950000},hall_screen='hall',hall_funds=12200000),dict(status='completed',hall_funds=12300000)]
        result=series.run_series(self.layout,count=2)
        self.assertEqual((result['completed_games'],result['games_with_skips'],result['settled_games']),(1,1,2))

    def test_unavailable_highest_falls_back(self):
        series.read_lobby.side_effect=[hall('跳蚤市场')]*3+[hall('安禾信拍')]
        series.run_series(self.layout)
        self.assertEqual(self.client.click.call_count,2)
        self.assertEqual(series.AutoPlayer.call_args.kwargs['venue'],'安禾信拍')

    def test_exact_count_and_fresh_players(self):
        result=series.run_series(self.layout,3)
        self.assertEqual(result['completed_games'],3)
        self.assertEqual(series.AutoPlayer.call_count,3)
        self.assertEqual(series.read_lobby.call_count,3)
        self.client.click.assert_not_called()

    def test_already_at_target_no_input(self):
        series.read_lobby.return_value=hall('跳蚤市场')
        result=series.run_series(self.layout,target=12345000)
        self.assertEqual(result['status'],'target_reached')
        self.assertEqual(result['completed_games'],0)
        self.client.click.assert_not_called()
        series.AutoPlayer.assert_not_called()

    def test_target_stops_at_first_settlement(self):
        self.player.play_one.return_value=dict(status='completed',hall_funds=15000000,funds=15000072)
        result=series.run_series(self.layout,target=15000050)
        self.assertEqual(result['status'],'target_reached')
        self.assertEqual(result['completed_games'],1)

    def test_no_continue_after_error_or_missing_receipt(self):
        self.player.memory.update(bids_confirmed=0)
        self.assertEqual(series.run_series(self.layout,5)['status'],'stopped_receipt_missing')
        self.player.play_one.return_value=dict(status='stopped_unconfirmed_bid')
        self.assertEqual(series.run_series(self.layout,5)['status'],'stopped_unconfirmed_bid')
        self.assertEqual(series.AutoPlayer.call_count,2)

    def test_pause_precedes_requests(self):
        self.layout.paused_at.return_value='STOP'
        self.assertEqual(series.run_series(self.layout,3)['status'],'stopped_by_flag')
        series.Bridge.assert_not_called()
