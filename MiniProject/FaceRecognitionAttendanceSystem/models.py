"""SQLAlchemy entities shared by routes, services, and database utility scripts."""

from datetime import datetime, date
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from extensions import Model, db, login_manager
from sqlalchemy import CheckConstraint, Index, UniqueConstraint

# ==============================================================================
# 1. CORE AUTHENTICATION USER MODEL
# ==============================================================================
class User(UserMixin, Model):
    """Core authentication user model."""
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    # 'student', 'faculty', 'staff', 'admin'
    role = db.Column(db.String(20), nullable=False)
    is_active = db.Column(db.Boolean, default=True)  # pyright: ignore[reportIncompatibleMethodOverride]
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    password_updated_at = db.Column(db.DateTime, default=datetime.utcnow)

    # Relationships (1-to-1 with Profile entities)
    student_profile = db.relationship(
        'Student', backref='user_account', uselist=False, cascade="all, delete-orphan")
    faculty_profile = db.relationship(
        'FacultyStaff', backref='user_account', uselist=False, cascade="all, delete-orphan")

    # Relationships for Attendance Records
    attendance_records = db.relationship(
        'AttendanceRecord', foreign_keys='AttendanceRecord.user_id', backref='student_user', lazy=True)
    operator_logs = db.relationship(
        'AttendanceRecord', foreign_keys='AttendanceRecord.marked_by_operator_id', backref='operator_user', lazy=True)

    def set_password(self, password):
        """Hash and set the user password."""
        self.password_hash = generate_password_hash(password)
        self.password_updated_at = datetime.utcnow()

    def check_password(self, password):
        """Check if the provided password matches the user's password."""
        return check_password_hash(self.password_hash, password)


# ==============================================================================
# 2. REFERENCE TABLES (Departments & Courses)
# ==============================================================================
class Department(Model):
    """Department model for standardizing faculty departments and course groupings."""
    __tablename__ = 'departments'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), unique=True, nullable=False)
    
    # Relationships
    courses = db.relationship('Course', backref='department', lazy=True, cascade="all, delete-orphan")
    faculty_members = db.relationship('FacultyStaff', backref='department_info', lazy=True)


class Course(Model):
    """Course model for standardizing student branches and admission types."""
    __tablename__ = 'courses'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)  # e.g., "B.Tech - CSE"
    course_type = db.Column(db.String(50), nullable=False)  # e.g., "Regular", "Lateral Entry"
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=False)
    
    # Relationships
    students = db.relationship('Student', backref='course_info', lazy=True)


# ==============================================================================
# 3. STUDENT PROFILE ENTITY
# ==============================================================================
class Student(Model):
    """Student profile model for storing student information."""
    __tablename__ = 'students'

    student_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True)
    roll_no = db.Column(db.String(50), unique=True, nullable=False)
    admission_no = db.Column(db.String(50), unique=True, nullable=False)
    full_name = db.Column(db.String(100), nullable=False)
    gender = db.Column(db.String(15), nullable=False)
    dob = db.Column(db.Date, nullable=False)
    
    # Replaced 'branch' string with a Foreign Key to the Course table
    course_id = db.Column(db.Integer, db.ForeignKey('courses.id'), nullable=False)
    
    session = db.Column(db.String(20), nullable=False)
    mobile_no = db.Column(db.String(15), nullable=False)
    father_name = db.Column(db.String(100), nullable=False)
    mother_name = db.Column(db.String(100), nullable=False)
    city = db.Column(db.String(50), nullable=False)
    state = db.Column(db.String(50), nullable=False)
    pin_code = db.Column(db.String(10), nullable=False)
    address = db.Column(db.Text, nullable=False)
    last_qualification = db.Column(db.String(100), nullable=False)
    photo_path = db.Column(db.String(255), nullable=True)
    encoding_path = db.Column(db.String(255), nullable=True)


