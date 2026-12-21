import sqlite3
from unittest.mock import Mock
import pytest
import requests
import whatsapp as w


def test_pending_candidates_and_cutoff(message_db):
    assert [r['jid'] for r in w.list_pending_replies()] == ['111@s.whatsapp.net']
    assert len(w.list_pending_replies(include_groups=True)) == 2
    assert w.list_pending_replies(before='2025-01-01T10:00:00Z') == []
    assert len(w.list_pending_replies(before='2025-01-01T12:00:00+01:00')) == 1
    assert w.list_pending_replies(page=1) == []
    with sqlite3.connect(message_db) as conn:
        conn.execute("INSERT INTO messages VALUES ('a2','111@s.whatsapp.net','me','Reply','2025-01-01 10:01:00+00:00',1,'','')")
    assert w.list_pending_replies() == []


def test_search_filters_and_structured_context(message_db):
    items = w.list_messages(media_type='document', filename='.pdf', query='review', sender_phone_number='111')
    assert len(items) == 1
    assert items[0]['id'] == 'a1'
    assert items[0]['is_from_me'] is False
    assert items[0]['context']['before'][0]['id'] == 'a0'
    assert w.list_messages(media_type='audio') == []
    assert w.list_messages(after='2025-01-01T13:00:00Z') == []
    assert len(w.list_messages(after='2025-01-01T11:30:00Z', include_context=False)) == 1


def test_context_disambiguation_and_ties(message_db):
    with sqlite3.connect(message_db) as conn:
        conn.execute("INSERT INTO messages VALUES ('a1','333@g.us','111','Copy','2025-01-01 12:00:00+00:00',0,'','')")
        conn.execute("INSERT INTO messages VALUES ('a2','111@s.whatsapp.net','111','Same time','2025-01-01 10:00:00+00:00',0,'','')")
    with pytest.raises(ValueError, match='Ambiguous'):
        w.get_message_context('a1')
    context = w.get_message_context('a1', chat_jid='111@s.whatsapp.net')
    assert context['after'][0]['id'] == 'a2'
    assert context['before'][0]['id'] == 'a0'
    with pytest.raises(ValueError, match='not found'):
        w.get_message_context('a1', chat_jid='222@s.whatsapp.net')


def test_chats_and_contacts(message_db):
    assert len(w.list_chats(include_last_message=False)) == 4
    assert 'last_message' not in w.get_chat('111@s.whatsapp.net', False)
    assert w.get_chat('missing') is None
    assert w.get_direct_chat_by_contact('+111')['name'] == 'Alice'
    assert w.get_direct_chat_by_contact('11') is None
    assert len(w.get_contact_chats('111@s.whatsapp.net')) == 2
    assert w.get_last_interaction('111@s.whatsapp.net')['id'] == 'g1'
    assert w.search_contacts('Alice')[0]['phone_number'] == '111'


@pytest.mark.parametrize('kwargs', [{'limit': 0}, {'limit': 201}, {'page': -1}, {'media_type': 'bad'}, {'after': 'bad'}, {'context_after': 21}])
def test_invalid_search_parameters(message_db, kwargs):
    with pytest.raises(ValueError):
        w.list_messages(**kwargs)


def test_missing_database_does_not_create_file(tmp_path, monkeypatch):
    path = tmp_path / 'absent.db'
    monkeypatch.setattr(w, 'MESSAGES_DB_PATH', str(path))
    with pytest.raises(sqlite3.OperationalError):
        w.list_chats()
    assert not path.exists()


def test_connection_status_separates_bridge_and_history(message_db, monkeypatch):
    monkeypatch.setattr(w.requests, 'get', Mock(side_effect=requests.ConnectionError('offline')))
    status = w.get_connection_status()
    assert status['bridge_reachable'] is False
    assert status['database_available'] is True
    assert status['message_count'] == 5
    response = Mock()
    response.json.return_value = {'connected': True, 'logged_in': True}
    monkeypatch.setattr(w.requests, 'get', Mock(return_value=response))
    assert w.get_connection_status()['connected'] is True


def test_reply_passes_composite_key_and_timeout(monkeypatch):
    monkeypatch.setattr(w, "WHATSAPP_API_BASE_URL", "http://127.0.0.1:8080/api")
    response = Mock()
    response.json.return_value = {'success': True, 'message_id': 'sent'}
    post = Mock(return_value=response)
    monkeypatch.setattr(w.requests, 'post', post)
    assert w.reply_to_message('333@g.us', 'g1', 'Thanks')['message_id'] == 'sent'
    assert post.call_args.kwargs['json']['chat_jid'] == '333@g.us'
    assert post.call_args.kwargs['timeout'] == 30
    with pytest.raises(ValueError):
        w.reply_to_message('333@g.us', 'g1', '  ')
