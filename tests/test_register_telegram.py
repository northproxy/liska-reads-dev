import hashlib
import unittest
from scripts.register_telegram import register


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.sha = hashlib.sha256(b'abc').hexdigest()
        self.track = dict(sizeBytes=3, sha256=self.sha, telegram=dict(
            chatId=None, messageId=None, fileId=None, fileUniqueId=None))
        self.catalog = dict(tracks=[self.track])
        self.post = dict(chat=dict(id=-1001, type='channel'), message_id=5,
                         audio=dict(file_id='f', file_unique_id='u', file_size=3))

    def test_match_and_duplicate(self):
        self.assertTrue(register(self.post, self.catalog, -1001, lambda *_: self.sha))
        self.assertEqual(self.track['telegram'], dict(chatId=-1001, messageId=5, fileId='f', fileUniqueId='u'))
        self.assertFalse(register(self.post, self.catalog, -1001, lambda *_: self.sha))

    def test_wrong_channel(self):
        self.assertFalse(register(self.post, self.catalog, -1002, lambda *_: self.fail('unexpected download')))

    def test_wrong_hash(self):
        self.assertFalse(register(self.post, self.catalog, -1001, lambda *_: 'wrong'))
        self.assertFalse(any(self.track['telegram'].values()))

    def test_document(self):
        self.post['document'] = self.post.pop('audio')
        self.assertTrue(register(self.post, self.catalog, -1001, lambda *_: self.sha))

    def test_wrong_size(self):
        self.post['audio']['file_size'] = 4
        self.assertFalse(register(self.post, self.catalog, -1001, lambda *_: self.fail('unexpected download')))


if __name__ == '__main__':
    unittest.main()
