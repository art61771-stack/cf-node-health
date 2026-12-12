import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cf_node_health.cli import _write_json
from cf_node_health.manager import PublicationPayloadError, PublicationUnconfirmed
from cf_node_health.receipt import ConfirmedReceiptError, publish_with_receipt


class PublicationReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / ('publication-' + 'a' * 32 + '.json')
        self.payload = 'vless://private-marker-中文\r\n' * 50
        self.output = io.StringIO()

    def run_publish(self, publish, write=_write_json):
        return publish_with_receipt(self.path, self.payload, publish, write,
                                    lambda message: self.output.write(message + '\n'))

    def receipt(self):
        return json.loads(self.path.read_text())

    def test_evidence_exists_before_post_and_exact_utf8_digest(self):
        def publish():
            receipt = self.receipt()
            self.assertEqual('attempting', receipt['phase'])
            self.assertEqual('unconfirmed', receipt['publication_ack'])
            self.assertEqual(hashlib.sha256(self.payload.encode()).hexdigest(), receipt['payload_sha256'])
            self.assertEqual(len(self.payload.encode()), receipt['payload_bytes'])
            self.assertEqual('a' * 32, receipt['attempt_id'])
        post = Mock(side_effect=publish)
        self.run_publish(post)
        post.assert_called_once()
        self.assertEqual('confirmed', self.receipt()['publication_ack'])
        self.assertNotIn('private-marker', self.path.read_text() + self.output.getvalue())
        self.assertEqual({'schema_version', 'attempt_id', 'created_at', 'updated_at',
                          'payload_sha256', 'payload_bytes', 'nonempty_lines',
                          'publication_ack', 'phase'}, set(self.receipt()))

    def test_first_evidence_write_failure_blocks_post(self):
        post = Mock()
        with self.assertRaises(OSError):
            self.run_publish(post, Mock(side_effect=OSError('private path')))
        post.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_attempting_write_failure_blocks_post(self):
        post = Mock()
        def write(path, value):
            if value['phase'] == 'attempting':
                raise OSError('private path')
            _write_json(path, value)
        with self.assertRaises(OSError):
            self.run_publish(post, write)
        post.assert_not_called()
        self.assertEqual('prepared', self.receipt()['phase'])

    def test_timeout_and_unknown_error_keep_safe_unconfirmed_evidence(self):
        for error in (PublicationUnconfirmed('publication_timeout'), RuntimeError('private-marker')):
            with self.subTest(error=type(error).__name__):
                path = self.path
                if path.exists():
                    path.unlink()
                post = Mock(side_effect=error)
                with self.assertRaises(type(error)):
                    self.run_publish(post)
                post.assert_called_once()
                self.assertEqual('unconfirmed', self.receipt()['publication_ack'])
                self.assertNotIn('private-marker', self.path.read_text() + self.output.getvalue())

    def test_error_code_is_whitelisted(self):
        error = RuntimeError('private-marker')
        error.code = 'private-marker\nsecret-token'
        with self.assertRaises(RuntimeError):
            self.run_publish(Mock(side_effect=error))
        self.assertEqual('publication_unconfirmed', self.receipt()['code'])

    def test_failure_receipt_write_does_not_mask_original_exception(self):
        error = PublicationUnconfirmed('publication_timeout')
        def write(path, value):
            if value['phase'] == 'finished':
                raise OSError('private-marker')
            _write_json(path, value)
        with self.assertRaises(PublicationUnconfirmed) as caught:
            self.run_publish(Mock(side_effect=error), write)
        self.assertIs(error, caught.exception)
        self.assertEqual('attempting', self.receipt()['phase'])
        self.assertEqual('unconfirmed', self.receipt()['publication_ack'])
        self.assertNotIn('private-marker', self.output.getvalue())

    def test_confirmed_receipt_failure_is_not_remote_failure(self):
        def write(path, value):
            if value['publication_ack'] == 'confirmed':
                raise OSError('private-marker')
            _write_json(path, value)
        post = Mock()
        with self.assertRaises(ConfirmedReceiptError):
            self.run_publish(post, write)
        post.assert_called_once()
        self.assertIn('publication_ack=confirmed', self.output.getvalue())
        self.assertEqual('attempting', self.receipt()['phase'])

    def test_existing_receipt_never_overwritten(self):
        self.path.write_text('prior evidence')
        post = Mock()
        with self.assertRaises(FileExistsError):
            self.run_publish(post)
        post.assert_not_called()
        self.assertEqual('prior evidence', self.path.read_text())

    def test_invalid_payload_is_not_sent(self):
        self.payload = 'private-marker'
        post = Mock()
        with self.assertRaises(PublicationPayloadError):
            self.run_publish(post)
        post.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_payload_error_inside_publish_is_not_sent(self):
        with self.assertRaises(PublicationPayloadError):
            self.run_publish(Mock(side_effect=PublicationPayloadError()))
        self.assertEqual('not_sent', self.receipt()['publication_ack'])

    def test_interruption_leaves_conservative_evidence(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_publish(Mock(side_effect=KeyboardInterrupt()))
        self.assertEqual('attempting', self.receipt()['phase'])
        self.assertEqual('unconfirmed', self.receipt()['publication_ack'])
