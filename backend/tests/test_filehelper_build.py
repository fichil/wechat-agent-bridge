import copy
import tempfile
from pathlib import Path
import unittest
from scripts.verify_filehelper_build import receipt_matches, save


class FilehelperReceiptTests(unittest.TestCase):
    def test_media_requires_new_self_archive_and_matching_native_key(self):
        message=dict(type='image',is_self=True,sent_at='2026-11-28T00:00:00+00:00',
                     _ref=dict(local_id=5,server_id='99'),content={})
        evidence=dict(target='filehelper',message_type=3,local_id=5,create_time=1795824000,timestamp_ms=1795824000123)
        self.assertTrue(receipt_matches(message,'image','',evidence,1795824000.5))
        for field,value in [('target','someone_else'),('message_type',47),('local_id',6),
                            ('create_time',1795823999),('timestamp_ms',1795823999999)]:
            changed=dict(evidence,**{field:value})
            with self.subTest(field=field): self.assertFalse(receipt_matches(message,'image','',changed,1795824000))
        for change in ('self','zero_server','old','wrong_kind'):
            altered=copy.deepcopy(message)
            if change=='self': altered['is_self']=False
            elif change=='zero_server': altered['_ref']['server_id']='0'
            elif change=='old': altered['sent_at']='2026-11-27T00:00:00+00:00'
            else: altered['type']='sticker'
            with self.subTest(change=change): self.assertFalse(receipt_matches(altered,'image','',evidence,1795824000))

    def test_text_marker_does_not_match_an_old_or_different_message(self):
        message=dict(type='text',is_self=True,sent_at='2026-11-28T00:00:00+00:00',
                     _ref=dict(local_id=5,server_id='99'),content=dict(text='BRIDGE_TEST_unique'))
        self.assertTrue(receipt_matches(message,'text','BRIDGE_TEST_unique',{},1795824000))
        self.assertFalse(receipt_matches(message,'text','BRIDGE_TEST_other',{},1795824000))
        self.assertFalse(receipt_matches(message,'text','BRIDGE_TEST_unique',{},1795824001))

    def test_uncertain_journal_is_not_overwritten_by_a_new_run(self):
        with tempfile.TemporaryDirectory() as directory:
            report=Path(directory)/'report.json'
            save(report,dict(parts=[dict(kind='text',status='sending')]))
            with self.assertRaises(FileExistsError):
                with report.open('x'): pass
            self.assertIn('sending',report.read_text())
