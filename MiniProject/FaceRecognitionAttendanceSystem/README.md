# Smart Face Recognition Attendance System

A Flask-based attendance platform for student and faculty/staff profiles, face-based verification, live camera capture, attendance logs, filtering, pagination, CSV export, and role-aware settings.

## Core Features

- Role-based login and registration for students, faculty, and staff.
- Admin-controlled AI and attendance configuration.
- Admin-configurable password-reset delivery through Console, SMTP, or a development-only Both mode.
- Rotating email audit log with recipient and reset-link redaction.
- Profile photo capture and InsightFace embedding generation.
- Live OpenCV camera stream through an MJPEG endpoint.
- Randomized active liveness challenge followed by face verification before punch-in and punch-out.
- One attendance record per user per date.
- Attendance summary with date, course, status, and student search filters.
- Server-side pagination and CSV export.
- Persistent system settings with per-user camera selection.
- Responsive Bootstrap-based interface with light/dark theme support.

## Technology Stack

| Layer           | Technology                                                                           |
| --------------- | ------------------------------------------------------------------------------------ |
| Frontend        | HTML, CSS, Bootstrap 5, JavaScript, Font Awesome                                     |
| Backend         | Python 3, Flask, Flask-Login, Flask-WTF                                              |
| Database        | SQLite with SQLAlchemy ORM                                                           |
| Computer vision | OpenCV and InsightFace with ONNX Runtime                                             |
| Security        | Werkzeug password hashing, CSRF protection, signed timed reset tokens, rate limiting |

## Project Structure

```text
FaceRecognitionAttendanceSystem/
├── .gitignore                     # Excludes local environment and secret files
├── app.py                         # Flask application factory and startup
├── config.py                      # Environment, email, and upload configuration
├── create_admin.py                # Interactive administrator account provisioning
├── env_loader.py                  # Loads private .env settings
├── extensions.py                  # Database, login, CSRF, and limiter instances
├── print_embedding_dimension.py  # Optional CLI for checking a saved embedding's dimension
├── import_image_users.py          # Optional image-based test-user import
├── models.py                      # SQLAlchemy models
├── rate_limiter.py                # Rate-limit configuration
├── seed_db.py                     # Reference data/database seeding
├── requirement.txt                # Python dependencies
├── setup_environment.py           # Cross-platform setup wizard and key generation
├── routes/
│   ├── auth.py                    # Login, registration, reset, logout
│   └── main.py                    # Attendance, camera, profiles, settings, reports
├── services/
│   ├── email.py                   # Console and SMTP password-reset delivery
│   └── face_detection.py          # InsightFace extraction and comparison
├── static/
│   ├── css/                       # Bootstrap and application styles
│   ├── images/                    # Application images
│   ├── js/                        # Bootstrap and shared JavaScript
│   └── uploads/
│       ├── faces/                 # Reference face photographs
│       └── encodings/             # Saved NumPy embeddings
├── templates/
│   ├── components/                # Shared UI components
│   └── emails/                    # Password-reset email templates
└── tests/                         # Automated tests
```

## Setup

Open a terminal in this project folder and run the cross-platform setup
wizard. It detects the operating system and creates or reuses this project's
`.venv` (it does not search for unrelated environments elsewhere). It checks
the installed package versions against `requirement.txt`; if they all match,
it skips installation. Otherwise, pip installs or updates only what is needed.
The wizard also generates a `SECRET_KEY` and saves the selected settings to a
private `.env` file:

```bash
python3 setup_environment.py
```

On Windows, run:

```text
py setup_environment.py
```

The wizard prompts for the application environment and trusted app URL. It
generates the Flask secret key and a separate SMTP encryption key. Reset links
default to the server console; SMTP server details and credentials are
configured later from the admin dashboard.

The wizard also accepts options for automated setup:

```bash
python3 setup_environment.py --help
python3 setup_environment.py --app-env development \
  --public-base-url http://127.0.0.1:8080
python3 setup_environment.py --non-interactive --skip-install
```

`--skip-install` skips dependency checks and installation. `--non-interactive`
uses existing settings and defaults. Add `--run` to start the application
after setup.

The `.env` file is loaded automatically by the app and ignored by Git. It
contains the generated keys, not the SMTP password. On macOS/Linux its
permissions are restricted to the current user. Existing environment variables
override values in `.env`. Running the wizard removes legacy plaintext SMTP
settings from `.env`; re-enter SMTP credentials in the admin dashboard.

### Test password-reset delivery

#### Development console mode

An existing account is needed to request a reset. On a fresh database, first
follow **Initialize and Run** below, then register a test account. If the
database and account are already prepared, setup and start the app with:

```bash
python3 setup_environment.py --app-env development --run
```

Then:

