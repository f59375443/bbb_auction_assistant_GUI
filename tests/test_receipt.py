"""合成揭价布局；不依赖真实昵称、截图、控制器或运行记录。"""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock
from PIL import Image,ImageDraw
from autoplayer.receipt import prepare_receipt,rapid_receipt
from autoplayer.player import AutoPlayer


def item(text,x,y,w=128,h=76,conf=.99):
    return dict(text=text,box=[x,y,x+w,y+h],conf=conf)


class ReceiptTests(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.png=Path(tmp.name)/'reveal.png'
        im=Image.new('RGB',(3206,1840),'white');draw=ImageDraw.Draw(im)
        draw.line((372,427,430,485),fill=(219,155,104),width=20)
        draw.rectangle((350,491,408,506),fill=(219,155,104));im.save(self.png,compress_level=1)
        self.owner=('测试用户',289)
        self.before=dict(screen='bidding',timer=43,round=5,run_id='demo',funds=12000000,image='before',
                         ocr=[item('出价中',721,287),item('600万',590,441,h=49),item('600万',726,443,h=49),item('出价',2805,1610)])
        self.typed=dict(self.before,image='typed',screen='bid_panel',panel_amount=6000000,panel_check='upper+short')
        self.after=dict(self.before,image=str(self.png),timer=None,ocr=[item('600万',451,417),item('600万',2792,1615)])
        self.wait=dict(round=5,amount=6000000,before_count=2,
                       pre_receipt=prepare_receipt(self.before,self.typed,6000000,5,self.owner))
        self.p=object.__new__(AutoPlayer);self.p.layout=SimpleNamespace(error_wait_timeout=15)
        self.p._receipt_owner=Mock(return_value=self.owner);self.p.bridge=Mock()

    def test_equal_count_new_positions(self):
        self.assertEqual(self.p._receipt_source(self.wait,self.after,2,[6000000]*2,2.7),'button_and_reveal')
        self.assertFalse(self.p.bridge.mock_calls)

    def test_no_inference_from_history_or_single_source(self):
        for tokens in ([item('600万',451,417)], [item('600万',2792,1615)],
                       [item('600万',451,417),item('出价',2805,1610)],
                       [item('600万',451,417),item('599万',2792,1615)],
                       [item('600万',451,417),item('600万',2792,1615,conf=.81)],
                       [item('600万',451,417),item('600万',2792,1615),item('600万',725,443)],
                       [item('600万',451,417,h=44),item('600万',2792,1615)]):
            frame=dict(self.after,ocr=tokens)
            self.assertIsNone(self.p._receipt_source(self.wait,frame,len(tokens),[6000000]*len(tokens),2))

    def test_foreign_stale_or_unverified_panel(self):
        for change in [dict(run_id='other'),dict(funds=1),dict(round=4),dict(notice_present=True),
                       dict(screen='banner'),dict(screen='settlement'),dict(timer=28),dict(image='before')]:
            self.assertFalse(rapid_receipt(self.wait,dict(self.after,**change),self.owner))
        self.assertFalse(rapid_receipt(self.wait,self.after,('对手',289)))
        self.assertFalse(rapid_receipt(self.wait,self.after,('测试用户',580)))
        for change in [dict(panel_amount=5900000),dict(ocr=[]),dict(panel_check='conflict'),dict(run_id='other')]:
            self.assertIsNone(prepare_receipt(self.before,dict(self.typed,**change),6000000,5,self.owner))

    def test_without_hammer_or_after_deadline(self):
        self.assertIsNone(self.p._receipt_source(self.wait,self.after,2,[6000000]*2,15))
        Image.new('RGB',(3206,1840),'white').save(self.png,compress_level=1)
        self.assertFalse(rapid_receipt(self.wait,self.after,self.owner))

    def test_other_receipts_stay_separate(self):
        wait=deepcopy(self.wait);wait['round']=4
        self.assertEqual(self.p._receipt_source(wait,dict(self.after,screen='choice'),3,[6000000]*3,6),'count_increase')
        self.assertIsNone(self.p._receipt_source(wait,dict(self.after,screen='banner'),3,[6000000]*3,6))
        self.assertIsNone(self.p._receipt_source(wait,dict(self.after,screen='choice'),2,[6000000]*2,6))
