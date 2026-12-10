import getpass
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts.telegram_config import KEYS, secret


class TelegramConfigTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / '.env'

    def test_all_four_values_without_prompt(self):
        expected = ['123', 'a' * 32, '123:fixture-token', 'https://t.me/c/123/456']
        self.path.write_text('\n'.join(f'{key}={value}' for key, value in zip(KEYS.values(), expected)), encoding='utf-8-sig')
        with patch('scripts.telegram_config.getpass.getpass') as prompt:
            self.assertEqual([secret(p, root=self.root) for p in KEYS], expected)
            prompt.assert_not_called()

    def test_missing_file_uses_hidden_prompt(self):
        with patch('scripts.telegram_config.getpass.getpass', return_value=' fixture ') as prompt:
            self.assertEqual(secret('Bot token: ', root=self.root), 'fixture')
            prompt.assert_called_once_with('Bot token: ')

    def test_empty_value_uses_hidden_prompt(self):
        self.path.write_text('TELEGRAM_BOT_TOKEN=\n', encoding='utf-8')
        with patch('scripts.telegram_config.getpass.getpass', return_value='fixture'):
            self.assertEqual(secret('Bot token: ', root=self.root), 'fixture')

    def test_no_interpolation_or_environment_mutation(self):
        self.path.write_text('TELEGRAM_BOT_TOKEN=${OTHER}\n', encoding='utf-8')
        with patch.dict(os.environ, {'OTHER': 'unexpected', 'TELEGRAM_BOT_TOKEN': 'other-token'}):
            self.assertEqual(secret('Bot token: ', root=self.root), '${OTHER}')
            self.assertEqual(os.environ['TELEGRAM_BOT_TOKEN'], 'other-token')

    def test_invalid_encoding_is_sanitized(self):
        self.path.write_bytes(b'\xfffixture-token')
        with self.assertRaisesRegex(RuntimeError, 'Cannot read Telegram configuration') as error:
            secret('Bot token: ', root=self.root)
        self.assertNotIn('fixture-token', str(error.exception))

    def test_insecure_prompt_fails_closed(self):
        with patch('scripts.telegram_config.getpass.getpass', side_effect=getpass.GetPassWarning):
            with self.assertRaisesRegex(RuntimeError, 'Secure credential input'):
                secret('Bot token: ', root=self.root)
