# Municipality Complaint System

A Flask web application prototype for reporting and managing municipal electricity and water complaints. Residents can submit a complaint with its location and optional media, then check status updates and notifications. Municipal administrators can review service queues and process complaints.

## Features

- Citizen registration, sign-in, dashboard, and complaint history
- Electricity and water complaint forms with urgency, address, map location, and optional photo or video
- Administrator views for reviewing and updating electricity and water complaints
- In-portal notifications when an administrator updates a complaint
- Electricity status history and support for attaching an official letter
- SQLite storage and a Folium map centered on Kathmandu by default

Uploads are limited to 6 MB. The map uses external OpenStreetMap tiles, so the map display needs an internet connection.

## Requirements

- Python 3.10 or newer
- pip

## Setup and run

From the project directory, create and activate a virtual environment:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install the dependencies and start the app:

```powershell
python -m pip install -r requirements.txt
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in a browser. The application creates `portal.db` and the required upload folder when it starts.

## Administrator login

On the first run, the app creates an administrator account if the database has no administrator. The defaults are:

- Username: `admin`
- Password: `admin12345`

Set custom values before the first run in PowerShell:

```powershell
$env:ADMIN_USERNAME = "your-admin-name"
$env:ADMIN_PASSWORD = "your-strong-password"
$env:SECRET_KEY = "a-long-random-secret"
python app.py
```

The administrator sign-in page is [http://127.0.0.1:5000/admin/login](http://127.0.0.1:5000/admin/login). The default credentials are for local development only. The application runs with Flask debug mode enabled in `app.py`; do not expose this development server to the public internet.

## Project structure

```text
app.py                    Flask application and citizen/water workflows
admin_electricity.py      Electricity administrator workflow
create_admin.py           Helper for creating or promoting an electricity user
templates/                Jinja HTML templates
static/                   CSS, JavaScript, and service illustrations
uploads/                  Local complaint media and administrator letters
portal.db                 Local SQLite database, created at runtime
requirements.txt          Python package requirements
```

## Configuration notes

- `SECRET_KEY` configures Flask session signing. Set a private random value before deployment.
- `ADMIN_USERNAME` and `ADMIN_PASSWORD` are used only when the first administrator is created.
- The default map center is Kathmandu (`27.7172, 85.3240`) in `app.py`.
- The database and uploaded files are local application data and are excluded from version control by `.gitignore`.

This is an academic prototype. Real municipal use would need deployment hardening, backups, monitoring, and review of privacy and records-handling requirements.