1. Open `/forgot-password` and submit the email address of an existing account.
2. Keep the server terminal open and copy the reset URL from the
   `Password reset email preview (development only)` output.
3. Open the link in a browser and complete the password reset. The link expires
   after one hour.

The confirmation identifies where the reset instructions were delivered:
registered email for SMTP, the application console for development console
mode, or both for the development-only Both mode.

An unregistered email address stays on the form and displays an error. This
intentionally reveals whether an email is registered; the endpoint is
rate-limited to reduce abuse. Reset links are sensitive: do not share or retain
console logs that contain them.

#### Configure Gmail SMTP in the admin dashboard

Console is the default reset-link mode. To use real email, sign in with an
administrator account and open **Settings → Email Settings**. Before
configuring Gmail, enable 2-Step Verification on an eligible Google account
and create an **App Password**. Use that App Password, not your normal Google
password.

Use these Gmail settings in the admin panel:

- Delivery mode: `SMTP email`
- Host: `smtp.gmail.com`
- Port: `587`
- Security: `STARTTLS`
- Username: the authenticated Gmail account
- Sender: that account or a verified "Send mail as" alias
- Password: the Google App Password

Google may rewrite or reject an unverified custom sender. SMTP passwords are
encrypted before being saved in the SQLite settings table. The separate
`SMTP_ENCRYPTION_KEY` in `.env` is required to decrypt them; protect and back
up that key with the database. If the key is lost or changed, the saved SMTP
password must be entered again.

After saving SMTP settings, request a reset for an existing account at
`/forgot-password` and check its inbox and spam folder. SMTP failures are
recorded in the Flask application log and the email audit file, and the form
displays a retry message. If no admin account has been provisioned, SMTP
settings cannot be changed from the dashboard; see **Create an administrator
account** below.

The **Both** delivery option sends through SMTP and prints a full preview to
the development console. It is available only when `APP_ENV=development`.
Console and Both delivery are blocked in production; select SMTP for production
email delivery.

Every mode writes a separate audit record to `logs/email_delivery.log`. It
includes the timestamp, event ID, masked recipient, delivery mode and status,
subject, and rendered plain-text/HTML bodies. Reset URLs are redacted because
they contain usable one-hour tokens. The log rotates at 5 MiB and retains five
backups; `EMAIL_AUDIT_LOG` can override its path. The same audit format and
configuration are used in development and production. Keep the log directory
accessible only to trusted operators; it is excluded from Git.

## Initialize and Run

After setup, activate the virtual environment using the command printed by the
wizard, then seed reference data and start the app:

```bash
python seed_db.py
python app.py
```

Open `http://127.0.0.1:8080` in a browser.

