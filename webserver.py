import http.server
import os
from dotenv import load_dotenv

load_dotenv()

from handler import ElectionServerHandler

httpd = http.server.HTTPServer(("127.0.0.1", 8000), ElectionServerHandler)
httpd.serve_forever()