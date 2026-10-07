from http.server import BaseHTTPRequestHandler
import controllers.controllers

class ElectionServerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/':
            body = controllers.controllers.root_controller()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

    def do_POST():
        pass