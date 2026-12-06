from http import HTTPStatus
import json
from unittest import mock
import unittest

from controllers.base.response import Response
from controllers.base.rendering import not_found_controller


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
