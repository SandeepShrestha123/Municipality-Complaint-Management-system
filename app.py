from admin_electricity import bp as elec_admin_bp, init_admin_schema
import os
import re
import sqlite3
import uuid
from datetime import datetime
from functools import wraps

import folium
from flask import (Flask, Response, abort, flash, g, redirect, render_template,
                   request, send_from_directory, session, url_for)
from folium import Element
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "portal.db")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
ALLOWED_MEDIA = {"png", "jpg", "jpeg", "webp", "mp4", "webm", "mov"}

# Default map centre (Kathmandu). Change to your municipality's centre.
DEFAULT_CENTER = (27.7172, 85.3240)

REQUEST_TYPES = {
    "new_pole": "Install a new pole",
    "damaged_pole": "Pole is damaged or leaning",
    "wire_problem": "Wires are hanging, loose or sparking",
    "other": "Another pole problem",
}
WATER_REQUEST_TYPES = {
    "new_pipe": "Install a new water pipe line",
    "leak": "Water pipe is leaking",
    "burst_pipe": "Burst or broken pipe",
    "low_pressure": "Low water pressure",
    "no_supply": "No water supply",
    "contaminated": "Dirty or contaminated water",
    "other_water": "Another water problem",
}
# Status a request can have. "Submitted" is set automatically by the citizen form.
STATUSES = ["Submitted", "Under Review", "In Progress", "Resolved", "Rejected"]
# Statuses where the municipality is finished with the request.
CLOSED_STATUSES = ("Resolved", "Rejected")

# First admin account, created automatically the first time the app starts.
# Change these (or set the environment variables) before using the portal for real.
DEFAULT_ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin")
DEFAULT_ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "admin12345")

URGENCY_LEVELS = {
    "normal": "Normal",
    "urgent": "Urgent",
    "dangerous": "Dangerous right now",
}

app = Flask(__name__)
# Set a real secret in production:  export SECRET_KEY="long-random-string"
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-only-change-me")
app.config["MAX_CONTENT_LENGTH"] = 6 * 1024 * 1024  # 6 MB photo limit
app.register_blueprint(elec_admin_bp)


