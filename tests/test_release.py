"""发行结构与身份隔离；所有配置和暂停标记均在临时目录。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from autoplayer import dashboard, series
from autoplayer.deployment import BUILD, resolve_layout
from autoplayer.identity import aliases, require_aliases
from autoplayer.player import AutoPlayer
from autoplayer.strategy import STRATEGY_VERSION


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app=Path(tmp.name).resolve()
        self.layout=resolve_layout(self.app,frozen=True)
        env=patch.dict(os.environ,{'AUCTION_PLAYER_ALIASES':''})
        env.start()
        self.addCleanup(env.stop)

    def test_versions_and_local_defaults(self):
        self.assertEqual((BUILD,STRATEGY_VERSION,dashboard.DASHBOARD_VERSION),('A4.5.6','A4.5.4','1.2'))
        for packaged in (True,False):
            layout=resolve_layout(self.app,frozen=packaged)
            self.assertEqual(layout.runtime,self.app/'runtime')
            self.assertEqual(layout.control,self.app)
            self.assertEqual(layout.stop,self.app/'STOP')
            self.assertEqual(layout.error_wait_timeout,15)

    def test_paused_no_alias_no_bridge(self):
        self.layout.stop.touch()
        with patch.object(series,'resolve_layout',return_value=self.layout),patch.object(series,'Bridge') as client:
            self.assertEqual(series.run_series(self.layout)['status'],'stopped_by_flag')
            client.assert_not_called()

    def test_alias_exact_and_ambiguous(self):
        os.environ['AUCTION_PLAYER_ALIASES']=' Demo User | 测试甲 | '
        self.assertEqual(aliases(),{'demouser','测试甲'})
        frame=dict(ocr=[dict(text='DemoUser',box=[300,290,550,350],conf=.99),
                        dict(text='12.3万',box=[300,440,460,480],conf=.99)])
        self.assertEqual(AutoPlayer._receipt_owner(frame),('demouser',290))
        self.assertEqual(AutoPlayer._our_amount_values(frame)[0],[123000])
        frame['ocr'].append(dict(text='测试甲',box=[300,580,500,650],conf=.99))
        self.assertIsNone(AutoPlayer._receipt_owner(frame))
        self.assertEqual(AutoPlayer._our_amount_values(frame)[0],[])
        os.environ['AUCTION_PLAYER_ALIASES']='demo'
        self.assertIsNone(AutoPlayer._receipt_owner(frame))

    def test_blank_alias_is_not_identity(self):
        os.environ['AUCTION_PLAYER_ALIASES']=' |   | '
        with self.assertRaises(RuntimeError):
            require_aliases()

    def test_no_parent_or_absolute_runtime(self):
        for raw in ('../outside',str(self.app.parent/'external'),None):
            (self.app/'config.json').write_text(json.dumps(dict(runtime_dir=raw)),encoding='utf8')
            with self.assertRaises(RuntimeError):
                resolve_layout(self.app,frozen=True)

    def test_dashboard_rejects_external_logs_and_host(self):
        args=SimpleNamespace(config=None,runs=None,stop=None,host='127.0.0.1')
        with patch.object(dashboard.sys,'frozen',True,create=True),patch.object(dashboard.sys,'executable',str(self.app/'view.exe')):
            self.assertEqual(dashboard._config_paths(args),(self.app/'runs',[self.app/'STOP']))
            args.host='0.0.0.0'
            with self.assertRaises(ValueError):dashboard._config_paths(args)
            args.host='127.0.0.1'
            args.runs='other'
            with self.assertRaises(ValueError):dashboard._config_paths(args)

    def test_empty_paused_status(self):
        self.layout.stop.write_text('首次启动暂停',encoding='utf8')
        status=dashboard.collect_status(self.app/'runs',[self.layout.stop])
        self.assertEqual(status['current_mode'],'paused')
        self.assertIsNone(status['last_run_status'])
        self.assertEqual(status['rounds'],[])
        self.assertFalse((self.app/'runs').exists())
