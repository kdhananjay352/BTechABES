# Project Documentation
## Smart Face Recognition Attendance System

## 1. Project Overview

The Smart Face Recognition Attendance System is a web application that records attendance through face verification. It combines a Flask web server, SQLAlchemy persistence, OpenCV camera streaming, and InsightFace embeddings.

The application supports two related workflows:

1. **Account and biometric enrollment:** a user registers, uploads a face photograph, and receives a stored face embedding.
2. **Attendance verification:** the authenticated user opens the attendance terminal, completes a randomized head-turn-and-return liveness challenge using the server camera stream, then matches a live face embedding with the registered embedding before punch-in or punch-out.

The project also provides attendance reporting, CSV export, user profile management, password management, and role-aware settings.

## 2. Objectives

- Reduce manual attendance work.
- Improve identity verification using facial biometrics.
- Maintain normalized records for users, profiles, academic organization, and attendance events.
- Provide accessible reports for attendance monitoring.
- Support configurable camera and attendance behavior.
- Provide a maintainable web architecture suitable for future deployment.

## 3. Scope

### Included

- Student, faculty, staff, and admin role concepts.
- Login, registration, logout, password change, and password reset.
- Student and faculty/staff profile entities.
- Department and course reference entities.
- Face image and embedding storage.
- Live camera stream, active liveness challenge, and face verification.
- Daily punch-in and punch-out attendance.
- Per-user notifications for attendance and security events, with read/archive states, an actionable recent-items dropdown, and admin broadcasts.
- Search, date, course, and status filters.
- Pagination and CSV export.
- Responsive settings, profile, attendance, and summary pages.

### Current Boundaries

- The camera is accessed by the server process through OpenCV.
- Attendance combines InsightFace's RGB liveness addon with an active head-movement challenge based on detector landmarks. The liveness result is required during each challenge step and again on the final attendance capture. This does not guarantee resistance to sophisticated replay, masks, or camera injection. InsightFace pretrained model weights are for non-commercial research use only. Camera frames and challenge state are process-local, so multi-worker deployment needs shared server-side storage.
- Embeddings are stored as local `.npy` files rather than in a dedicated biometric store.
- Password-reset delivery defaults to Console in development. Admins can choose SMTP or Both (SMTP plus a development console preview); the SMTP password is encrypted in the database with a separate key in `.env`. A rotating audit file records redacted message bodies and delivery status.
- The project uses SQLite and does not yet include a formal migration system.
- `db.create_all()` creates the `notifications` table for existing databases on startup; notification records are scoped to each recipient.
- Automated tests cover setup configuration, password-reset email handling, liveness, and notification read/archive, ownership, attendance/security events, and admin broadcasts; broader production route and face-recognition coverage is still needed.

## 4. System Architecture

```mermaid
flowchart LR
    Browser[User Browser]
    Templates[Jinja2 Templates]
    JS[Bootstrap and JavaScript]
    Flask[Flask Application]
    Auth[Authentication Blueprint]
    Main[Main Blueprint]
    Service[Face Detection Service]
    Camera[OpenCV Camera]
    Insight[InsightFace and ONNX Runtime]
    ORM[SQLAlchemy ORM]
    SQLite[(SQLite Database)]
    Files[(Face Photos and NPY Embeddings)]

    Browser --> Templates
    Browser --> JS
    Templates --> Flask
    Flask --> Auth
    Flask --> Main
    Main --> Service
    Main --> Camera
    Service --> Insight
    Auth --> ORM
    Main --> ORM
    ORM --> SQLite
    Auth --> Files
    Main --> Files
```

### Architectural Layers

| Layer | Responsibility | Main Files |
| --- | --- | --- |
| Presentation | HTML views, forms, responsive layout, browser interactions | `templates/`, `static/css/`, `static/js/` |
| Routing | HTTP endpoints, authentication flow, validation, response formatting | `routes/auth.py`, `routes/main.py` |
| Domain services | Face detection, embedding extraction, embedding comparison | `services/face_detection.py` |
| Persistence | Users, profiles, attendance, organization, settings | `models.py`, `extensions.py` |
| Infrastructure | Flask setup, configuration, rate limiting, upload folders | `app.py`, `config.py`, `rate_limiter.py` |

## 5. Request and Attendance Flow

