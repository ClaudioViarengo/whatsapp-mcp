"""MCP-native login images and preflight checks for operations requiring WhatsApp."""
from datetime import datetime, timezone
from functools import wraps
import json

from mcp.types import CallToolResult, ImageContent, TextContent
import requests
import whatsapp


def login_result(status, *, operation_blocked=False):
    status = dict(status)
    png = status.pop('qr_png_base64', None)
    # A cached/network-delayed response must not expose an expired QR.
    if png:
        try:
            expiry = status.get('qr_expires_at')
            expires = datetime.fromisoformat(expiry.replace('Z', '+00:00') if isinstance(expiry, str) else '')
            if expires <= datetime.now(timezone.utc):
                png = None
        except (KeyError, TypeError, ValueError):
            png = None
    if status.get('connected') and status.get('logged_in'):
        png = None
    status['qr_available'] = bool(png)
    if operation_blocked:
        status.update(success=False, operation_performed=False, login_tool='get_login_qr',
                      error_code='authentication_required' if status.get('login_required') else 'whatsapp_not_connected')
    content = [TextContent(type='text', text=json.dumps(status))]
    if png:
        content.append(ImageContent(type='image', mimeType='image/png', data=png))
    return CallToolResult(content=content, structuredContent=status, isError=operation_blocked)


def blocked_result(status):
    result = login_result(status, operation_blocked=True)
    # FastMCP wraps generic Dict return schemas in a `result` property.
    # Preserve the existing send/download tool contract when adding image content.
    result.structuredContent = {'result': result.structuredContent}
    return result


def require_connection(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            status = whatsapp.get_authentication_status()
            if not (status.get('connected') and status.get('logged_in')):
                return blocked_result(whatsapp.get_login_qr())
        except (requests.RequestException, ValueError) as exc:
            return blocked_result({'state': 'bridge_unavailable', 'message':
                'Start the WhatsApp bridge to reconnect or obtain a login QR.',
                'bridge_error': str(exc)})
        return fn(*args, **kwargs)
    return wrapped
