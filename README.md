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

Election creation/editing, polling-date filters, ballot activation, and timestamp displays use Central Time (`America/Chicago`), automatically switching between CST and CDT regardless of the browser's time zone. The optional election closing date defaults to the polling date and supports overnight windows. Skipped or repeated daylight-saving times are rejected explicitly rather than guessed. Website time-entry forms submit `time_zone=America/Chicago`; unmarked election and activation requests retain their UTC interpretation for compatibility. Storage and API timestamps remain UTC. Install the `tzdata` requirement so Central Time rules are available on Windows as well.

All Geography lists support inline name editing, with state codes or a parent-geography dropdown in the second column. Save and Cancel appear when a row changes; saves use `/geography/edit` with validation, duplicate checks in the selected parent, and audit history. Parent changes are allowed only when no records reference the unit; precinct constituency mappings must still match its city.

Assignment counts appear after Delete on every Geography tab: counties per state, cities per county, precincts and constituencies per city, assigned precincts per constituency, and assigned voters plus the constituency assignment (0 or 1) per precinct. Zero counts are yellow warnings except voter counts, which always remain neutral black. Positive counts are neutral. Every tab has a Warnings only checkbox that immediately filters the current list to rows containing a yellow warning, including unassigned poll managers and missing ZIP coverage. Voter counts exclude managers and administrators.

Precinct administration is under Geography > Precincts, alongside inline name, city, and constituency editing and city filtering. A precinct has at most one constituency, while a constituency can contain many precincts. The sole mapping is `precinct.constituency_id`; elected-body links and their management forms/endpoints have been retired. Constituency choices follow the selected city; changing a city does not silently clear an existing mapping. Constituency changes are locked during an ongoing participating election. Management shows the same assignment in its summary. The merged list includes polling locations, assigned poll manager names (or yellow "Unassigned" when none), and the unassigned-voter summary. When multiple managers are assigned, all their names are shown. Covered ZIP+4 totals appear beside the assignment counts, with a yellow "no zip codes covered" warning when zero. Add precinct opens the complete polling-location and office-contact setup; Manage retains profile, coverage, and manager-assignment workflows. Existing `/precincts` bookmarks redirect to the Geography tab, and the standalone top-navigation item is removed.

Poll managers can access ballots for their Geography-assigned precinct in participating elections unless an explicit election-specific manager assignment overrides it. Existing databases with legacy ballot snapshots are upgraded without discarding those snapshots: initialization makes the obsolete snapshot field optional so new ballots can be created by the current model. Stop the website before running initialization.

Run the ballot form submission regression with `node --test tests/test_ballot_ui.cjs`.

For existing installations, stop the website and run `python -m db.initdb` without `--reset` before restarting. The upgrade preserves existing single mappings, copies unambiguous same-city elected-body assignments into the single mapping, and removes the obsolete link table. Conflicting or cross-city assignments stop the upgrade without discarding the link table; resolve these explicitly before retrying. Historical audit entries are retained. Ballot races continue to use their separate explicit race-to-precinct assignments; constituency editing does not automatically change ballots.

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
