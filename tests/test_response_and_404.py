from http import HTTPStatus
import json
from unittest import mock
import unittest

from controllers.base.response import Response
from controllers.base.rendering import not_found_controller
from services.internal import votingService
from services.security import session as session_service
from support.http import page_data, simulate_request


class TestNotFoundAnd404(unittest.TestCase):
    def test_not_found_controller_renders_404_page(self):
        response = not_found_controller()
        self.assertEqual(response.status, HTTPStatus.NOT_FOUND)
        self.assertEqual(json.loads(response.body)["data"]["title"], "404 Not Found")

    def test_handler_send_controller_response_sends_status_and_location(self):
        from handler import ElectionServerHandler

        handler = mock.MagicMock()
        resp = Response(status=HTTPStatus.SEE_OTHER, location="/code_confirmation.html")
        ElectionServerHandler.send_controller_response(handler, resp)
        self.assertEqual(handler.send_response.call_args[0][0], HTTPStatus.SEE_OTHER)
        handler.send_header.assert_any_call("Location", "/code_confirmation.html")


def test_root_preserves_the_session_until_sign_out():
    token = "test-voter"
    cookie = f"session_token={token}"
    sessions = {token: {"role_name": "Voter", "name": "Avery North"}}
    with (
        mock.patch.object(session_service, "get_session", side_effect=sessions.get),
        mock.patch.object(session_service, "revoke_session", side_effect=sessions.pop),
    ):
        status, raw_headers, _ = simulate_request("GET", "/", cookie=cookie)
        headers = dict(raw_headers)
        assert status == HTTPStatus.FOUND
        assert headers["Location"] == "/home"
        assert headers["Cache-Control"] == "no-store"
        assert "Set-Cookie" not in headers

        status, raw_headers, body = simulate_request("GET", "/home", cookie=cookie)
        assert status == HTTPStatus.OK
        assert page_data(body)["account_name"] == "Avery North"
        assert "Set-Cookie" not in dict(raw_headers)

        status, raw_headers, _ = simulate_request("GET", "/logout", cookie=cookie)
        assert status == HTTPStatus.FOUND
        destination = dict(raw_headers)["Location"]
        assert destination == "/"
        assert any(
            key == "Set-Cookie"
            and value.startswith("session_token=;")
            and "Max-Age=0" in value
            for key, value in raw_headers
        )

        for guest_cookie in (None, cookie, "session_token=expired"):
            status, _, body = simulate_request("GET", destination, cookie=guest_cookie)
            assert status == HTTPStatus.OK
            assert b'"screen": "landing"' in body
        assert simulate_request("GET", "/home", cookie=cookie)[0] == 401


def test_voter_name_is_available_to_the_ballot_page_header():
    account = {"user_id": 1, "role_name": "Voter", "name": "Avery North"}
    cookie = "session_token=test-voter"
    with (
        mock.patch.object(session_service, "get_session", return_value=account),
        mock.patch.object(votingService, "voter_elections", return_value=[]),
    ):
        status, _, body = simulate_request("GET", "/vote", cookie=cookie)
        assert status == HTTPStatus.OK
        assert page_data(body)["account_name"] == "Avery North"
        assert page_data(body)["role"] == "Voter"

        _, _, body = simulate_request(
            "GET", "/vote", cookie=cookie, accept="application/json"
        )
        assert "account_name" not in page_data(body)
