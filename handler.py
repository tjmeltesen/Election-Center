from http.server import BaseHTTPRequestHandler
import controllers.controllers

class ElectionServerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        match self.path:
            case "/":
                body = controllers.controllers.root_controller()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            case _:
                self.send_response(404)
                self.end_headers()

    def do_POST():
        pass