InsightFace downloads or requires the `buffalo_l` model and the [official liveness addon](https://github.com/deepinsight/insightface-model-addons/releases/tag/addons) on first use. The addon is stored under `~/.insightface/addons/liveness.onnx`; first use needs network access unless the addon is installed manually. InsightFace pretrained models are licensed for non-commercial research use only. The camera and face verification features also require an accessible camera and the corresponding OpenCV/ONNX runtime dependencies.

### Create an administrator account

Public registration does not allow the `admin` role, and `seed_db.py` only
creates department and course reference data. To provision an administrator,
activate the project virtual environment, open a terminal in this project
folder, and run:

```bash
python create_admin.py
```

The script prompts for a username, email address, and password twice. The
password is not echoed or placed in shell history and must be at least 12
characters. It creates an active admin account with a securely hashed password;
no student or faculty profile is required. Usernames and email addresses already
used by any account are rejected. Run this only from a trusted machine with
access to the intended project database.

Start the app with `python app.py`, open `/login`, and choose **System
Administrator** to sign in. The admin can then configure SMTP under
**Settings → Email Settings**.

### Reset an administrator password

Password recovery uses the same reset flow as other accounts; admin accounts
are not excluded:

1. Open `/forgot-password` and enter the admin account's registered email.
2. With the default console delivery, copy the one-hour reset link from the
   Flask server terminal. If SMTP has been configured, use the link delivered
   to the admin's inbox instead.
3. Open the link and set a new password.

The page displays an error if the entered email is not registered. If console
mode is in use, the server terminal/logs must be accessible to retrieve the
link. Protect that link as a temporary credential and do not share server
logs containing it.

Run the included automated tests with:

```bash
python -m unittest discover -s tests
```

### Bulk-import test student profiles from images

`import_image_users.py` creates one synthetic student account for each supported
image containing exactly one detectable face. It copies the photo and saves the
face encoding alongside the other uploaded face data. Use only images you have
permission to process; the generated profile details do not anonymize the face
biometrics.

Preview the import first (without creating accounts or copying images), then
omit `--dry-run` to create the accounts:

```bash
python import_image_users.py /path/to/images --dry-run
python import_image_users.py /path/to/images
```

The script uses the project's configured SQLite database and requires
`SECRET_KEY` to be set, as does the application. Generated accounts receive
unrecoverable random passwords and should be treated as test data. Existing
images already imported are skipped; images with zero or multiple detected
faces are skipped as well. Use `--seed 123` if you want repeatable generated
profile details.

## Main Routes

| Route                        | Purpose                                         |
| ---------------------------- | ----------------------------------------------- |
| `/login`                     | Authenticate a user                             |
| `/register`                  | Create a student/faculty/staff account          |
| `/forgot-password`           | Request a password-reset link                   |
| `/reset-password/<token>`    | Set a new password using a valid reset link     |
| `/attendance`                | Attendance terminal and live camera page        |
| `/video_feed`                | Authenticated MJPEG camera stream               |
| `/api/liveness-challenge`    | Start a one-use randomized head-turn challenge  |
| `/api/liveness-step`         | Validate each server-captured liveness step      |
| `/api/mark-attendance`       | Verify the current user and record punch-in/out |
| `/notifications`             | View the 10 most recent uncleared notifications |
| `/notifications/<id>/read`   | Mark a notification as read                    |
| `/notifications/<id>/clear`  | Archive a notification from the inbox           |
| `/notifications/read-all`    | Mark all unread notifications as read           |
| `/notifications/clear-all`   | Archive all of the current user's notifications |
| `/notifications/broadcast`   | Admin-only announcement to active accounts      |
| `/attendance-calendar`       | View campus holidays and submit/view leave      |
| `/attendance-calendar/holidays/*` | Admin-only holiday CRUD                    |
| `/attendance-calendar/leave-requests/create` | Submit a leave request for admin review |
| `/attendance-calendar/leaves/*` | Admin-only leave marking, review, CRUD        |
| `/attendance/<id>/remarks`   | Admin-only attendance remarks                   |
| `/attendance-summary`        | Filtered, paginated all-role attendance report  |
| `/attendance-summary/export` | CSV report download                             |
| `/profile`                   | Edit personal profile data                      |
| `/change-password`           | Change the authenticated user's password        |
| `/settings`                  | Role-aware system and personal settings         |

## Documentation

- [Project Documentation](PROJECT_DOCUMENTATION.md): architecture, database schema, diagrams, workflows, and deployment notes.
- [Project Report](PROJECT_REPORT.md): synopsis and academic report structure.
- [Implementation Plan](IMPLEMENTATION_PLAN.md): original implementation roadmap.

## Important Development Notes

- Existing SQLite databases may need a migration for the unique attendance constraint and the `system_settings` table. `db.create_all()` does not alter existing tables.
- On startup, `db.create_all()` creates the `notifications`, `holidays`, `leave_requests`, and `attendance_notes` tables when absent. Existing SQLite databases may still need migrations for unrelated schema changes; `db.create_all()` does not alter existing columns.
- Face matching uses cosine similarity. The admin threshold is expected to be between `0` and `1`; values above `1` fall back to the default `0.4`.
- Attendance requires InsightFace RGB liveness to classify the current face as live, then asks the user to turn toward a randomized video edge and return to the starting position. Liveness is checked during the challenge and again on the final attendance capture. Frames are sampled from the server camera stream and kept in memory. This provides a model-based passive check plus an active challenge, but is not a guarantee against sophisticated replay, masks, or camera injection. InsightFace pretrained model weights are for non-commercial research use only. Camera and challenge state are process-local, so multi-worker deployment needs shared server-side storage.
- The application stores face photographs and NumPy embeddings locally. Production deployments should use protected storage, backups, access controls, and a documented biometric retention policy.
- Administrators manage campus-wide holiday ranges and leave records; users may submit leave requests for approval. Approved leave and holidays appear as separate statuses in attendance reports without preventing scans. If an attendance record exists on a holiday or approved leave date, it remains Present and receives an automatic remark that admins can edit.
- Notifications are created for successful attendance check-in/out, successful password changes/resets, and admin announcements. The bell dropdown shows recent items with icon-and-text per-item read/archive actions and mark-all-read/clear-all actions; clear-all is shown whenever there is at least one uncleared notification. It offers the full inbox when older items exist or multiple items overflow the dropdown area. Admin announcements create separate notification records for each active account.
- The automated tests cover setup configuration, admin provisioning, password-reset email delivery, liveness checks, notification ownership, read/archive and clear-all actions, attendance/security events, admin broadcasts, and holiday/leave permissions and reporting; broader production testing of camera hardware and spoof resistance is still required.
- `readme_updated.md` is a legacy filename that points to this canonical README; use this README and `PROJECT_DOCUMENTATION.md` for current behavior.
- `app.py` runs Flask's debug server; the setup wizard is for local development and does not provide production deployment hardening.
