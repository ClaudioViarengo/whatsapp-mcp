"""Client-neutral MCP launch options; stdout is reserved for the stdio protocol."""
import argparse
import ipaddress
import logging
import os
import secrets
from pathlib import Path
from network import bind_available, PublishEndpoint, remove_endpoint

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.datastructures import Headers
from starlette.responses import JSONResponse


class BearerAuth:
    def __init__(self, app, token):
        self.app, self.token = app, token

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            value = Headers(scope=scope).get('authorization', '')
            scheme, _, credential = value.partition(' ')
            if scheme.lower() != 'bearer' or not secrets.compare_digest(credential.encode(), self.token.encode()):
                await JSONResponse({'error': 'Unauthorized'}, status_code=401,
                                   headers={'WWW-Authenticate': 'Bearer'})(scope, receive, send)
                return
        await self.app(scope, receive, send)


def is_loopback(host):
    if host == 'localhost':
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def run(mcp):
    parser = argparse.ArgumentParser(description='WhatsApp MCP server')
    parser.add_argument('--transport', choices=('stdio', 'streamable-http', 'sse'),
                        default=os.getenv('WHATSAPP_MCP_TRANSPORT', 'stdio'))
    parser.add_argument('--host', default=os.getenv('WHATSAPP_MCP_HOST', '127.0.0.1'))
    parser.add_argument('--port', type=int, default=int(os.getenv('WHATSAPP_MCP_PORT', '8765')),
                        help='Preferred port; falls back to a free port if busy. Use 0 for automatic allocation.')
    parser.add_argument('--endpoint-file', default=os.getenv('WHATSAPP_MCP_ENDPOINT_FILE'),
                        help='Write the actual MCP URL to this JSON file after startup')
    parser.add_argument('--allowed-host', action='append', default=[],
                        help='Additional HTTP Host value (e.g. mcp.example.com or host:port)')
    parser.add_argument('--allowed-origin', action='append', default=[],
                        help='Additional browser Origin (e.g. https://mcp.example.com)')
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)  # stderr by default
    if args.transport == 'stdio':
        mcp.run(transport='stdio')
        return
    if not 0 <= args.port <= 65535:
        parser.error('--port must be 0..65535')
    token = os.getenv('WHATSAPP_MCP_TOKEN')
    if not is_loopback(args.host) and not token:
        parser.error('Non-loopback HTTP requires WHATSAPP_MCP_TOKEN')
    try:
        listener = bind_available(args.host, args.port)
    except OSError as exc:
        parser.error(f'Cannot bind HTTP server: {exc}')
    actual_port = listener.getsockname()[1]
    if actual_port != args.port:
        logging.info('Using available MCP port %s (requested %s)', actual_port, args.port)
    mcp.settings.host, mcp.settings.port = args.host, actual_port
    mcp.settings.transport_security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=['127.0.0.1:*', 'localhost:*', '[::1]:*', *args.allowed_host],
        allowed_origins=['http://127.0.0.1:*', 'http://localhost:*', 'http://[::1]:*', *args.allowed_origin],
    )
    app = mcp.streamable_http_app() if args.transport == 'streamable-http' else mcp.sse_app()
    if token:
        app = BearerAuth(app, token)
    display_host = listener.getsockname()[0]
    if display_host == '0.0.0.0':
        display_host = '127.0.0.1'
    elif display_host == '::':
        display_host = '::1'
    if ':' in display_host:
        display_host = '[' + display_host + ']'
    endpoint = '/mcp' if args.transport == 'streamable-http' else '/sse'
    value = {'url': f'http://{display_host}:{actual_port}{endpoint}', 'port': actual_port,
             'listen_host': args.host, 'transport': args.transport, 'pid': os.getpid()}
    endpoint_file = Path(args.endpoint_file) if args.endpoint_file else (
        Path(__file__).resolve().parent / '.runtime' / f'{args.transport}-{actual_port}.json')
    app = PublishEndpoint(app, endpoint_file, value)
    try:
        server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=actual_port, lifespan='on'))
        server.run(sockets=[listener])
        if not server.started:
            raise SystemExit(1)
    finally:
        listener.close()
        remove_endpoint(endpoint_file, value)