```mermaid
flowchart TD
    Start([User opens attendance page]) --> Auth{Authenticated?}
    Auth -- No --> Login[Redirect to login]
    Auth -- Yes --> Feed[Open /video_feed]
    Feed --> Camera[Open selected OpenCV camera]
    Camera --> Frame[Store latest frame for authenticated user]
    Frame --> Capture[User presses Capture]
    Capture --> Challenge[Issue randomized left/right challenge]
    Challenge --> Baseline[Record centered head pose]
    Baseline --> Turn[Verify requested turn and return to center]
    Turn --> Liveness{Challenge complete?}
    Liveness -- No --> LivenessError[Reject attendance request]
    Liveness -- Yes --> Profile[Load current user's linked profile]
    Profile --> HasEncoding{Registered encoding exists?}
    HasEncoding -- No --> Error1[Return profile incomplete]
    HasEncoding -- Yes --> Extract[Extract one face embedding from frame]
    Extract --> FaceFound{Exactly one face found?}
    FaceFound -- No --> Error2[Return face detection error]
    FaceFound -- Yes --> Compare[Cosine similarity comparison]
    Compare --> Match{Similarity meets threshold?}
    Match -- No --> Error3[Return verification failure]
    Match -- Yes --> Existing{Attendance record for today?}
    Existing -- No --> PunchIn[Create punch-in record]
    Existing -- Open --> Cooldown{Cooldown elapsed?}
    Cooldown -- No --> Error4[Return too-soon warning]
    Cooldown -- Yes --> Shift{Configured shift completed?}
    Shift -- No --> Confirm[Ask for early checkout confirmation]
    Confirm --> PunchOut[Save time-out and total hours]
    Shift -- Yes --> PunchOut
    Existing -- Completed --> Error5[Return already completed]
    PunchIn --> End([Return success])
    PunchOut --> End
```

## 6. Authentication and Authorization

### Roles

| Role | Intended access |
| --- | --- |
| `student` | Own attendance, own profile, personal preferences |
| `faculty` | Own attendance, operational cooldown, reports according to current route scope, personal preferences |
| `staff` | Own attendance, operational cooldown, reports according to current route scope, personal preferences |
| `admin` | Global AI, camera defaults, shift duration, timeout, maintenance, SMTP reset-email, and operational settings |

Public registration accepts student/faculty/staff roles. Provision an admin account through the interactive `create_admin.py` command from a trusted machine; password recovery uses the shared `/forgot-password` flow and the configured console or SMTP delivery mode.

### Authentication Controls

- Flask-Login manages authenticated sessions.
- Passwords are hashed with Werkzeug.
- CSRF protection is enabled for form requests.
- Login, registration, password reset, and password change routes are rate limited.
- The forgot-password form reports when an email is not registered, so account existence is observable; rate limiting helps reduce abuse.
- Admin credentials are not created by public registration or database seeding. The local provisioning command hashes the password and rejects duplicate usernames or email addresses.
- The application requires an explicit `SECRET_KEY`, generated by `setup_environment.py` and stored in the private `.env` file.
- Password reset tokens are signed and time-limited.
- SMTP passwords are Fernet-encrypted in the settings database. Keep `SMTP_ENCRYPTION_KEY` private and backed up with the database; changing or losing it makes the saved password undecryptable.
- Email audit records are written to `logs/email_delivery.log` by default, with rotation and access restricted to the application operator. The recipient is masked and reset URLs are redacted; never persist usable reset tokens in audit logs.

## 7. Use Case Diagram

```mermaid
flowchart LR
    Student((Student))
    Faculty((Faculty/Staff))
    Admin((Administrator))
    System[Smart Attendance System]

    Student --> Login[Login]
    Student --> Profile[Manage own profile]
    Student --> Camera[Select camera and open terminal]
    Student --> SelfAttendance[Mark own attendance]
    Student --> Preferences[Change theme and notifications]

    Faculty --> Login
    Faculty --> SelfAttendance
    Faculty --> Reports[View attendance reports]
    Faculty --> Cooldown[Configure punch cooldown]
    Faculty --> Preferences

    Admin --> Login
    Admin --> Reports
    Admin --> AI[Configure face threshold]
    Admin --> Global[Configure camera, shift, timeout, maintenance]
    Admin --> Preferences

    Login --> System
    Profile --> System
    Camera --> System
    SelfAttendance --> System
    Preferences --> System
    Reports --> System
    Cooldown --> System
    AI --> System
    Global --> System
```

## 8. Database Design

The database uses a normalized identity structure. Authentication data is stored in `users`; role-specific details are stored in `students` or `faculty_staff`.

### Entity Relationship Diagram

