from http.server import BaseHTTPRequestHandler
from controllers.controllers import recovery_controller, root_controller, confirmation_controller, register_controller, code_controller, new_password_controller, login_controller
from controllers.recovery import submit_recovery, one_time_code_validation, new_password_submission
from controllers.login import login
from controllers.register import register
from urllib.parse import urlsplit, parse_qs
from pathlib import Path

GET_ROUTES = {
    "/": root_controller,
    "/recovery.html": recovery_controller,
    "/login_form.html": login_controller,
    "/confirmation.html": confirmation_controller,
    "/register_form.html": register_controller,
    "/code_confirmation.html": code_controller,
    "/new_password.html": new_password_controller,
}

POST_ROUTES = {
    "/password-recovery": submit_recovery,
    "/register": register,
    "/code-confirmation": one_time_code_validation,
    "/new-password": new_password_submission,
    "/login": login,
}

class ElectionServerHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        controller = GET_ROUTES.get(urlsplit(self.path).path)
        if controller is None:
            self.send_error(404)
            return
        body = controller()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        controller = POST_ROUTES.get(urlsplit(self.path).path)
        if controller is None:
            self.send_error(404)
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_error(400)
            return

        if not 0 < length <= 4096:
            self.send_error(400)
            return

        parsed = parse_qs(
            self.rfile.read(length).decode("utf-8"),
            keep_blank_values=True,
        )
        form = {key: values[0] for key, values in parsed.items()}

        try:
            destination = controller(**form)
        except (ValueError, TypeError):
            self.send_error(400, "Invalid submission.")
            return
        except Exception:
            self.send_error(503, "Request temporarily unavailable.")
            return

        self.send_controller_response(destination)

    def send_controller_response(self, response):
        self.send_response(response.status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(response.body)))

        if response.location is not None:
            self.send_header("Location", response.location)

        self.end_headers()
        self.wfile.write(response.body)
