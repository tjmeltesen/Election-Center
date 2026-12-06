# Fall 2026 Elections

The Python backend serves Elections Center at `http://127.0.0.1:8000`.

From this directory, configure `.env` using `.env.example`, install `requirements-dev.txt` in your Python environment, and run:

```powershell
..\.venv\Scripts\python.exe webserver.py
```

The environment must have a working Python installation and access to the configured MySQL database. Startup does not create or migrate the database schema.

## UI and controller contract

`views/index.html` is the landing page. Complete HTML pages live in `views/admin/`, `views/manager/`, `views/voter/`, and `views/all/`. The pages own the layout and form markup. `views/app.js` provides shared helpers, and feature scripts bind JSON to fields and populate tables and repeated records.

Controllers return `{ "screen": "ScreenName", "data": { ... } }` JSON using `page_response` or typed view state through `view_response`. ORM records use explicit public field projections in `controllers/base/presentation.py`; credentials and internal relationships are excluded. Do not HTML-escape JSON values in controllers: the browser escapes values when rendering.

The page document is selected in `controllers/base/rendering.py`. Browser navigation receives that HTML with initial JSON in the `page-data` script. Requests with `Accept: application/json` receive page data directly. The ballot views fetch their records from the ballot data endpoints. Forms use the existing controller routes, session cookies, role checks, and CSRF scopes.

Only the named production assets are served under `/ui/`. Supplied designs without backend routes, such as results, audit browsing, notifications, and declaration, are kept in `views/drafts/`.

Notification emails are composed by their services and do not depend on view files.

## Checks

```powershell
node tests/test_ui_rendering.cjs
..\.venv\Scripts\python.exe -m pytest tests/test_json_ui.py tests/test_login.py tests/test_response_and_404.py
..\.venv\Scripts\python.exe -m black --check .
..\.venv\Scripts\python.exe -m mypy
```

The Node check validates the routed HTML files and their bindings without dependencies. JSON contract tests cover view selection, JSON projection and embedding, status and cookie preservation, and asset isolation. Database integration tests require the test schema described in `tests/support/database.py`.
