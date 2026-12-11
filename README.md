# Fall 2026 Elections (Django)

Elections Center migrated to Django 5.2 (`elections_center/` project + `accounts`, `auditing`, `geography`, `elections`, `voting` apps).

## Local Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_demo
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8080
```

## Checks

```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\pytest.exe -v
```
