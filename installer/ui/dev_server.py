"""QA-only local static frontend and transparent proxy; never synthesizes engine results."""
import argparse
import http.client
import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, *_):
        pass  # Never write credential-bearing request details to logs.

    def end_headers(self):
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header('X-Frame-Options','DENY')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        super().end_headers()

    def do_GET(self):
        if self.path.startswith('/v1/') or self.path in ('/healthz','/openapi.json'):
            self.proxy()
        else:
            super().do_GET()

    def do_POST(self):
        if self.path.startswith('/v1/'):
            self.proxy()
        else:
            self.send_error(405)

    def do_DELETE(self):
        if self.path.startswith('/v1/'):
            self.proxy()
        else:
            self.send_error(405)

    def proxy(self):
        length = int(self.headers.get('Content-Length', '0'))
        if length > 2 * 1024 * 1024:
            self.send_error(413)
            return
        body = self.rfile.read(length) if length else None
        connection = http.client.HTTPConnection(self.server.engine.hostname, self.server.engine.port, timeout=90)
        try:
            headers = {name:self.headers[name] for name in ('Content-Type','Origin','Sec-Fetch-Site','X-Pillars-Client','X-Pillars-Session') if name in self.headers}
            connection.request(self.command, self.path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            self.send_response(response.status)
            self.send_header('Content-Type', response.getheader('Content-Type','application/json'))
        except (OSError, http.client.HTTPException):
            data = json.dumps({'error':'安装引擎未连接；请启动真实引擎后重试。'}).encode()
            self.send_response(503)
            self.send_header('Content-Type','application/json')
        finally:
            connection.close()
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=5198)
    parser.add_argument('--engine',default='http://127.0.0.1:17900')
    options = parser.parse_args()
    engine = urlsplit(options.engine)
    if engine.scheme != 'http' or engine.hostname not in ('127.0.0.1','localhost') or not engine.port:
        parser.error('QA proxy requires an explicit loopback HTTP engine port')
    server = ThreadingHTTPServer(('127.0.0.1',options.port),Handler)
    server.engine = engine
    print(f'Local UI: http://127.0.0.1:{options.port}',flush=True)
    server.serve_forever()
