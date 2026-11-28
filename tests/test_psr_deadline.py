"""HTTP loopback sintético; não consulta modelos ou dados reais."""
import http.server
import json
import threading
import time
import unittest

from psr_model import OllamaClient


class DeadlineTests(unittest.TestCase):
    def test_http_errors_report_status_without_reading_private_error_body(self):
        for status in (401, 404, 408, 429, 500, 502, 503, 504):
            with self.subTest(status=status):
                class Handler(http.server.BaseHTTPRequestHandler):
                    def log_message(self, format, *args): pass
                    def do_POST(self):
                        self.rfile.read(int(self.headers['Content-Length']))
                        self.send_response(status)
                        # A deliberately incomplete, non-JSON error body must
                        # not override the known HTTP status or expose its text.
                        self.send_header('Content-Length', '1000')
                        self.end_headers()
                        self.wfile.write(b'PRIVATE_FIXTURE')
                server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
                server.daemon_threads = True
                thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
                thread.start()
                try:
                    with self.assertRaisesRegex(ValueError, '^local_http_' + str(status) + '$'):
                        OllamaClient(f'http://127.0.0.1:{server.server_port}',
                                     'synthetic', num_ctx=8192, timeout=1).infer([])
                finally:
                    server.shutdown(); server.server_close(); thread.join(timeout=1)

    def test_complete_response_with_closed_connection_is_accepted(self):
        for protocol in ('HTTP/1.0','HTTP/1.1'):
            with self.subTest(protocol=protocol):
                class Handler(http.server.BaseHTTPRequestHandler):
                    protocol_version=protocol
                    def log_message(self,format,*args):pass
                    def do_POST(self):
                        self.rfile.read(int(self.headers['Content-Length']))
                        body=json.dumps({'done':True,'done_reason':'stop','message':{
                            'content':'{"cases":[],"unassigned_event_ids":[]}'}}).encode()
                        self.send_response(200)
                        self.send_header('Content-Length',str(len(body)))
                        self.send_header('Connection','close')
                        self.end_headers()
                        self.wfile.write(body)
                server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
                server.daemon_threads=True
                thread=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
                thread.start()
                try:
                    result=OllamaClient(f'http://127.0.0.1:{server.server_port}','synthetic',num_ctx=8192,timeout=1).infer([])
                    self.assertEqual(result['payload'],{'cases':[],'unassigned_event_ids':[]})
                finally:
                    server.shutdown();server.server_close();thread.join(timeout=1)

    def test_valid_json_in_truncated_http_body_is_rejected(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,format,*args):pass
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                body=json.dumps({'done':True,'done_reason':'stop','message':{
                    'content':'{"cases":[],"unassigned_event_ids":[]}'}}).encode()
                self.send_response(200)
                self.send_header('Content-Length',str(len(body)+1))
                self.end_headers()
                self.wfile.write(body)
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        server.daemon_threads=True
        thread=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
        thread.start()
        try:
            with self.assertRaisesRegex(ValueError, '^incomplete_model_output$'):
                OllamaClient(f'http://127.0.0.1:{server.server_port}','synthetic',num_ctx=8192,timeout=1).infer([])
        finally:
            server.shutdown();server.server_close();thread.join(timeout=1)

    def test_trickled_body_cannot_extend_absolute_inference_deadline(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self,format,*args):pass
            def do_POST(self):
                self.rfile.read(int(self.headers['Content-Length']))
                body=json.dumps({'done':True,'done_reason':'stop','message':{
                    'content':'{"cases":[],"unassigned_event_ids":[]}'}}).encode()
                self.send_response(200)
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                try:
                    for byte in body:
                        self.wfile.write(bytes([byte]));self.wfile.flush()
                        time.sleep(0.01)
                except (BrokenPipeError,ConnectionResetError):pass
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
        server.daemon_threads=True
        thread=threading.Thread(target=lambda:server.serve_forever(poll_interval=0.01),daemon=True)
        thread.start()
        started=time.monotonic()
        try:
            with self.assertRaisesRegex(ValueError, '^local_inference_deadline$'):
                OllamaClient(f'http://127.0.0.1:{server.server_port}','synthetic',num_ctx=8192,timeout=0.12).infer([])
            elapsed=time.monotonic()-started
            self.assertLess(elapsed,0.5,'O corpo gotejado ultrapassou o prazo absoluto com margem de escalonamento.')
        finally:
            server.shutdown();server.server_close();thread.join(timeout=1)


if __name__=='__main__':unittest.main()
