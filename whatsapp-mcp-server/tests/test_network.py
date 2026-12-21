import errno
import json
import socket
from unittest.mock import Mock

import pytest
import requests
import whatsapp
import network


def test_busy_port_is_reserved_without_disturbing_listener():
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1', 0))
        occupied.listen()
        preferred = occupied.getsockname()[1]
        with network.bind_available('127.0.0.1', preferred) as selected:
            assert selected.getsockname()[1] != preferred
            with socket.socket() as competitor:
                with pytest.raises(OSError):
                    competitor.bind(selected.getsockname())
            with socket.create_connection(occupied.getsockname(), timeout=1):
                pass


def test_explicit_free_port_and_automatic_selection():
    with network.bind_available('127.0.0.1', 0) as listener:
        port = listener.getsockname()[1]
        assert 1 <= port <= 65535
    with network.bind_available('127.0.0.1', port) as listener:
        assert listener.getsockname()[1] == port


def test_bind_errors_do_not_mask_permission_denials(monkeypatch):
    sock = Mock()
    sock.bind.side_effect = PermissionError(errno.EACCES, 'Permission denied')
    monkeypatch.setattr(network.socket, 'socket', Mock(return_value=sock))
    with pytest.raises(PermissionError):
        network.bind_available('127.0.0.1', 9999)
    sock.bind.assert_called_once()
    sock.close.assert_called_once()


def test_endpoint_cleanup_preserves_another_instance(tmp_path):
    path = tmp_path / 'endpoint.json'
    network.write_endpoint(path, {'pid': 1})
    network.write_endpoint(path, {'pid': 2})
    network.remove_endpoint(path, {'pid': 1})
    assert json.loads(path.read_text()) == {'pid': 2}
    network.remove_endpoint(path, {'pid': 2})
    assert not path.exists()


@pytest.fixture
def discovery(tmp_path, monkeypatch):
    path = tmp_path / 'bridge.json'
    monkeypatch.setattr(whatsapp, 'WHATSAPP_API_BASE_URL', None)
    monkeypatch.setattr(whatsapp, 'BRIDGE_ENDPOINT_FILE', str(path))
    return path


def test_bridge_discovery_tracks_restart_and_override(discovery, monkeypatch):
    for port in (45678, 45679):
        discovery.write_text(json.dumps({'url': f'http://127.0.0.1:{port}/api', 'pid': 123}))
        assert whatsapp.bridge_api_url() == f'http://127.0.0.1:{port}/api'
    monkeypatch.setattr(whatsapp, 'WHATSAPP_API_BASE_URL', 'http://127.0.0.1:8760/api/')
    assert whatsapp.bridge_api_url() == 'http://127.0.0.1:8760/api'


@pytest.mark.parametrize('content', ['{', '{}', '{"url": 123}', '{"url":"https://example.com/api"}', '{"url":"http://127.0.0.1/api"}'])
def test_invalid_discovery_never_falls_back_to_unrelated_service(discovery, content):
    discovery.write_text(content)
    with pytest.raises(requests.ConnectionError, match='Cannot discover'):
        whatsapp.bridge_api_url()


def test_missing_discovery_gives_startup_instruction(discovery):
    with pytest.raises(requests.ConnectionError, match='Start the updated bridge'):
        whatsapp.bridge_api_url()
