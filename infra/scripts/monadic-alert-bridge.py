#!/usr/bin/env python3
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NTFY_URL = os.environ.get('NTFY_URL', 'https://ntfy.sh/replace-me')
HOST = os.environ.get('ALERT_BRIDGE_HOST', '127.0.0.1')
PORT = int(os.environ.get('ALERT_BRIDGE_PORT', '9098'))


def publish(title: str, body: str, priority: str = 'default'):
    req = urllib.request.Request(NTFY_URL, data=body.encode('utf-8'), method='POST')
    req.add_header('Title', title[:100])
    req.add_header('Priority', priority)
    req.add_header('Tags', 'warning')
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw.decode('utf-8', 'replace'))
            alerts = payload.get('alerts', [])
            for alert in alerts:
                labels = alert.get('labels', {})
                annotations = alert.get('annotations', {})
                status = alert.get('status', 'firing').upper()
                name = labels.get('alertname', 'MonadicAlert')
                instance = labels.get('instance', '')
                summary = annotations.get('summary', name)
                description = annotations.get('description', '')
                body = f"{status}: {summary}\nInstance: {instance}\n{description}".strip()
                priority = 'high' if status == 'FIRING' else 'default'
                publish(f"{status}: {name}", body, priority)
            self.send_response(204)
            self.end_headers()
        except Exception as exc:
            self.send_response(500)
            self.end_headers()
            self.wfile.write(str(exc).encode('utf-8', 'replace'))

    def log_message(self, fmt, *args):
        print(fmt % args)


if __name__ == '__main__':
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.serve_forever()
