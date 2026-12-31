"""Loopback-only single-user HTTP service. No public deployment without external auth."""
import argparse
import json
import signal
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from .engine import Engine, export_csv
from .lock import InstallationLock

ROOT = Path(__file__).resolve().parents[1]


def make_handler(engine, web_root):
    settings_revision = uuid4().hex

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            # URLs and query strings may include private data; never log them.
            pass

        def trusted(self):
            host = self.headers.get('Host', '')
            allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            origin = self.headers.get('Origin')
            return host in allowed and (origin is None or origin == 'http://' + host)

        def respond(self, status, body, mime='application/json; charset=utf-8', attachment=False):
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            if attachment:
                self.send_header('Content-Disposition', 'attachment; filename="grades.csv"')
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def reply(self, data=None, error=None, status=200):
            result = {'ok': error is None}
            result['data' if error is None else 'error'] = data if error is None else error
            self.respond(status, json.dumps(result, ensure_ascii=False).encode())

        def do_GET(self):
            if not self.trusted():
                self.reply(error='仅允许本机同源访问', status=403)
                return
            route = urlsplit(self.path).path
            if route == '/api/status':
                self.reply(engine.status())
            elif route == '/api/settings':
                with engine.lock:
                    data = {**engine.settings.public(), 'settings_revision': settings_revision}
                self.reply(data)
            elif route == '/api/export':
                self.respond(200, export_csv(engine.status()['grades']), 'text/csv; charset=utf-8', True)
            elif route in ('/', '/index.html', '/app.js', '/style.css'):
                file = Path(web_root) / ('index.html' if route == '/' else route[1:])
                if not file.is_file():
                    self.reply(error='页面文件未安装', status=404)
                    return
                mime = 'text/html' if file.suffix == '.html' else 'text/javascript' if file.suffix == '.js' else 'text/css'
                self.respond(200, file.read_bytes(), mime + '; charset=utf-8')
            else:
                self.reply(error='页面不存在', status=404)

        def do_POST(self):
            nonlocal settings_revision
            if not self.trusted() or self.headers.get('X-Grade-Watch') != '1':
                self.reply(error='仅允许本机同源操作', status=403)
                return
            if self.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                self.reply(error='需要 JSON 请求', status=415)
                return
            try:
                size = int(self.headers.get('Content-Length', '-1'))
                if not 0 <= size <= 32768:
                    self.reply(error='请求过大或缺少长度', status=413)
                    return
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError('请求需为 JSON 对象')
                route = urlsplit(self.path).path
                if route != '/api/settings' and payload:
                    raise ValueError('该操作不接受额外参数')
                if self.server.closing.is_set():
                    self.reply(error='程序正在关闭，操作未开始', status=503)
                    return
                actions = {'/api/check': engine.request_check, '/api/start': engine.start, '/api/stop': engine.stop}
                if route == '/api/settings':
                    with engine.lock:
                        expected = payload.pop('settings_revision', settings_revision)
                        if not isinstance(expected, str):
                            raise ValueError('无效的设置版本')
                        if expected != settings_revision:
                            raise RuntimeError('设置已在另一页面更新，请重新打开设置后再修改。')
                        data = engine.update_settings(payload)
                        settings_revision = uuid4().hex
                        data = {**data, 'settings_revision': settings_revision}
                    self.reply(data)
                elif route in actions:
                    self.reply(actions[route]())
                else:
                    self.reply(error='接口不存在', status=404)
            except (ValueError, UnicodeError):
                self.reply(error='配置或请求格式不正确，请检查填写内容', status=400)
            except RuntimeError as exc:
                self.reply(error=str(exc), status=409)
            except Exception:
                self.reply(error='操作失败，请检查本机数据目录权限', status=500)

    return Handler


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = False

    def __init__(self, *args, **kwargs):
        self.closing = threading.Event()
        super().__init__(*args, **kwargs)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(15)
        return connection, address


def main(argv=None):
    parser = argparse.ArgumentParser(description='个人成绩监控 · 本机单人平台')
    parser.add_argument('--port', type=int, default=8770)
    parser.add_argument('--no-open', action='store_true')
    parser.add_argument('--start', action='store_true', help='启动后自动监控，需先配置来源')
    args = parser.parse_args(argv)
    try:
        installation_lock = InstallationLock(ROOT)
    except RuntimeError:
        parser.exit(1, '同一安装已有进程运行，请关闭旧窗口。\n')
    try:
        engine = Engine(ROOT)
        server = LocalServer(('127.0.0.1', args.port), make_handler(engine, ROOT / 'web'))
    except OSError:
        installation_lock.close()
        parser.exit(1, '端口或本机数据目录不可用，请关闭旧进程或检查权限。\n')
    except Exception:
        installation_lock.close()
        parser.exit(1, '本机配置或状态文件损坏，请备份 data 后检查 JSON 格式。\n')
    url = f'http://127.0.0.1:{server.server_port}'
    print(f'个人成绩监控：{url}\n仅本机访问；关闭此进程会停止监控。', flush=True)
    # Do not acquire engine locks inside a signal handler: a signal can arrive
    # at any point in main-thread startup or shutdown.
    shutdown_requested = False

    def shutdown(*_):
        nonlocal shutdown_requested
        if shutdown_requested:
            return
        shutdown_requested = True
        server.closing.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, shutdown)
    if hasattr(signal, 'SIGTERM'):
        signal.signal(signal.SIGTERM, shutdown)
    try:
        if args.start and not shutdown_requested:
            try:
                engine.start()
            except ValueError:
                print('尚未配置来源，请打开设置完成配置。', flush=True)
        if not args.no_open and not shutdown_requested:
            webbrowser.open(url)
        server.serve_forever(poll_interval=.2)
    finally:
        server.closing.set()
        try:
            server.server_close()  # Join accepted requests before closing the engine.
        finally:
            engine.close()
            installation_lock.close()


if __name__ == '__main__':
    main()