# ----------------------------------------------------------------- database
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    db = sqlite3.connect(DB_PATH)
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            citizenship_no TEXT NOT NULL UNIQUE,
            phone TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            ward INTEGER NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS complaints (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            service TEXT NOT NULL,              -- 'electricity' or 'water'
            request_type TEXT NOT NULL,
            description TEXT NOT NULL,
            urgency TEXT NOT NULL,
            address TEXT NOT NULL,
            landmark TEXT,
            latitude REAL NOT NULL,
            longitude REAL NOT NULL,
            photo TEXT,
            status TEXT NOT NULL DEFAULT 'Submitted',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            full_name TEXT NOT NULL,
            password_hash TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            complaint_id INTEGER NOT NULL REFERENCES complaints(id),
            status TEXT NOT NULL,
            message TEXT NOT NULL,
            is_read INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        """
    )
    # Create the first admin account if there are no admins yet.
    if db.execute("SELECT COUNT(*) FROM admins").fetchone()[0] == 0:
        db.execute(
            "INSERT INTO admins (username, full_name, password_hash) VALUES (?,?,?)",
            (DEFAULT_ADMIN_USERNAME, "Municipal Admin",
             generate_password_hash(DEFAULT_ADMIN_PASSWORD)),
        )
        print(f"Admin account created: username '{DEFAULT_ADMIN_USERNAME}'. "
              "Change the password before real use.")
    db.commit()
    db.close()


# --------------------------------------------------------------------- auth
def is_admin(user):
    return user is not None and "role" in user.keys() and user["role"] != "citizen"


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))
        return view(*args, **kwargs)

    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if g.admin is None:
            flash("Please log in as an administrator.", "error")
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)

    return wrapped


@app.before_request
def load_user():
    g.user = None
    g.admin = None
    uid = session.get("user_id")
    if uid is not None:
        g.user = get_db().execute(
            "SELECT * FROM users WHERE id = ?", (uid,)
        ).fetchone()
        if g.user is None:  # account removed
            session.clear()
    aid = session.get("admin_id")
    if aid is not None:
        g.admin = get_db().execute(
            "SELECT * FROM admins WHERE id = ?", (aid,)
        ).fetchone()
        if g.admin is None:  # account removed
            session.clear()


@app.context_processor
def inject_unread_count():
    """Lets every citizen page show how many new notifications there are."""
    unread = 0
    if g.get("user"):
        unread = get_db().execute(
            "SELECT COUNT(*) FROM notifications WHERE user_id = ? AND is_read = 0",
            (g.user["id"],),
        ).fetchone()[0]
    return {"unread_count": unread}


@app.template_filter("slug")
def slug(value):
    """'Under Review' -> 'under-review' (used for status colour classes)."""
    return str(value).lower().replace(" ", "-")


@app.route("/")
def index():
    if g.admin:
        return redirect(url_for("admin_index"))
    return redirect(url_for("dashboard" if g.user else "login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if g.user:
        return redirect(url_for("elec_admin.dashboard" if is_admin(g.user) else "dashboard"))

    errors = {}
    form = request.form
    if request.method == "POST":
        full_name = form.get("full_name", "").strip()
        citizenship_no = form.get("citizenship_no", "").strip()
        phone = form.get("phone", "").strip()
        email = form.get("email", "").strip().lower()
        ward = form.get("ward", "").strip()
        password = form.get("password", "")
        confirm = form.get("confirm", "")

        if len(full_name) < 3:
            errors["full_name"] = "Enter your full name."
        if len(citizenship_no) < 4:
            errors["citizenship_no"] = "Enter your citizenship certificate number."
        if not re.fullmatch(r"\+?\d{7,15}", phone.replace(" ", "")):
            errors["phone"] = "Enter a phone number with 7 to 15 digits."
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            errors["email"] = "Enter a valid email address."
        if not (ward.isdigit() and 1 <= int(ward) <= 35):
            errors["ward"] = "Enter your ward number (1 to 35)."
        if len(password) < 8:
            errors["password"] = "Use at least 8 characters."
        if password != confirm:
            errors["confirm"] = "The two passwords do not match."

        if not errors:
            db = get_db()
            try:
                db.execute(
                    "INSERT INTO users (full_name, citizenship_no, phone, email,"
                    " ward, password_hash, created_at) VALUES (?,?,?,?,?,?,?)",
                    (full_name, citizenship_no, phone.replace(" ", ""), email,
                     int(ward), generate_password_hash(password),
                     datetime.now().isoformat(timespec="seconds")),
                )
                db.commit()
            except sqlite3.IntegrityError:
                errors["email"] = (
                    "An account with this email or citizenship number already exists."
                )
            else:
                flash("Account created. Log in to continue.", "success")
                return redirect(url_for("login"))

    return render_template("register.html", errors=errors, form=form)


@app.route("/login", methods=["GET", "POST"])
def login():
    if g.user:
        return redirect(url_for("elec_admin.dashboard" if is_admin(g.user) else "dashboard"))

    error = None
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute(
            "SELECT * FROM users WHERE email = ?", (email,)
        ).fetchone()
        # Citizen login accepts citizens only. Admin accounts are rejected
        # with the same message as a wrong password, so nobody can tell
        # which emails belong to admins. Admins use /admin/electricity/login.
        if (user
                and not is_admin(user)
                and check_password_hash(user["password_hash"], password)):
            session.clear()
            session["user_id"] = user["id"]
            return redirect(url_for("dashboard"))
        error = "Email or password is not correct."

    return render_template("login.html", error=error,
                           email=request.form.get("email", ""))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


# ---------------------------------------------------------------- dashboard
@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    rows = db.execute(
        "SELECT * FROM complaints WHERE user_id = ? ORDER BY id DESC LIMIT 5",
        (g.user["id"],),
    ).fetchall()
    counts = db.execute(
        "SELECT COUNT(*) AS total,"
        " SUM(CASE WHEN status NOT IN ('Resolved', 'Rejected') THEN 1 ELSE 0 END)"
        " AS open_count"
        " FROM complaints WHERE user_id = ?",
        (g.user["id"],),
    ).fetchone()
    return render_template(
        "dashboard.html",
        complaints=rows,
        total=counts["total"] or 0,
        open_count=counts["open_count"] or 0,
        request_types={**REQUEST_TYPES, **WATER_REQUEST_TYPES},
    )


# -------------------------------------------------------------- electricity
@app.route("/electricity", methods=["GET", "POST"])
@login_required
def electricity():
    errors = {}
    form = request.form

    if request.method == "POST":
        request_type = form.get("request_type", "")
        description = form.get("description", "").strip()
        urgency = form.get("urgency", "normal")
        address = form.get("address", "").strip()
        landmark = form.get("landmark", "").strip()
        lat_raw, lng_raw = form.get("latitude", ""), form.get("longitude", "")

        if request_type not in REQUEST_TYPES:
            errors["request_type"] = "Choose what you need."
        if urgency not in URGENCY_LEVELS:
            urgency = "normal"
        if len(description) < 10:
            errors["description"] = "Describe the problem in at least 10 characters."

        latitude = longitude = None
        try:
            latitude, longitude = float(lat_raw), float(lng_raw)
            if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                raise ValueError
        except ValueError:
            errors["location"] = "Select the location on the map."
        if not address and "location" not in errors:
            errors["address"] = "Add an address or the name of the area."

        photo_name = None
        photo = request.files.get("photo")
        if not photo or not photo.filename:
            errors["photo"] = "Attach a photo or video of the problem. It is required."
        else:
            ext = photo.filename.rsplit(".", 1)[-1].lower()
            if ext not in ALLOWED_MEDIA:
                errors["photo"] = "Upload a PNG, JPG, WEBP image or an MP4, WEBM, MOV video."
            else:
                photo_name = f"{uuid.uuid4().hex}_{secure_filename(photo.filename)}"

        if not errors:
            if photo_name:
                photo.save(os.path.join(UPLOAD_DIR, photo_name))
            db = get_db()
            db.execute(
                "INSERT INTO complaints (user_id, service, request_type,"
                " description, urgency, address, landmark, latitude, longitude,"
                " photo, status, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (g.user["id"], "electricity", request_type, description, urgency,
                 address, landmark, latitude, longitude, photo_name, "Submitted",
                 datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            flash("Your electricity request has been sent to the municipal office.",
                  "success")
            return redirect(url_for("dashboard"))

    return render_template(
        "electricity.html",
        errors=errors,
        form=form,
        request_types=REQUEST_TYPES,
        urgency_levels=URGENCY_LEVELS,
    )


# -------------------------------------------------------------------- water
@app.route("/water", methods=["GET", "POST"])
@login_required
def water():
    errors = {}
    form = request.form

    if request.method == "POST":
        request_type = form.get("request_type", "")
        description = form.get("description", "").strip()
        urgency = form.get("urgency", "normal")
        address = form.get("address", "").strip()
        landmark = form.get("landmark", "").strip()
        lat_raw, lng_raw = form.get("latitude", ""), form.get("longitude", "")

        if request_type not in WATER_REQUEST_TYPES:
            errors["request_type"] = "Choose the water problem or service you need."
        if urgency not in URGENCY_LEVELS:
            urgency = "normal"
        if len(description) < 10:
            errors["description"] = "Describe the problem in at least 10 characters."

        latitude = longitude = None
        try:
            latitude, longitude = float(lat_raw), float(lng_raw)
            if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                raise ValueError
        except ValueError:
            errors["location"] = "Select the location on the map."

        if not address and "location" not in errors:
            errors["address"] = "Add an address or the name of the area."

        photo_name = None
        photo = request.files.get("photo")
        if not photo or not photo.filename:
            errors["photo"] = "Attach a photo or video of the problem. It is required."
        else:
            ext = photo.filename.rsplit(".", 1)[-1].lower()
            if ext not in ALLOWED_MEDIA:
                errors["photo"] = "Upload a PNG, JPG, WEBP image or an MP4, WEBM, MOV video."
            else:
                photo_name = f"{uuid.uuid4().hex}_{secure_filename(photo.filename)}"

        if not errors:
            if photo_name:
                photo.save(os.path.join(UPLOAD_DIR, photo_name))
            db = get_db()
            db.execute(
                "INSERT INTO complaints (user_id, service, request_type,"
                " description, urgency, address, landmark, latitude, longitude,"
                " photo, status, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (g.user["id"], "water", request_type, description, urgency,
                 address, landmark, latitude, longitude, photo_name, "Submitted",
                 datetime.now().isoformat(timespec="seconds")),
            )
            db.commit()
            flash("Your water service request has been sent to the municipal office.",
                  "success")
            return redirect(url_for("dashboard"))

    return render_template(
        "water.html",
        errors=errors,
        form=form,
        request_types=WATER_REQUEST_TYPES,
        urgency_levels=URGENCY_LEVELS,
    )


# ------------------------------------------------------------ request detail
@app.route("/request/<int:complaint_id>")
@login_required
def request_detail(complaint_id):
    db = get_db()
    c = db.execute("SELECT * FROM complaints WHERE id = ? AND user_id = ?",
                   (complaint_id, g.user["id"])).fetchone()
    if c is None:
        abort(404)
    history = db.execute(
        "SELECT * FROM status_history WHERE complaint_id = ? ORDER BY id DESC",
        (complaint_id,)).fetchall()
    return render_template("request_detail.html", c=c, history=history,
                           request_types={**REQUEST_TYPES, **WATER_REQUEST_TYPES})


@app.route("/letter/<path:filename>")
@login_required
def letter_file(filename):
    ok = get_db().execute(
        "SELECT 1 FROM status_history h JOIN complaints c ON c.id = h.complaint_id"
        " WHERE h.letter_file = ? AND c.user_id = ?",
        (filename, g.user["id"])).fetchone()
    if not ok:
        abort(404)
    # ?download=1 saves the file instead of opening it in the browser.
    download = request.args.get("download") == "1"
    return send_from_directory(UPLOAD_DIR, filename, as_attachment=download,
                               download_name=filename.split("_", 2)[-1])


# ---------------------------------------------------------------------- map
@app.route("/map")
@login_required
def map_view():
    """
    OpenStreetMap view built with folium. It is shown inside the location
    dialog of the electricity form. Clicking the map drops a pin and sends the
    coordinates to the form (the parent page) with postMessage.
    Optional query string: /map?latitude=27.7&longitude=85.3 (existing pin).
    """
    try:
        latitude = float(request.args["latitude"])
        longitude = float(request.args["longitude"])
        has_pin = True
    except (KeyError, ValueError):
        latitude, longitude = DEFAULT_CENTER
        has_pin = False

    m = folium.Map(location=[latitude, longitude],
                   zoom_start=16 if has_pin else 13,
                   tiles="OpenStreetMap")

    start_pin = f"[{latitude}, {longitude}]" if has_pin else "null"
    js = f"""
    window.addEventListener('load', function () {{
        var map = {m.get_name()};
        var pin = null;
        function drop(lat, lng, notify) {{
            if (pin) {{ pin.setLatLng([lat, lng]); }}
            else {{ pin = L.marker([lat, lng]).addTo(map); }}
            if (notify) {{
                window.parent.postMessage(
                    {{ type: 'location-picked', lat: lat, lng: lng }},
                    window.location.origin);
            }}
        }}
        var start = {start_pin};
        if (start) {{ drop(start[0], start[1], false); }}
        map.on('click', function (e) {{ drop(e.latlng.lat, e.latlng.lng, true); }});
        window.addEventListener('message', function (e) {{
            if (e.origin !== window.location.origin) return;
            if (e.data && e.data.type === 'move-to') {{
                map.setView([e.data.lat, e.data.lng], 17);
                drop(e.data.lat, e.data.lng, true);
            }}
        }});
    }});
    """
    m.get_root().script.add_child(Element(js))
    return Response(m.get_root().render(), mimetype="text/html")


# ------------------------------------------------- citizen notifications
@app.route("/notifications")
@login_required
def notifications():
    db = get_db()
    rows = db.execute(
        "SELECT * FROM notifications WHERE user_id = ? ORDER BY id DESC",
        (g.user["id"],),
    ).fetchall()
    # The page below still shows "New" badges because `rows` was read first.
    db.execute("UPDATE notifications SET is_read = 1 WHERE user_id = ?",
               (g.user["id"],))
    db.commit()
    return render_template("notifications.html", notifications=rows,
                           request_types=WATER_REQUEST_TYPES)


# ------------------------------------------------------------- admin: login
@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if g.admin:
        return redirect(url_for("admin_index"))

    error = None
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        admin = get_db().execute(
            "SELECT * FROM admins WHERE username = ?", (username,)
        ).fetchone()
        if admin and check_password_hash(admin["password_hash"], password):
            session.clear()
            session["admin_id"] = admin["id"]
            return redirect(url_for("admin_index"))
        error = "Username or password is not correct."

    return render_template("admin_login.html", error=error,
                           username=request.form.get("username", ""))


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


# ------------------------------------------------------------- admin: home
def service_counts(service):
    """Numbers shown on the admin home cards."""
    row = get_db().execute(
        "SELECT COUNT(*) AS total,"
        " SUM(CASE WHEN status = 'Submitted' THEN 1 ELSE 0 END) AS new,"
        " SUM(CASE WHEN status NOT IN ('Submitted', 'Resolved', 'Rejected') THEN 1 ELSE 0 END)"
        " AS active,"
        " SUM(CASE WHEN status = 'Resolved' THEN 1 ELSE 0 END) AS resolved"
        " FROM complaints WHERE service = ?",
        (service,),
    ).fetchone()
    return {key: row[key] or 0 for key in row.keys()}


@app.route("/admin")
@admin_required
def admin_index():
    return render_template("admin_index.html",
                           water=service_counts("water"),
                           electricity=service_counts("electricity"))


@app.route("/uploads/<path:filename>")
@admin_required
def uploaded_file(filename):
    """Request photos are only visible to admins."""
    return send_from_directory(UPLOAD_DIR, filename)


# -------------------------------------------------------- admin: water pipes
@app.route("/admin/water")
@admin_required
def admin_water():
    db = get_db()
    status = request.args.get("status", "")
    urgency = request.args.get("urgency", "")
    ward = request.args.get("ward", "")

    sql = (
        "SELECT c.*, u.full_name, u.ward FROM complaints c"
        " JOIN users u ON u.id = c.user_id WHERE c.service = 'water'"
    )
    params = []
    if status in STATUSES:
        sql += " AND c.status = ?"
        params.append(status)
    if urgency in URGENCY_LEVELS:
        sql += " AND c.urgency = ?"
        params.append(urgency)
    if ward.isdigit():
        sql += " AND u.ward = ?"
        params.append(int(ward))
    sql += " ORDER BY c.id DESC"
    requests_list = db.execute(sql, params).fetchall()

    per_status = {s: 0 for s in STATUSES}
    for row in db.execute(
        "SELECT status, COUNT(*) AS n FROM complaints"
        " WHERE service = 'water' GROUP BY status"
    ):
        per_status[row["status"]] = row["n"]

    return render_template(
        "admin_water.html",
        requests_list=requests_list,
        f_status=status,
        f_urgency=urgency,
        f_ward=ward,
        statuses=STATUSES,
        per_status=per_status,
        request_types=WATER_REQUEST_TYPES,
        urgency_levels=URGENCY_LEVELS,
    )


def get_water_request(request_id):
    row = get_db().execute(
        "SELECT c.*, u.full_name, u.phone, u.email, u.ward FROM complaints c"
        " JOIN users u ON u.id = c.user_id"
        " WHERE c.id = ? AND c.service = 'water'",
        (request_id,),
    ).fetchone()
    if row is None:
        abort(404)
    return row


@app.route("/admin/water/<int:request_id>")
@admin_required
def admin_water_detail(request_id):
    row = get_water_request(request_id)
    sent = get_db().execute(
        "SELECT * FROM notifications WHERE complaint_id = ? ORDER BY id DESC",
        (request_id,),
    ).fetchall()

    lat, lng = row["latitude"], row["longitude"]
    bbox = f"{lng - 0.004},{lat - 0.0025},{lng + 0.004},{lat + 0.0025}"
    return render_template(
        "admin_water_detail.html",
        r=row,
        sent=sent,
        bbox=bbox,
        statuses=STATUSES,
        request_types=WATER_REQUEST_TYPES,
        urgency_levels=URGENCY_LEVELS,
    )


@app.route("/admin/water/<int:request_id>/update", methods=["POST"])
@admin_required
def admin_water_update(request_id):
    """Change the status and/or send a notification to the citizen."""
    row = get_water_request(request_id)
    new_status = request.form.get("status", "")
    message = request.form.get("message", "").strip()
    notify = request.form.get("notify") == "on"
    detail = redirect(url_for("admin_water_detail", request_id=request_id))

    if new_status not in STATUSES:
        flash("Choose a valid status.", "error")
        return detail
    if len(message) > 500:
        flash("Keep the message under 500 characters.", "error")
        return detail

    changed = new_status != row["status"]
    # The citizen should always be told why a request was rejected.
    if new_status == "Rejected" and changed and not message:
        flash("Add a short reason so the citizen knows why it was rejected.", "error")
        return detail

    db = get_db()
    if changed:
        db.execute("UPDATE complaints SET status = ? WHERE id = ?",
                   (new_status, request_id))

    sent = False
    if notify and (changed or message):
        text = message or (
            f"Your water request #{request_id} "
            f"({WATER_REQUEST_TYPES.get(row['request_type'], row['request_type'])}) "
            f"is now: {new_status}."
        )
        db.execute(
            "INSERT INTO notifications (user_id, complaint_id, status, message,"
            " is_read, created_at) VALUES (?,?,?,?,0,?)",
            (row["user_id"], request_id, new_status, text,
             datetime.now().isoformat(timespec="seconds")),
        )
        sent = True
    db.commit()

    if changed and sent:
        flash(
            f"Status changed to {new_status} and the citizen was notified.", "success")
    elif changed:
        flash(
            f"Status changed to {new_status}. The citizen was not notified.", "success")
    elif sent:
        flash("Notification sent to the citizen.", "success")
    else:
        flash("Nothing to update. Change the status or write a message.", "error")
    return detail


if __name__ == "__main__":
    init_db()
    init_admin_schema()
    app.run(debug=True)
