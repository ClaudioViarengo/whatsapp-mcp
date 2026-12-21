"""Protocol-level tests use the official MCP client, without a WhatsApp account."""
import asyncio
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import jsonschema
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
import pytest

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'integration-test-token'


@pytest.fixture
def bridge_state():
    return {'connected': True, 'logged_in': True, 'posts': []}


@pytest.fixture
def bridge_url(tmp_path, bridge_state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.respond({key: value for key, value in bridge_state.items()
                          if key != 'posts' and (key != 'qr_png_base64' or self.path == '/api/login')})

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            bridge_state['posts'].append(self.path)
            if self.path == '/api/reply':
                assert payload['chat_jid'] == '111@s.whatsapp.net'
                assert payload['message_id'] == 'a1'
            self.respond({'success': True, 'message': 'Sent', 'message_id': 'sent1', 'path': str(tmp_path / 'fixture.ogg')})

        def respond(self, value):
            data = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{server.server_port}/api'
    server.shutdown()
    server.server_close()
    thread.join()


@asynccontextmanager
async def connect(transport, path, bridge, tmp_path):
    env = {**os.environ, 'WHATSAPP_MESSAGES_DB': str(path), 'WHATSAPP_BRIDGE_URL': bridge}
    if transport == 'stdio':
        async with stdio_client(StdioServerParameters(command=sys.executable,
                                args=[str(ROOT / 'main.py')], env=env)) as streams:
            yield streams
        return
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env['WHATSAPP_MCP_TOKEN'] = TOKEN
    with (tmp_path / f'{transport}.log').open('w+') as log:
        process = subprocess.Popen([sys.executable, str(ROOT / 'main.py'), '--transport', transport,
                                    '--port', str(port)], env=env, stdout=log, stderr=log)
        base = f'http://127.0.0.1:{port}'
        try:
            async with httpx.AsyncClient() as client:
                for _ in range(150):
                    if process.poll() is not None:
                        log.seek(0)
                        pytest.fail(log.read())
                    try:
                        response = await client.get(base + '/mcp')
                        assert response.status_code == 401
                        break
                    except httpx.ConnectError:
                        await asyncio.sleep(.05)
                else:
                    pytest.fail('HTTP server did not start')
                response = await client.get(base + '/mcp', headers={'Authorization': 'Bearer wrong'})
                assert response.status_code == 401
                endpoint = '/mcp' if transport == 'streamable-http' else '/sse'
                response = await client.get(base + endpoint, headers={
                    'Authorization': f'Bearer {TOKEN}', 'Host': 'untrusted.example',
                    'Accept': 'text/event-stream'})
                assert response.status_code == 421
            headers = {'Authorization': f'Bearer {TOKEN}'}
            if transport == 'streamable-http':
                async with httpx.AsyncClient(headers=headers, timeout=30) as client:
                    async with streamable_http_client(base + endpoint, http_client=client) as streams:
                        yield streams[:2]
            else:
                async with sse_client(base + endpoint, headers=headers) as streams:
                    yield streams
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


@pytest.mark.parametrize('transport', ['stdio', 'streamable-http', 'sse'])
async def test_mcp_initialize_discover_and_call(transport, message_db, bridge_url, tmp_path):
    media = tmp_path / 'fixture.ogg'
    media.write_bytes(b'fake media for simulated bridge')
    async with connect(transport, message_db, bridge_url, tmp_path) as (read, write):
        async with ClientSession(read, write) as session:
            initialized = await session.initialize()
            assert initialized.serverInfo.name == 'whatsapp'
            tools = {tool.name: tool for tool in (await session.list_tools()).tools}
            assert len(tools) == 17
            calls = {
                'search_contacts': {'query': 'Alice'},
                'list_messages': {'media_type': 'document'},
                'list_chats': {'include_last_message': False},
                'get_chat': {'chat_jid': '111@s.whatsapp.net'},
                'get_direct_chat_by_contact': {'sender_phone_number': '111'},
                'get_contact_chats': {'jid': '111@s.whatsapp.net'},
                'get_last_interaction': {'jid': '111@s.whatsapp.net'},
                'get_message_context': {'message_id': 'a1', 'chat_jid': '111@s.whatsapp.net'},
                'list_pending_replies': {},
                'get_connection_status': {},
                'reply_to_message': {'chat_jid': '111@s.whatsapp.net', 'message_id': 'a1', 'message': 'Thanks'},
                'send_message': {'recipient': '111', 'message': 'Hello'},
                'send_file': {'recipient': '111', 'media_path': str(media)},
                'send_audio_message': {'recipient': '111', 'media_path': str(media)},
                'download_media': {'chat_jid': '111@s.whatsapp.net', 'message_id': 'a1'},
            }
            for name, args in calls.items():
                result = await session.call_tool(name, args)
                assert not result.isError, (name, result)
                assert result.structuredContent is not None, name
                jsonschema.validate(result.structuredContent, tools[name].outputSchema)
                assert result.content and result.content[0].type == 'text'  # Older clients have a fallback.
            for name, args in [('get_chat', {'chat_jid': 'missing'}),
                               ('get_last_interaction', {'jid': 'missing'})]:
                result = await session.call_tool(name, args)
                assert not result.isError
                jsonschema.validate(result.structuredContent, tools[name].outputSchema)
            error = await session.call_tool('list_messages', {'limit': 0})
            assert error.isError
            # The connection still works after a tool error.
            assert not (await session.call_tool('list_pending_replies', {})).isError


def test_remote_http_requires_authentication():
    env = {k: v for k, v in os.environ.items() if k != 'WHATSAPP_MCP_TOKEN'}
    result = subprocess.run([sys.executable, str(ROOT / 'main.py'), '--transport', 'streamable-http',
                             '--host', '0.0.0.0'], env=env, capture_output=True, timeout=15)
    assert result.returncode == 2
    assert b'WHATSAPP_MCP_TOKEN' in result.stderr
    assert result.stdout == b''


@pytest.mark.parametrize('transport', ['stdio', 'streamable-http', 'sse'])
async def test_mcp_login_images_and_recovery(transport, message_db, bridge_url, bridge_state, tmp_path):
    bridge_state.update(connected=False, logged_in=False, state='awaiting_scan', login_required=True,
        qr_expires_at=(datetime.now(timezone.utc) + timedelta(minutes=1)).isoformat(),
        qr_png_base64='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')
    async with connect(transport, message_db, bridge_url, tmp_path) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for name in ('get_login_qr', 'reconnect_whatsapp'):
                result = await session.call_tool(name, {})
                assert not result.isError
                assert result.structuredContent['state'] == 'awaiting_scan'
                assert [item.type for item in result.content] == ['text', 'image']
                assert result.content[1].mimeType == 'image/png'
                assert 'qr_png_base64' not in result.structuredContent
            result = await session.call_tool('send_message', {'recipient': '111', 'message': 'Hello'})
            assert result.isError
            assert result.structuredContent['result']['operation_performed'] is False
            assert result.structuredContent['result']['error_code'] == 'authentication_required'
            assert result.content[1].type == 'image'
            assert '/api/send' not in bridge_state['posts']
            # Cached QR data must disappear after expiry, even without a new bridge response.
            bridge_state['qr_expires_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            result = await session.call_tool('get_login_qr', {})
            assert [item.type for item in result.content] == ['text']
            bridge_state.update(connected=True, logged_in=True, state='connected', login_required=False)
            result = await session.call_tool('get_login_qr', {})
            assert not result.isError and not result.structuredContent['qr_available']
            result = await session.call_tool('send_message', {'recipient': '111', 'message': 'Hello'})
            assert not result.isError and result.structuredContent['result']['success']
            assert bridge_state['posts'].count('/api/send') == 1


@pytest.mark.parametrize('transport', ['streamable-http', 'sse'])
async def test_busy_http_port_publishes_actual_working_endpoint(transport, message_db, bridge_url, tmp_path):
    endpoint_file = tmp_path / 'actual-endpoint.json'
    env = {**os.environ, 'WHATSAPP_MESSAGES_DB': str(message_db), 'WHATSAPP_BRIDGE_URL': bridge_url,
           'WHATSAPP_MCP_TOKEN': TOKEN}
    with socket.socket() as occupied, (tmp_path / 'server.log').open('w+') as log:
        occupied.bind(('127.0.0.1', 0))
        occupied.listen()
        preferred = occupied.getsockname()[1]
        process = subprocess.Popen([sys.executable, str(ROOT / 'main.py'), '--transport', transport,
            '--port', str(preferred), '--endpoint-file', str(endpoint_file)], env=env, stdout=log, stderr=log)
        try:
            for _ in range(150):
                if endpoint_file.exists():
                    break
                if process.poll() is not None:
                    log.seek(0)
                    pytest.fail(log.read())
                await asyncio.sleep(.05)
            else:
                pytest.fail('Endpoint not published')
            endpoint = json.loads(endpoint_file.read_text())
            assert endpoint['port'] != preferred
            assert endpoint['transport'] == transport
            async with httpx.AsyncClient(headers={'Authorization': f'Bearer {TOKEN}'}) as client:
                if transport == 'streamable-http':
                    async with streamable_http_client(endpoint['url'], http_client=client) as (read, write, _):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            assert len((await session.list_tools()).tools) == 17
                else:
                    async with sse_client(endpoint['url'], headers={'Authorization': f'Bearer {TOKEN}'}) as (read, write):
                        async with ClientSession(read, write) as session:
                            await session.initialize()
                            assert len((await session.list_tools()).tools) == 17
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        assert not endpoint_file.exists()
