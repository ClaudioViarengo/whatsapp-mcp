"""Reserve HTTP ports atomically and publish the bound endpoint after startup."""
import errno
import json
import logging
from pathlib import Path
import socket
import tempfile

logger = logging.getLogger(__name__)


def bind_available(host, preferred_port):
    if not 0 <= preferred_port <= 65535:
        raise ValueError('port must be 0..65535')
    addresses = socket.getaddrinfo(host, preferred_port, type=socket.SOCK_STREAM)
    family, kind, protocol, _, address = addresses[0]

    def bind(port):
        sock = socket.socket(family, kind, protocol)
        try:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind((address[0], port, *address[2:]))
            sock.listen(2048)
            sock.setblocking(False)
            return sock
        except BaseException:
            sock.close()
            raise

    try:
        return bind(preferred_port)
    except OSError as exc:
        if exc.errno != errno.EADDRINUSE or preferred_port == 0:
            raise
        return bind(0)


def write_endpoint(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, prefix='.endpoint-', delete=False) as file:
            temporary = Path(file.name)
            json.dump(value, file)
            file.write('\n')
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def remove_endpoint(path, value):
    try:
        if json.loads(Path(path).read_text()) == value:
            Path(path).unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


class PublishEndpoint:
    """Publish only once the MCP app's own startup has succeeded."""
    def __init__(self, app, path, value):
        self.app, self.path, self.value = app, Path(path), value

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'lifespan':
            await self.app(scope, receive, send)
            return

        async def report(message):
            if message['type'] == 'lifespan.startup.complete':
                write_endpoint(self.path, self.value)
                logger.info('MCP endpoint: %s', self.value['url'])
                logger.info('Endpoint file: %s', self.path)
            if message['type'] == 'lifespan.shutdown.complete':
                remove_endpoint(self.path, self.value)
            await send(message)

        await self.app(scope, receive, report)
