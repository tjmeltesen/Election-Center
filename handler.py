from http.server import BaseHTTPRequestHandler
import controllers.controllers
from controllers.register import register
from controllers import login as login_controller

class ElectionServerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        match self.path:
            case "/":
                body = controllers.controllers.root_controller()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            case "/login":
                body = login_controller.login_form_view()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            case _:
                self.send_response(404)
                self.end_headers()

    def do_POST(self):
        match self.path:
            case "/register":
                dict = self.parse_POST_form()
                body = register(
                    dict["username"],
                    dict["password"],
                    dict["confirm_password"],
                    dict["address"],
                    dict["email"],
                    dict["phone"]
                )
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
                pass
            case "/login":
                form = self.parse_POST_form()
                body = login_controller.login(form.get("username", ""), form.get("password", ""))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)
            case _:
                self.send_response(404)
                self.end_headers()


    def parse_POST_form(self) -> dict:
        length = self.headers.get("Content-Length", 0)
        bytes = self.rfile.read(int(length))
        input = bytes.decode('utf-8')

        result = {}
        first_split = input.split("&")
        for field in first_split:
            second_split = field.split("=")
            if len(second_split) == 2:
                result[second_split[0]] = second_split[1]
        return result