```mermaid
erDiagram
    USERS ||--o| STUDENTS : owns
    USERS ||--o| FACULTY_STAFF : owns
    DEPARTMENTS ||--o{ COURSES : contains
    DEPARTMENTS ||--o{ FACULTY_STAFF : employs
    COURSES ||--o{ STUDENTS : enrolls
    USERS ||--o{ ATTENDANCE_RECORDS : receives
    USERS ||--o{ ATTENDANCE_RECORDS : operates

    USERS {
        integer id PK
        string username UK
        string email UK
        string password_hash
        string role
        boolean is_active
        datetime created_at
        datetime password_updated_at
    }

    STUDENTS {
        integer student_id PK, FK
        string roll_no UK
        string admission_no UK
        string full_name
        string gender
        date dob
        integer course_id FK
        string session
        string mobile_no
        string father_name
        string mother_name
        string city
        string state
        string pin_code
        text address
        string last_qualification
        string photo_path
        string encoding_path
    }

    FACULTY_STAFF {
        integer staff_id PK, FK
        string employee_id UK
        string full_name
        string gender
        date dob
        integer department_id FK
        string designation
        string mobile_no
        string father_name
        string mother_name
        string city
        string state
        string pin_code
        text address
        string qualification
        string photo_path
        string encoding_path
    }

    DEPARTMENTS {
        integer id PK
        string name UK
    }

    COURSES {
        integer id PK
        string name
        string course_type
        integer department_id FK
    }

    ATTENDANCE_RECORDS {
        integer id PK
        integer user_id FK
        string verification_method
        string status
        integer marked_by_operator_id FK
        date date UK_USER_DATE
        datetime time_in
        datetime time_out
        float total_hours
    }

    NOTIFICATIONS {
        integer id PK
        integer user_id FK
        string category
        string title
        text message
        string status
        datetime created_at
    }

    SYSTEM_SETTINGS {
        integer id PK
        string key UK
        text value
    }
```

`AttendanceRecord` has a unique constraint on `(user_id, date)`. `Notification` stores one recipient-specific row per delivery; its status is `unread`, `read`, or `cleared` (archived). `SystemSetting` stores global keys and per-user camera keys in the form `camera_source_user_<user_id>`.

### Database Table Summary

| Table | Purpose | Important relationships |
| --- | --- | --- |
| `users` | Login identity and role | Parent of student/faculty profile and attendance records |
| `students` | Student academic and personal profile | Links to `users` and `courses` |
| `faculty_staff` | Faculty/staff personal and organization profile | Links to `users` and `departments` |
| `departments` | Academic/organizational department reference | Parent of courses and faculty/staff |
| `courses` | Student branch/course reference | Belongs to a department |
| `attendance_records` | Punch-in/out event history | References user and optional operator |
| `holidays` | Global holiday ranges and remarks | References the administrator who created the entry |
| `leave_requests` | User leave requests, admin decisions, and directly recorded approved leave | References target user, submitter, and optional reviewer |
| `attendance_notes` | Administrator-managed remarks on attendance records | One optional note per attendance record |
| `notifications` | Per-user attendance/security messages and admin announcements | References the recipient in `users`; status is tracked per recipient |
| `system_settings` | Persistent configuration values | Key-value storage |

## 9. UML Class Diagram

```mermaid
classDiagram
    class User {
        +Integer id
        +String username
        +String email
        +String password_hash
        +String role
        +Boolean is_active
        +DateTime created_at
        +DateTime password_updated_at
        +set_password(password)
        +check_password(password)
    }

    class Student {
        +Integer student_id
        +String roll_no
        +String admission_no
        +String full_name
        +Integer course_id
        +String encoding_path
    }

    class FacultyStaff {
        +Integer staff_id
        +String employee_id
        +String full_name
        +Integer department_id
        +String encoding_path
    }

    class Department {
        +Integer id
        +String name
    }

    class Course {
        +Integer id
        +String name
        +String course_type
        +Integer department_id
    }

    class AttendanceRecord {
        +Integer id
        +Integer user_id
        +String verification_method
        +String status
        +Integer marked_by_operator_id
        +Date date
        +DateTime time_in
        +DateTime time_out
        +Float total_hours
    }

    class Notification {
        +Integer id
        +Integer user_id
        +String category
        +String title
        +Text message
        +String status
        +DateTime created_at
    }

    class SystemSetting {
        +Integer id
        +String key
        +Text value
    }

    User "1" --> "0..1" Student
    User "1" --> "0..1" FacultyStaff
    User "1" --> "0..*" AttendanceRecord : attendance owner
    User "1" --> "0..*" AttendanceRecord : operator
    User "1" --> "0..*" Notification : recipient
    Department "1" --> "0..*" Course
    Department "1" --> "0..*" FacultyStaff
    Course "1" --> "0..*" Student
```

## 10. Component Responsibilities

