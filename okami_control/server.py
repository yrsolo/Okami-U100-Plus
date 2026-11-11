"""Loopback-only desktop UI. Mutation requests require same-origin and token."""
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from pathlib import Path
import secrets
from .modules import ModuleDirectory

STATIC = Path(__file__).resolve().parent / 'static'


def create_server(controller, port=8876, deep_port=8877):
    token = secrets.token_urlsafe(32)
    modules = ModuleDirectory(deep_port)

    class Handler(BaseHTTPRequestHandler):
        def valid_host(self):
            return self.headers.get('Host') in ('127.0.0.1:' + str(self.server.server_port),
                                                'localhost:' + str(self.server.server_port))

        def send(self, code, body, kind='application/json; charset=utf-8'):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src 'self' " + modules.deep_origin + "; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            if not self.valid_host():
                self.send(403, {'error': 'Недопустимый адрес приложения'})
                return
            if self.path == '/api/session':
                self.send(200, {'token': token, 'version': '0.2.0'})
            elif self.path in ('/api/state', '/api/v1/device/state'):
                self.send(200, controller.snapshot())
            elif self.path in ('/api/map', '/api/v1/device/map'):
                self.send(200, controller.maps.snapshot(include_cells=True))
            elif self.path == '/api/v1/modules':
                self.send(200, modules.snapshot())
            elif self.path == '/api/history':
                self.send(200, {'runs':controller.history.list(),'error':controller.history.error})
            elif re.fullmatch(r'/api/history/[0-9a-f]{24}',self.path):
                try:
                    self.send(200,controller.history.get(self.path.rsplit('/',1)[1]))
                except KeyError:
                    self.send(404,{'error':'Запись истории не найдена'})
                except (ValueError,OSError):
                    self.send(503,{'error':'Не удалось прочитать историю'})
            elif self.path == '/favicon.ico':
                self.send(204, b'')
            else:
                assets = {'/': ('index.html', 'text/html; charset=utf-8'),
                          '/app.css': ('app.css', 'text/css; charset=utf-8'),
                          '/tabs.css': ('tabs.css', 'text/css; charset=utf-8'),
                          '/app.js': ('app.js', 'text/javascript; charset=utf-8')}
                if self.path not in assets:
                    self.send(404, {'error': 'Страница не найдена'})
                    return
                name, kind = assets[self.path]
                self.send(200, (STATIC / name).read_bytes(), kind)

        def do_POST(self):
            expected = 'http://' + self.headers.get('Host', '')
            supplied = self.headers.get('X-Okami-Token', '')
            if not self.valid_host() or self.headers.get('Origin') != expected or not hmac.compare_digest(supplied, token):
                self.send(403, {'error': 'Запрос должен исходить из интерфейса приложения'})
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 2048 or self.headers.get('Content-Type') != 'application/json':
                    raise ValueError('Некорректный запрос')
                value = json.loads(self.rfile.read(length))
                if not isinstance(value, dict):
                    raise ValueError('Ожидался объект запроса')
                if self.path == '/api/connect' and not value:
                    controller.connect()
                    result = {'accepted': True}
                elif self.path == '/api/disconnect' and not value:
                    controller.disconnect()
                    result = {'accepted': True}
                elif self.path == '/api/command' and set(value) in ({'action', 'request_id'}, {'action', 'request_id', 'parameters'}):
                    result = controller.command(value['action'], value['request_id'], value.get('parameters'))
                else:
                    self.send(404, {'error': 'Неизвестное действие'})
                    return
                self.send(202, result)
            except (ValueError, TypeError, KeyError) as error:
                self.send(400, {'error': str(error)})
            except Exception:
                self.send(503, {'error': 'Сервис временно недоступен'})

        def log_message(self, *unused):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server
