import sqlite3
import pytest
import whatsapp


@pytest.fixture
def message_db(tmp_path, monkeypatch):
    path = tmp_path / 'messages.db'
    with sqlite3.connect(path) as conn:
        conn.executescript('''
            CREATE TABLE chats (jid TEXT PRIMARY KEY, name TEXT, last_message_time TIMESTAMP);
            CREATE TABLE messages (id TEXT, chat_jid TEXT, sender TEXT, content TEXT,
                timestamp TIMESTAMP, is_from_me BOOLEAN, media_type TEXT, filename TEXT,
                PRIMARY KEY(id, chat_jid));
        ''')
        conn.executemany('INSERT INTO chats VALUES (?, ?, ?)', [
            ('111@s.whatsapp.net', 'Alice', '2025-01-01 10:00:00+00:00'),
            ('222@s.whatsapp.net', 'Bob', '2025-01-01 11:00:00+00:00'),
            ('333@g.us', 'Team', '2025-01-01 12:00:00+00:00'),
            ('444@s.whatsapp.net', 'Empty', None)])
        conn.executemany('INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, ?, ?)', [
            ('a0', '111@s.whatsapp.net', 'me', 'Hello', '2025-01-01 09:00:00+00:00', 1, '', ''),
            ('a1', '111@s.whatsapp.net', '111', 'Please review', '2025-01-01 10:00:00+00:00', 0, 'document', 'quote.pdf'),
            ('b0', '222@s.whatsapp.net', '222', 'Question', '2025-01-01 10:30:00+00:00', 0, '', ''),
            ('b1', '222@s.whatsapp.net', 'me', 'Done', '2025-01-01 11:00:00+00:00', 1, '', ''),
            ('g1', '333@g.us', '111', 'Image', '2025-01-01 12:00:00+00:00', 0, 'image', 'photo.jpg')])
    monkeypatch.setattr(whatsapp, 'MESSAGES_DB_PATH', str(path))
    monkeypatch.setattr(whatsapp, 'WHATSAPP_API_BASE_URL', 'http://127.0.0.1:8080/api')
    return path