### `app.py`

Creates the Flask application, loads configuration, creates upload directories, initializes extensions, registers blueprints, creates database tables, and configures session timeout and global error behavior.

### `config.py`

Defines the required secret key, SQLite database path, upload directories, allowed image extensions, and maximum request size.

### `models.py`

Defines SQLAlchemy entities and relationships. `User.set_password()` is the supported password update path.

### `routes/auth.py`

Implements login, role validation, registration, availability checks, logout, forgot-password, and reset-password flows.

### `routes/main.py`

Implements dashboard/attendance pages, per-user camera stream, active liveness challenge, identity-bound attendance marking, profile editing, password change, reports, CSV export, and persistent settings.

The notification routes provide the per-user inbox, read/archive and clear-all actions, and administrator broadcasts to active accounts. Clear-all archives uncleared records for only the authenticated user. Per-notification read/archive controls use accessible buttons with both icons and text labels. Attendance check-in/out and successful password change/reset events create notifications in the same database transaction as their triggering action.

The attendance calendar allows every account role to submit leave requests and view its own requests. Administrators alone manage campus holidays, create or edit leave records, and approve/reject/delete requests. Approved leave and holidays appear as report statuses without blocking attendance scans; an attendance record takes precedence and is annotated as present on a holiday/approved leave. Administrators can edit those attendance remarks.

### `services/face_detection.py`

Initializes InsightFace, reads images, requires exactly one detected face, returns embeddings, estimates normalized head turn from eye/nose landmarks for the active liveness challenge, saves/loads `.npy` files, and compares embeddings using cosine similarity.

## 11. Settings Behavior

| Setting | Scope | Runtime effect |
| --- | --- | --- |
| Face similarity threshold | Admin | Controls cosine similarity acceptance |
| Camera source | Per user | Selects OpenCV camera index for that user |
| Shift duration | Admin | Controls early punch-out warning |
| Punch cooldown | Faculty/staff/admin | Controls minimum interval before punch-out |
| Session timeout | Admin configuration | Intended session timeout setting; should remain synchronized with Flask session configuration |
| Maintenance mode | Admin | Stored configuration flag for future operational gating |
| Email notifications | Per user preference | Stored notification preference |
| Password-reset delivery | Admin | Console, SMTP, or development-only Both; rotating audit records redact reset URLs |
| Theme preference | Per user preference/browser | Applies light/dark Bootstrap theme |

## 12. Security and Privacy Considerations

- Keep `SECRET_KEY` outside source control.
- Keep `.env` and `SMTP_ENCRYPTION_KEY` private; back up the encryption key securely alongside the database.
- Use HTTPS in production.
- Restrict the `static/uploads` directory and avoid public access to biometric files where possible.
- Add a biometric retention and deletion policy.
- Use formal database migrations instead of relying on `create_all()` for schema changes.
- Add automated authorization tests for every protected endpoint.
- Configure and verify SMTP from the admin settings before production use; Console and Both modes are blocked when `APP_ENV` is production.
- Do not run Flask's development server as a production deployment.

## 13. Testing Strategy

### Unit tests

- Password hashing and password reset.
- Admin provisioning and password hashing.
- SMTP password encryption and settings persistence.
- Redacted email-audit logging and development-only dual delivery.
- Cosine similarity and threshold behavior.
- Settings parsing and validation.
- Exactly-one-face extraction behavior.
- Liveness rejects missing challenges and requires the requested head turn and return-to-center sequence.

### Integration tests

- Registration creates one user and one role profile.
- Login rejects incorrect role selection.
- Attendance uses the authenticated user's profile.
- Duplicate attendance is rejected.
- Filters, pagination, and CSV export preserve query parameters.
- Settings persist after redirect.

### Security tests

- Public registration cannot create an admin.
- Anonymous users cannot access camera or attendance APIs.
- CSRF failures are handled consistently.
- Invalid reset tokens fail.
- Oversized uploads are rejected.

## 14. Deployment Checklist

- [ ] Run `setup_environment.py` and protect the private `.env`, including `SECRET_KEY` and `SMTP_ENCRYPTION_KEY`.
- [ ] Configure production database and run migrations.
- [ ] Download/cache the required InsightFace model.
- [ ] Verify camera permissions and device indexes.
- [ ] Configure HTTPS and secure cookie settings.
- [ ] Configure SMTP through admin settings and verify reset-email delivery; use `APP_ENV=production` so console preview modes are blocked.
- [ ] Restrict uploaded face and encoding files.
- [ ] Add backups and biometric deletion procedures.
- [ ] Run automated tests and a camera smoke test.