# ==============================================================================
# 4. FACULTY & STAFF PROFILE ENTITY
# ==============================================================================
class FacultyStaff(Model):
    """FacultyStaff model for storing faculty staff information."""
    __tablename__ = 'faculty_staff'

    staff_id = db.Column(db.Integer, db.ForeignKey('users.id'), primary_key=True)
    employee_id = db.Column(db.String(50), unique=True, nullable=False)
    full_name = db.Column(db.String(100), nullable=False)
    gender = db.Column(db.String(15), nullable=False)
    dob = db.Column(db.Date, nullable=False)
    
    # Replaced 'department' string with a Foreign Key to the Department table
    department_id = db.Column(db.Integer, db.ForeignKey('departments.id'), nullable=False)
    
    designation = db.Column(db.String(100), nullable=False)
    mobile_no = db.Column(db.String(15), nullable=False)
    father_name = db.Column(db.String(100), nullable=False)
    mother_name = db.Column(db.String(100), nullable=False)
    city = db.Column(db.String(50), nullable=False)
    state = db.Column(db.String(50), nullable=False)
    pin_code = db.Column(db.String(10), nullable=False)
    address = db.Column(db.Text, nullable=False)
    qualification = db.Column(db.String(100), nullable=False)
    photo_path = db.Column(db.String(255), nullable=True)
    encoding_path = db.Column(db.String(255), nullable=True)


# ==============================================================================
# 5. ATTENDANCE RECORD ENTITY
# ==============================================================================
class AttendanceRecord(Model):
    """Attendance record model for storing time-in/time-out attendance information."""
    __tablename__ = 'attendance_records'
    __table_args__ = (
        UniqueConstraint('user_id', 'date', name='uq_attendance_user_date'),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    verification_method = db.Column(db.String(50), default='Face AI')
    status = db.Column(db.String(50), default='Present')
    marked_by_operator_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    date = db.Column(db.Date, default=date.today)
    time_in = db.Column(db.DateTime, default=datetime.now)
    time_out = db.Column(db.DateTime, nullable=True)
    total_hours = db.Column(db.Float, nullable=True)

    punches = db.relationship(
        'AttendancePunch',
        backref='attendance_record',
        order_by='AttendancePunch.punched_at.asc(), AttendancePunch.id.asc()',
        cascade='all, delete-orphan',
        lazy=True,
    )


class AttendancePunch(Model):
    """Individual timestamped punch event linked to a user's daily AttendanceRecord."""
    __tablename__ = 'attendance_punches'
    __table_args__ = (
        Index('ix_attendance_punches_record_time', 'attendance_record_id', 'punched_at'),
        Index('ix_attendance_punches_user_time', 'user_id', 'punched_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    attendance_record_id = db.Column(
        db.Integer,
        db.ForeignKey('attendance_records.id'),
        nullable=False,
    )
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    punched_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    punch_order = db.Column(db.Integer, nullable=False)
    verification_method = db.Column(db.String(50), nullable=False, default='Face AI')
    marked_by_operator_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)


class Holiday(Model):
    """A date range that applies as a holiday to all account roles."""
    __tablename__ = 'holidays'
    __table_args__ = (
        CheckConstraint('end_date >= start_date', name='ck_holidays_date_range'),
        Index('ix_holidays_start_end', 'start_date', 'end_date'),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    remarks = db.Column(db.Text, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class LeaveRequest(Model):
    """A user's leave request and its administrator review state."""
    __tablename__ = 'leave_requests'
    __table_args__ = (
        CheckConstraint(
            'end_date >= start_date',
            name='ck_leave_requests_date_range',
        ),
        Index(
            'ix_leave_requests_user_status_dates',
            'user_id',
            'status',
            'start_date',
            'end_date',
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    submitted_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=False)
    reason = db.Column(db.String(240), nullable=False)
    remarks = db.Column(db.Text, nullable=True)
    status = db.Column(db.String(16), nullable=False, default='pending')
    admin_remarks = db.Column(db.Text, nullable=True)
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime,
        nullable=False,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )


class AttendanceNote(Model):
    """An administrator-managed remark attached to an attendance record."""
    __tablename__ = 'attendance_notes'

    id = db.Column(db.Integer, primary_key=True)
    attendance_record_id = db.Column(
        db.Integer,
        db.ForeignKey('attendance_records.id'),
        nullable=False,
        unique=True,
    )
    note = db.Column(db.String(500), nullable=False)
    updated_by_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class Notification(Model):
    """A user-specific in-app notification and its inbox status."""
    __tablename__ = 'notifications'
    __table_args__ = (
        Index(
            'ix_notifications_user_status_created',
            'user_id',
            'status',
            'created_at',
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    category = db.Column(db.String(24), nullable=False)
    title = db.Column(db.String(120), nullable=False)
    message = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(16), nullable=False, default='unread')
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class SystemSetting(Model):
    """Persistent application-wide configuration values."""
    __tablename__ = 'system_settings'

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(50), unique=True, nullable=False)
    value = db.Column(db.Text, nullable=False)


@login_manager.user_loader
def load_user(user_id):
    """Load user by ID for Flask-Login."""
    return User.query.get(int(user_id))