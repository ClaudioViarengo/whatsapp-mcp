from unittest.mock import Mock
import requests
import authentication as auth
import whatsapp


def test_bridge_down_never_performs_operation(monkeypatch):
    monkeypatch.setattr(whatsapp, 'get_authentication_status', Mock(side_effect=requests.ConnectionError('offline')))
    send = Mock()
    result = auth.require_connection(send)()
    assert result.isError
    assert result.structuredContent['result']['state'] == 'bridge_unavailable'
    assert result.structuredContent['result']['operation_performed'] is False
    send.assert_not_called()


def test_connected_operation_not_replayed_after_ambiguous_failure(monkeypatch):
    monkeypatch.setattr(whatsapp, 'get_authentication_status', lambda: {'connected': True, 'logged_in': True})
    send = Mock(return_value={'success': False, 'message': 'Timed out waiting for delivery'})
    assert auth.require_connection(send)()['success'] is False
    send.assert_called_once()


def test_missing_or_naive_expiry_does_not_expose_qr():
    for expiry in (None, '2026-01-01T10:00:00'):
        result = auth.login_result({'qr_png_base64': 'sensitive', 'qr_expires_at': expiry})
        assert len(result.content) == 1
        assert not result.structuredContent['qr_available']
        assert 'sensitive' not in result.content[0].text
