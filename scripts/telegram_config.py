"""Read private Telegram configuration without modifying the environment."""
import getpass
from pathlib import Path
import warnings

ROOT = Path(__file__).resolve().parents[1]
KEYS = {
    'API ID: ': 'TELEGRAM_API_ID',
    'API hash: ': 'TELEGRAM_API_HASH',
    'Bot token: ': 'TELEGRAM_BOT_TOKEN',
    'Private message link: ': 'TELEGRAM_PRIVATE_MESSAGE_LINK',
}


def read_config(root=ROOT):
    path = root / '.env'
    if not path.exists():
        return {}
    try:
        from dotenv import dotenv_values
        if not path.is_file():
            raise ValueError('Expected a regular configuration file')
        return dotenv_values(path, encoding='utf-8-sig', interpolate=False)
    except (OSError, UnicodeError, ImportError, ValueError):
        raise RuntimeError('Cannot read Telegram configuration; check .env and dependencies.') from None


def secret(prompt, *, root=ROOT):
    key = KEYS[prompt]
    value = (read_config(root).get(key) or '').strip()
    if value:
        return value
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt).strip()
        except getpass.GetPassWarning:
            raise RuntimeError('Secure credential input is unavailable') from None
