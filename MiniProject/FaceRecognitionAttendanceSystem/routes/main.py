# Purpose: Authenticated attendance, calendar, reporting, profile, and settings routes.
# Registered by app.py; uses models.py/services and renders attendance, calendar, summary, profile,
# change-password, notifications, and system-settings templates.

import csv
import io
import math
import os
import secrets
import time
from functools import wraps
from threading import RLock
from uuid import uuid4
import cv2
import numpy as np
from datetime import datetime, date
from flask import Blueprint, render_template, redirect, url_for, request, Response, jsonify, current_app, flash
from flask_login import login_required, current_user
from sqlalchemy import and_, false, func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from extensions import db
from models import (
    AttendanceNote,
    AttendancePunch,
    User,
    Student,
    FacultyStaff,
    AttendanceRecord,
    Holiday,
    LeaveRequest,
    Notification,
    Course,
    Department,
    SystemSetting,
)
# Import your existing custom face detection service
from services.face_detection import (
    DEFAULT_AI_THRESHOLD,
    DEFAULT_LIVENESS_THRESHOLD,
    DEFAULT_MIN_HUMAN_DET_SCORE,
    DEFAULT_SAME_PERSON_ANGLE_THRESHOLD,
    FaceAnalysisError,
    FaceLivenessError,
    compare_encodings,
    estimate_face_yaw,
    extract_face_encoding,
)
from services.email import (
    EmailDeliveryError,
    EmailSettingsUpdate,
    PasswordResetEmailSettings,
    load_password_reset_settings,
    save_password_reset_settings,
)
from services.notifications import (
    create_notification,
    recent_notifications,
    unread_notification_count,
)
from flask import render_template, request, flash, redirect, url_for
from werkzeug.security import check_password_hash, generate_password_hash
from rate_limiter import get_remote_address, limiter


main_bp = Blueprint('main', __name__)


def admin_required(view_func):
    """Restrict calendar management endpoints to system administrators."""
    @wraps(view_func)
    @login_required
    def wrapped_view(*args, **kwargs):
        if (current_user.role or '').strip().lower() != 'admin':
            flash(
                'Only administrators can manage holidays and leave records.',
                'danger',
            )
            return redirect(url_for('main.attendance_calendar'))
        return view_func(*args, **kwargs)

    return wrapped_view


# ==============================================================================
# GLOBAL CAMERA FRAME STATE
# ==============================================================================
# Holds the latest frame for each active authenticated camera stream.
global_frames = {}
liveness_challenges = {}
liveness_challenges_lock = RLock()
LIVENESS_CHALLENGE_TTL_SECONDS = 45
LIVENESS_BASELINE_LIMIT = 0.35
LIVENESS_TURN_THRESHOLD = 0.16
LIVENESS_CENTER_TOLERANCE = 0.10
LIVENESS_RETURN_DISTANCE = 0.12


def _get_liveness_challenge(challenge_id):
    if not isinstance(challenge_id, str):
        return None

    with liveness_challenges_lock:
        challenge = liveness_challenges.get(challenge_id)
        if not isinstance(challenge, dict) or challenge.get('user_id') != current_user.id:
            return None

        started_at = challenge.get('started_at')
        if not isinstance(started_at, (int, float)):
            liveness_challenges.pop(challenge_id, None)
            return None
        if time.time() - started_at > LIVENESS_CHALLENGE_TTL_SECONDS:
            liveness_challenges.pop(challenge_id, None)
            return None
        return dict(challenge)


def _consume_liveness_challenge(challenge_id):
    with liveness_challenges_lock:
        challenge = _get_liveness_challenge(challenge_id)
        if challenge is None or challenge.get('next_step') != 'complete':
            return False
        liveness_challenges.pop(challenge_id, None)
        return True


def generate_frames(user_id, camera_source='0'):
    """Capture video frames from the webcam and yield them as a byte stream."""
    global global_frames
    camera = cv2.VideoCapture(int(camera_source))

    try:
        while True:
            success, frame = camera.read()
            if not success:
                break
            frame = cv2.flip(frame, 1)
            global_frames[user_id] = frame.copy()

            ret, buffer = cv2.imencode('.jpg', frame)
            frame_bytes = buffer.tobytes()

            yield (b'--frame\r\n'
                   b'Content-Type: image/jpeg\r\n\r\n' + frame_bytes + b'\r\n')
    finally:
        camera.release()
        global_frames.pop(user_id, None)

# ==============================================================================
# UI ROUTES
# ==============================================================================


@main_bp.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('main.attendance'))
    return redirect(url_for('auth.login'))


def _format_duration(total_seconds):
    """Format elapsed seconds into a concise human-readable duration string."""
    total_minutes = int(max(0.0, total_seconds) // 60)
    hours, minutes = divmod(total_minutes, 60)
    if hours > 0 and minutes > 0:
        return f'{hours} hrs {minutes} mins'
    if hours > 0:
        return f'{hours} hrs'
    if minutes > 0:
        return f'{minutes} mins'
    return '< 1 min'


def _ensure_legacy_punches(record):
    """Seed AttendancePunch rows for pre-existing daily records with no punch log rows."""
    existing = list(
        AttendancePunch.query.filter_by(attendance_record_id=record.id)
        .order_by(AttendancePunch.punched_at.asc(), AttendancePunch.id.asc())
        .all()
    )
    if existing:
        return existing

    seeded = []
    if record.time_in is not None:
        first = AttendancePunch(
            attendance_record_id=record.id,
            user_id=record.user_id,
            punched_at=record.time_in,
            punch_order=1,
            verification_method=record.verification_method or 'Face AI',
            marked_by_operator_id=record.marked_by_operator_id,
        )
        db.session.add(first)
        seeded.append(first)
    if record.time_out is not None and (
        record.time_in is None or record.time_out != record.time_in
    ):
        second = AttendancePunch(
            attendance_record_id=record.id,
            user_id=record.user_id,
            punched_at=record.time_out,
            punch_order=len(seeded) + 1,
            verification_method=record.verification_method or 'Face AI',
            marked_by_operator_id=record.marked_by_operator_id,
        )
        db.session.add(second)
        seeded.append(second)
    db.session.flush()
    return seeded


def _display_punches_for_record(record):
    """Return read-only ordered punch entries for templates (handles legacy rows without DB writes)."""
    if record is None:
        return []
    punches = list(
        AttendancePunch.query.filter_by(attendance_record_id=record.id)
        .order_by(AttendancePunch.punched_at.asc(), AttendancePunch.id.asc())
        .all()
    )
    if punches:
        return [
            {'order': p.punch_order, 'punched_at': p.punched_at}
            for p in punches
        ]
    fallback = []
    if record.time_in is not None:
        fallback.append({'order': 1, 'punched_at': record.time_in})
    if record.time_out is not None and record.time_out != record.time_in:
        fallback.append({'order': len(fallback) + 1, 'punched_at': record.time_out})
    return fallback


@main_bp.route('/attendance')
@login_required
def attendance():
    today_date = date.today()
    role = current_user.role.lower() if current_user.role else 'student'

    # 1. EVERYONE: Get the logged-in user's own record and punch log for today
    my_attendance = AttendanceRecord.query.filter_by(
        user_id=current_user.id,
        date=today_date
    ).first()
    today_punches = _display_punches_for_record(my_attendance)
    today_duration_str = None
    if my_attendance and my_attendance.time_in and my_attendance.time_out:
        today_duration_str = _format_duration(
            (my_attendance.time_out - my_attendance.time_in).total_seconds()
        )


# 2. ADMIN ONLY: Fetch campus-wide metrics
    admin_stats = {}
    if role == 'admin':
        # Total present today
        admin_stats['total_present'] = db.session.query(func.count(db.distinct(AttendanceRecord.user_id))).filter(
            AttendanceRecord.date == today_date
        ).scalar() or 0

        # Total students present today
        admin_stats['students_present'] = db.session.query(func.count(db.distinct(AttendanceRecord.user_id)))\
            .join(User, AttendanceRecord.user_id == User.id)\
            .filter(AttendanceRecord.date == today_date, User.role == 'student').scalar() or 0

        # Total faculty/staff present today
        admin_stats['faculty_present'] = db.session.query(func.count(db.distinct(AttendanceRecord.user_id)))\
            .join(User, AttendanceRecord.user_id == User.id)\
            .filter(AttendanceRecord.date == today_date, User.role.in_(['teacher', 'faculty', 'staff'])).scalar() or 0

    # 3. FACULTY ONLY: Fetch branch-specific metrics
    teacher_stats = {}
    if role in ['teacher', 'faculty', 'staff']:

        if current_user.faculty_profile and current_user.faculty_profile.department_info:
            display_name = current_user.faculty_profile.department_info.name
            dept_id = current_user.faculty_profile.department_id
        else:
            display_name = 'General'
            dept_id = None

        teacher_stats['department'] = display_name

        try:
            if dept_id:
                count = db.session.query(func.count(db.distinct(AttendanceRecord.user_id)))\
                    .join(User, AttendanceRecord.user_id == User.id)\
                    .join(Student, User.id == Student.student_id)\
                    .join(Course, Student.course_id == Course.id)\
                    .filter(
                        AttendanceRecord.date == today_date,
                        User.role == 'student',
                        Course.department_id == dept_id
                ).scalar()

                teacher_stats['branch_students_present'] = count or 0
            else:
                teacher_stats['branch_students_present'] = 0

        except IntegrityError:
            db.session.rollback()
            return jsonify({
                'status': 'warning',
                'title': 'Already Marked',
                'message': 'Attendance was already recorded for today.'
            })
        except Exception as e:
            print(f"Query Error: {e}")
            teacher_stats['branch_students_present'] = 0

    notification_preview, notification_preview_has_more = recent_notifications(
        current_user.id
    )

    # 4. Return everything to the frontend
    return render_template(
        'attendance.html',
        user=current_user,
        my_attendance=my_attendance,
        today_punches=today_punches,
        today_duration_str=today_duration_str,
        admin_stats=admin_stats,
        teacher_stats=teacher_stats,
        notification_unread_count=unread_notification_count(current_user.id),
        notification_preview=notification_preview,
        notification_preview_has_more=notification_preview_has_more,
    )


@main_bp.route('/notifications')
@login_required
def notifications():
    notification_query = Notification.query.filter(
        Notification.user_id == current_user.id,
        Notification.status != 'cleared',
    )
    all_notifications = notification_query.order_by(
        Notification.created_at.desc(),
        Notification.id.desc(),
    ).all()
    notification_preview, notification_preview_has_more = recent_notifications(
        current_user.id
    )

    return render_template(
        'notifications.html',
        user=current_user,
        notifications=all_notifications,
        notification_unread_count=unread_notification_count(current_user.id),
        notification_preview=notification_preview,
        notification_preview_has_more=notification_preview_has_more,
    )


def _notification_return_url():
    if request.form.get('return_to') == 'attendance':
        return url_for('main.attendance')
    return url_for('main.notifications')


@main_bp.route('/notifications/<int:notification_id>/read', methods=['POST'])
@login_required
def mark_notification_read(notification_id):
    notification = Notification.query.filter_by(
        id=notification_id,
        user_id=current_user.id,
    ).first()
    if notification is None or notification.status == 'cleared':
        flash('That notification is no longer in your inbox.', 'warning')
        return redirect(_notification_return_url())

    if notification.status == 'unread':
        notification.status = 'read'
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Unable to mark notification as read.')
            flash('Unable to update that notification. Please try again.', 'danger')
            return redirect(_notification_return_url())

    flash('Notification marked as read.', 'success')
    return redirect(_notification_return_url())


@main_bp.route('/notifications/read-all', methods=['POST'])
@login_required
def mark_all_notifications_read():
    try:
        Notification.query.filter_by(
            user_id=current_user.id,
            status='unread',
        ).update({'status': 'read'}, synchronize_session=False)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to mark notifications as read.')
        flash('Unable to update notifications. Please try again.', 'danger')
        return redirect(_notification_return_url())

    flash('All notifications marked as read.', 'success')
    return redirect(_notification_return_url())


@main_bp.route('/notifications/<int:notification_id>/clear', methods=['POST'])
@login_required
def clear_notification(notification_id):
    notification = Notification.query.filter_by(
        id=notification_id,
        user_id=current_user.id,
    ).first()
    if notification is None or notification.status == 'cleared':
        flash('That notification is no longer in your inbox.', 'warning')
        return redirect(_notification_return_url())

    notification.status = 'cleared'
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to archive notification.')
        flash('Unable to clear that notification. Please try again.', 'danger')
        return redirect(_notification_return_url())

    flash('Notification cleared from your inbox.', 'success')
    return redirect(_notification_return_url())


@main_bp.route('/notifications/clear-all', methods=['POST'])
@login_required
def clear_all_notifications():
    try:
        Notification.query.filter(
            Notification.user_id == current_user.id,
            Notification.status != 'cleared',
        ).update({'status': 'cleared'}, synchronize_session=False)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to clear notifications.')
        flash('Unable to clear notifications. Please try again.', 'danger')
        return redirect(_notification_return_url())

    flash('All notifications cleared from your inbox.', 'success')
    return redirect(_notification_return_url())


@main_bp.route('/notifications/broadcast', methods=['POST'])
@login_required
def broadcast_notification():
    if (current_user.role or '').strip().lower() != 'admin':
        flash('Only administrators can send announcements.', 'danger')
        return redirect(url_for('main.notifications'))

    title = request.form.get('title', '').strip()
    message = request.form.get('message', '').strip()
    if not title or len(title) > 120 or not message or len(message) > 2000:
        flash(
            'Enter a title (up to 120 characters) and message (up to 2000 characters).',
            'warning',
        )
        return redirect(url_for('main.notifications'))

    try:
        recipient_ids = User.query.filter_by(
            is_active=True
        ).with_entities(User.id).all()
        for (recipient_id,) in recipient_ids:
            create_notification(
                user_id=recipient_id,
                category='announcement',
                title=title,
                message=message,
            )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to broadcast notification.')
        flash('Unable to send the announcement. Please try again.', 'danger')
        return redirect(url_for('main.notifications'))

    flash(
        f'Announcement sent to {len(recipient_ids)} active account(s).',
        'success',
    )
    return redirect(url_for('main.notifications'))


@main_bp.route('/attendance-calendar')
@login_required
def attendance_calendar():
    is_admin = (current_user.role or '').strip().lower() == 'admin'
    leave_query = db.session.query(LeaveRequest, User).join(
        User,
        User.id == LeaveRequest.user_id,
    )
    if not is_admin:
        leave_query = leave_query.filter(
            LeaveRequest.user_id == current_user.id
        )

    return render_template(
        'attendance_calendar.html',
        user=current_user,
        is_admin=is_admin,
        holidays=Holiday.query.order_by(
            Holiday.start_date.desc(),
            Holiday.id.desc(),
        ).all(),
        leave_requests=leave_query.order_by(
            LeaveRequest.created_at.desc(),
            LeaveRequest.id.desc(),
        ).all(),
        eligible_users=(
            User.query.filter_by(is_active=True)
            .order_by(User.role.asc(), User.username.asc())
            .all()
            if is_admin
            else []
        ),
    )


def _calendar_redirect():
    return redirect(url_for('main.attendance_calendar'))


def _calendar_date_range():
    try:
        start_date = date.fromisoformat(
            request.form.get('start_date', '').strip()
        )
        end_date = date.fromisoformat(
            request.form.get('end_date', '').strip()
        )
    except ValueError:
        return None, None
    return start_date, end_date


def _holiday_overlaps(start_date, end_date, exclude_id=None):
    query = Holiday.query.filter(
        Holiday.start_date <= end_date,
        Holiday.end_date >= start_date,
    )
    if exclude_id is not None:
        query = query.filter(Holiday.id != exclude_id)
    return query.first() is not None


def _approved_leave_overlaps(user_id, start_date, end_date, exclude_id=None):
    query = LeaveRequest.query.filter(
        LeaveRequest.user_id == user_id,
        LeaveRequest.status == 'approved',
        LeaveRequest.start_date <= end_date,
        LeaveRequest.end_date >= start_date,
    )
    if exclude_id is not None:
        query = query.filter(LeaveRequest.id != exclude_id)
    return query.first() is not None


@main_bp.route('/attendance-calendar/holidays/create', methods=['POST'])
@admin_required
def create_holiday():
    name = request.form.get('name', '').strip()
    remarks = request.form.get('remarks', '').strip()
    start_date, end_date = _calendar_date_range()
    if (
        not name
        or len(name) > 120
        or start_date is None
        or end_date is None
        or end_date < start_date
        or len(remarks) > 2000
    ):
        flash('Enter a holiday name, valid date range, and remarks up to 2000 characters.', 'warning')
        return _calendar_redirect()
    if _holiday_overlaps(start_date, end_date):
        flash('Holiday dates cannot overlap an existing holiday.', 'warning')
        return _calendar_redirect()

    try:
        db.session.add(
            Holiday(
                name=name,
                start_date=start_date,
                end_date=end_date,
                remarks=remarks or None,
                created_by_id=current_user.id,
            )
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to create holiday.')
        flash('Unable to save the holiday. Please try again.', 'danger')
        return _calendar_redirect()

    flash('Holiday added to the calendar.', 'success')
    return _calendar_redirect()


@main_bp.route(
    '/attendance-calendar/holidays/<int:holiday_id>/edit',
    methods=['POST'],
)
@admin_required
def edit_holiday(holiday_id):
    holiday = db.session.get(Holiday, holiday_id)
    if holiday is None:
        flash('The selected holiday could not be found.', 'warning')
        return _calendar_redirect()

    name = request.form.get('name', '').strip()
    remarks = request.form.get('remarks', '').strip()
    start_date, end_date = _calendar_date_range()
    if (
        not name
        or len(name) > 120
        or start_date is None
        or end_date is None
        or end_date < start_date
        or len(remarks) > 2000
    ):
        flash('Enter a holiday name, valid date range, and remarks up to 2000 characters.', 'warning')
        return _calendar_redirect()
    if _holiday_overlaps(start_date, end_date, exclude_id=holiday.id):
        flash('Holiday dates cannot overlap another holiday.', 'warning')
        return _calendar_redirect()

    holiday.name = name
    holiday.start_date = start_date
    holiday.end_date = end_date
    holiday.remarks = remarks or None
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to update holiday.')
        flash('Unable to update the holiday. Please try again.', 'danger')
        return _calendar_redirect()

    flash('Holiday updated.', 'success')
    return _calendar_redirect()


@main_bp.route(
    '/attendance-calendar/holidays/<int:holiday_id>/delete',
    methods=['POST'],
)
@admin_required
def delete_holiday(holiday_id):
    holiday = db.session.get(Holiday, holiday_id)
    if holiday is None:
        flash('The selected holiday could not be found.', 'warning')
        return _calendar_redirect()

    db.session.delete(holiday)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to delete holiday.')
        flash('Unable to delete the holiday. Please try again.', 'danger')
        return _calendar_redirect()

    flash('Holiday removed from the calendar.', 'success')
    return _calendar_redirect()


@main_bp.route('/attendance-calendar/leave-requests/create', methods=['POST'])
@login_required
def submit_leave_request():
    reason = request.form.get('reason', '').strip()
    remarks = request.form.get('remarks', '').strip()
    start_date, end_date = _calendar_date_range()
    if (
        not reason
        or len(reason) > 240
        or start_date is None
        or end_date is None
        or end_date < start_date
        or len(remarks) > 2000
    ):
        flash('Enter a reason, valid date range, and remarks up to 2000 characters.', 'warning')
        return _calendar_redirect()

    overlap = LeaveRequest.query.filter(
        LeaveRequest.user_id == current_user.id,
        LeaveRequest.status.in_(('pending', 'approved')),
        LeaveRequest.start_date <= end_date,
        LeaveRequest.end_date >= start_date,
    ).first()
    if overlap:
        flash('These dates overlap an existing pending or approved leave.', 'warning')
        return _calendar_redirect()

    try:
        db.session.add(
            LeaveRequest(
                user_id=current_user.id,
                submitted_by_id=current_user.id,
                start_date=start_date,
                end_date=end_date,
                reason=reason,
                remarks=remarks or None,
                status='pending',
            )
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to submit leave request.')
        flash('Unable to submit your leave request. Please try again.', 'danger')
        return _calendar_redirect()

    flash('Leave request submitted for administrator review.', 'success')
    return _calendar_redirect()


@main_bp.route(
    '/attendance-calendar/leaves/create',
    methods=['POST'],
)
@admin_required
def create_approved_leave():
    try:
        user_id = int(request.form.get('user_id', ''))
    except (TypeError, ValueError):
        user_id = 0
    target_user = db.session.get(User, user_id)
    reason = request.form.get('reason', '').strip()
    remarks = request.form.get('remarks', '').strip()
    start_date, end_date = _calendar_date_range()
    if (
        target_user is None
        or not target_user.is_active
        or not reason
        or len(reason) > 240
        or start_date is None
        or end_date is None
        or end_date < start_date
        or len(remarks) > 2000
    ):
        flash('Choose an active user and enter a reason and valid date range.', 'warning')
        return _calendar_redirect()
    if _approved_leave_overlaps(target_user.id, start_date, end_date):
        flash('These dates overlap another approved leave for this account.', 'warning')
        return _calendar_redirect()

    now = datetime.utcnow()
    try:
        db.session.add(
            LeaveRequest(
                user_id=target_user.id,
                submitted_by_id=current_user.id,
                start_date=start_date,
                end_date=end_date,
                reason=reason,
                remarks=remarks or None,
                status='approved',
                admin_remarks='Created directly by an administrator.',
                reviewed_by_id=current_user.id,
                reviewed_at=now,
            )
        )
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to mark user leave.')
        flash('Unable to create the leave record. Please try again.', 'danger')
        return _calendar_redirect()

    flash('Approved leave recorded.', 'success')
    return _calendar_redirect()


@main_bp.route(
    '/attendance-calendar/leaves/<int:leave_id>/edit',
    methods=['POST'],
)
@admin_required
def edit_leave_request(leave_id):
    leave_request = db.session.get(LeaveRequest, leave_id)
    if leave_request is None:
        flash('The selected leave request could not be found.', 'warning')
        return _calendar_redirect()

    try:
        user_id = int(request.form.get('user_id', ''))
    except (TypeError, ValueError):
        user_id = 0
    target_user = db.session.get(User, user_id)
    reason = request.form.get('reason', '').strip()
    remarks = request.form.get('remarks', '').strip()
    admin_remarks = request.form.get('admin_remarks', '').strip()
    start_date, end_date = _calendar_date_range()
    if (
        target_user is None
        or not reason
        or len(reason) > 240
        or start_date is None
        or end_date is None
        or end_date < start_date
        or len(remarks) > 2000
        or len(admin_remarks) > 2000
    ):
        flash('Enter a valid user, reason, date range, and remarks.', 'warning')
        return _calendar_redirect()
    if (
        leave_request.status == 'approved'
        and _approved_leave_overlaps(
            target_user.id,
            start_date,
            end_date,
            exclude_id=leave_request.id,
        )
    ):
        flash('These dates overlap another approved leave for this account.', 'warning')
        return _calendar_redirect()

    leave_request.user_id = target_user.id
    leave_request.start_date = start_date
    leave_request.end_date = end_date
    leave_request.reason = reason
    leave_request.remarks = remarks or None
    leave_request.admin_remarks = admin_remarks or None
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to update leave request.')
        flash('Unable to update the leave request. Please try again.', 'danger')
        return _calendar_redirect()

    flash('Leave request updated.', 'success')
    return _calendar_redirect()


@main_bp.route(
    '/attendance-calendar/leaves/<int:leave_id>/review',
    methods=['POST'],
)
@admin_required
def review_leave_request(leave_id):
    leave_request = db.session.get(LeaveRequest, leave_id)
    if leave_request is None:
        flash('The selected leave request could not be found.', 'warning')
        return _calendar_redirect()

    decision = request.form.get('decision', '').strip().lower()
    admin_remarks = request.form.get('admin_remarks', '').strip()
    if decision not in {'approved', 'rejected'} or len(admin_remarks) > 2000:
        flash('Choose approve or reject and keep remarks under 2000 characters.', 'warning')
        return _calendar_redirect()
    if (
        decision == 'approved'
        and _approved_leave_overlaps(
            leave_request.user_id,
            leave_request.start_date,
            leave_request.end_date,
            exclude_id=leave_request.id,
        )
    ):
        flash('This request overlaps another approved leave for this account.', 'warning')
        return _calendar_redirect()

    leave_request.status = decision
    leave_request.admin_remarks = admin_remarks or None
    leave_request.reviewed_by_id = current_user.id
    leave_request.reviewed_at = datetime.utcnow()
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to review leave request.')
        flash('Unable to review the leave request. Please try again.', 'danger')
        return _calendar_redirect()

    flash(f'Leave request {decision}.', 'success')
    return _calendar_redirect()


@main_bp.route(
    '/attendance-calendar/leaves/<int:leave_id>/delete',
    methods=['POST'],
)
@admin_required
def delete_leave_request(leave_id):
    leave_request = db.session.get(LeaveRequest, leave_id)
    if leave_request is None:
        flash('The selected leave request could not be found.', 'warning')
        return _calendar_redirect()

    db.session.delete(leave_request)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to delete leave request.')
        flash('Unable to delete the leave request. Please try again.', 'danger')
        return _calendar_redirect()

    flash('Leave request deleted.', 'success')
    return _calendar_redirect()


@main_bp.route(
    '/attendance/<int:attendance_id>/remarks',
    methods=['POST'],
)
@admin_required
def update_attendance_remarks(attendance_id):
    record = db.session.get(AttendanceRecord, attendance_id)
    if record is None:
        flash('The selected attendance record could not be found.', 'warning')
        return redirect(url_for('main.attendance_summary'))

    remarks = request.form.get('remarks', '').strip()
    if len(remarks) > 500:
        flash('Attendance remarks must be 500 characters or fewer.', 'warning')
        return redirect(url_for('main.attendance_summary', date=record.date.isoformat()))

    attendance_note = AttendanceNote.query.filter_by(
        attendance_record_id=record.id
    ).first()
    if remarks:
        if attendance_note is None:
            attendance_note = AttendanceNote(
                attendance_record_id=record.id,
                note=remarks,
                updated_by_id=current_user.id,
            )
            db.session.add(attendance_note)
        else:
            attendance_note.note = remarks
            attendance_note.updated_by_id = current_user.id
            attendance_note.updated_at = datetime.utcnow()
    elif attendance_note is not None:
        db.session.delete(attendance_note)

    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception('Unable to update attendance remarks.')
        flash('Unable to update attendance remarks. Please try again.', 'danger')
    else:
        flash('Attendance remarks updated.', 'success')

    selected_date = _summary_date(request.form.get('date'))
    search = request.form.get('search', '').strip()
    status = request.form.get('status', 'all').strip().lower()
    course_id = request.form.get('course_id', 'all').strip()
    per_page = _summary_per_page(request.form.get('per_page'))
    page = max(request.form.get('page', 1, type=int), 1)
    return redirect(
        url_for(
            'main.attendance_summary',
            date=selected_date.isoformat(),
            search=search,
            status=status,
            course_id=course_id,
            per_page=per_page,
            page=page,
        )
    )


@main_bp.route('/attendance-summary')
@login_required
def attendance_summary():
    selected_date = _summary_date(request.args.get('date'))
    search = request.args.get('search', '').strip()
    status = request.args.get('status', 'all').strip().lower()
    course_id = request.args.get('course_id', 'all').strip()
    per_page = _summary_per_page(request.args.get('per_page'))
    page = max(request.args.get('page', 1, type=int), 1)

    query = _summary_query(selected_date, search, status, course_id)
    pagination = query.order_by(
        User.role.asc(),
        User.username.asc(),
    ).paginate(  # pyright: ignore[reportAttributeAccessIssue]
        page=page, per_page=per_page, error_out=False
    )
    rows = [
        _summary_row(result, selected_date)
        for result in pagination.items
    ]

    stats_query = _summary_query(selected_date, search, 'all', course_id)
    total_users = stats_query.count()
    present_count = stats_query.filter(AttendanceRecord.id.isnot(None)).count()
    holiday_count = stats_query.filter(
        AttendanceRecord.id.is_(None),
        Holiday.id.isnot(None),
    ).count()
    leave_count = stats_query.filter(
        AttendanceRecord.id.is_(None),
        Holiday.id.is_(None),
        LeaveRequest.id.isnot(None),
    ).count()
    absent_count = max(
        total_users - present_count - holiday_count - leave_count,
        0,
    )
    expected_users = max(total_users - holiday_count - leave_count, 0)
    attendance_rate = (
        round((present_count / expected_users) * 100, 1)
        if expected_users
        else 0
    )

    return render_template(
        'attendance_summary.html',
        user=current_user,
        rows=rows,
        pagination=pagination,
        selected_date=selected_date.isoformat(),
        search=search,
        status=status,
        selected_course_id=course_id,
        per_page=per_page,
        courses=_summary_courses(),
        stats={
            'total_users': total_users,
            'present': present_count,
            'absent': absent_count,
            'holiday': holiday_count,
            'leave': leave_count,
            'rate': attendance_rate,
        },
    )


@main_bp.route('/attendance-summary/export')
@login_required
def export_attendance_summary():
    selected_date = _summary_date(request.args.get('date'))
    search = request.args.get('search', '').strip()
    status = request.args.get('status', 'all').strip().lower()
    course_id = request.args.get('course_id', 'all').strip()
    rows = [
        _summary_row(result, selected_date)
        for result in _summary_query(
            selected_date, search, status, course_id
        ).order_by(User.role.asc(), User.username.asc()).all()
    ]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Roll / ID',
        'Name',
        'Role',
        'Branch / Department',
        'Date',
        'First Punch (Time In)',
        'Last Punch (Time Out)',
        'Punch Count',
        'Verification Method',
        'Status',
        'Total Hours',
        'Remarks',
    ])
    for row in rows:
        writer.writerow([
            row['identifier'],
            row['name'],
            row['role'],
            row['course'],
            row['date'],
            row['time_in'],
            row['time_out'],
            row['punch_count'],
            row['verification_method'],
            row['status'],
            row['total_hours'],
            row['remarks'],
        ])

    response = Response(output.getvalue(), mimetype='text/csv')
    response.headers['Content-Disposition'] = (
        f'attachment; filename=attendance-summary-{selected_date.isoformat()}.csv'
    )
    return response


def _summary_date(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date() if value else date.today()
    except (TypeError, ValueError):
        return date.today()


def _summary_per_page(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = 10
    return parsed if parsed in {10, 25, 50, 100} else 10


def _summary_query(selected_date, search='', status='all', course_id='all'):
    role = (current_user.role or 'student').lower()
    query = db.session.query(
        User,
        Student,
        Course,
        FacultyStaff,
        Department,
        AttendanceRecord,
        Holiday,
        LeaveRequest,
        AttendanceNote,
    ).select_from(User).outerjoin(
        Student,
        Student.student_id == User.id,
    ).outerjoin(
        Course,
        Course.id == Student.course_id,
    ).outerjoin(
        FacultyStaff,
        FacultyStaff.staff_id == User.id,
    ).outerjoin(
        Department,
        Department.id == FacultyStaff.department_id,
    ).outerjoin(
        AttendanceRecord,
        and_(
            AttendanceRecord.user_id == User.id,
            AttendanceRecord.date == selected_date,
        ),
    ).outerjoin(
        Holiday,
        and_(
            Holiday.start_date <= selected_date,
            Holiday.end_date >= selected_date,
        ),
    ).outerjoin(
        LeaveRequest,
        and_(
            LeaveRequest.user_id == User.id,
            LeaveRequest.status == 'approved',
            LeaveRequest.start_date <= selected_date,
            LeaveRequest.end_date >= selected_date,
        ),
    ).outerjoin(
        AttendanceNote,
        AttendanceNote.attendance_record_id == AttendanceRecord.id,
    ).filter(
        User.role.in_(('student', 'faculty', 'staff', 'admin')),
    )

    if role == 'student':
        query = query.filter(User.id == current_user.id)
    elif role in {'teacher', 'faculty', 'staff'}:
        query = query.filter(User.role == 'student')
        department_id = current_user.faculty_profile.department_id if current_user.faculty_profile else None
        if department_id:
            query = query.filter(Course.department_id == department_id)

    if search:
        term = f'%{search}%'
        query = query.filter(or_(
            Student.full_name.ilike(term),
            Student.roll_no.ilike(term),
            FacultyStaff.full_name.ilike(term),
            FacultyStaff.employee_id.ilike(term),
            User.username.ilike(term),
        ))

    if course_id != 'all':
        try:
            query = query.filter(Course.id == int(course_id))
        except (TypeError, ValueError):
            query = query.filter(false())

    if status == 'present':
        query = query.filter(AttendanceRecord.id.isnot(None))
    elif status == 'absent':
        query = query.filter(
            AttendanceRecord.id.is_(None),
            Holiday.id.is_(None),
            LeaveRequest.id.is_(None),
        )
    elif status == 'holiday':
        query = query.filter(
            AttendanceRecord.id.is_(None),
            Holiday.id.isnot(None),
        )
    elif status == 'leave':
        query = query.filter(
            AttendanceRecord.id.is_(None),
            Holiday.id.is_(None),
            LeaveRequest.id.isnot(None),
        )

    return query


def _summary_courses():
    role = (current_user.role or 'student').lower()
    query = Course.query.order_by(Course.name.asc())
    if role in {'teacher', 'faculty', 'staff'} and current_user.faculty_profile:
        query = query.filter(Course.department_id == current_user.faculty_profile.department_id)
    return query.all()


def _summary_row(
    result,
    selected_date,
):
    (
        user,
        student,
        course,
        faculty,
        department,
        record,
        holiday,
        leave_request,
        attendance_note,
    ) = result
    profile = student or faculty
    identifier = (
        student.roll_no
        if student
        else getattr(profile, 'employee_id', user.username)
    )
    name = (
        student.full_name
        if student
        else getattr(profile, 'full_name', user.username)
    )
    if record:
        status = 'Present'
    elif holiday:
        status = 'Holiday'
    elif leave_request:
        status = 'Leave'
    else:
        status = 'Absent'

    remarks = attendance_note.note if attendance_note else ''
    if record and not remarks:
        if holiday:
            remarks = 'Present on holiday'
        elif leave_request:
            remarks = 'Present during approved leave'
    elif not record and holiday:
        remarks = holiday.remarks or ''

    punch_count = 0
    if record:
        punch_count = len(_display_punches_for_record(record))

    return {
        'identifier': identifier,
        'name': name,
        'role': (user.role or '').capitalize(),
        'course': (
            course.name
            if course
            else department.name if department else 'N/A'
        ),
        'attendance_id': record.id if record else None,
        'date': selected_date.strftime('%d %b %Y'),
        'time_in': record.time_in.strftime('%I:%M %p') if record and record.time_in else '-',
        'time_out': record.time_out.strftime('%I:%M %p') if record and record.time_out else '-',
        'punch_count': punch_count,
        'verification_method': record.verification_method if record else 'None',
        'status': status,
        'total_hours': f'{record.total_hours:.2f}' if record and record.total_hours is not None else '-',
        'remarks': remarks or '-',
    }


@main_bp.route('/video_feed')
@login_required
def video_feed():
    """Route that provides the live video stream to the frontend."""
    camera_source = load_system_settings(current_user.id)['camera_source']
    return Response(generate_frames(current_user.id, camera_source), mimetype='multipart/x-mixed-replace; boundary=frame')


@main_bp.route('/api/liveness-challenge', methods=['POST'])
@login_required
def start_liveness_challenge():
    """Issue a one-use, randomized head-turn challenge for the authenticated user."""
    if global_frames.get(current_user.id) is None:
        return jsonify({
            'status': 'error',
            'message': 'Camera is offline. Start the camera before verifying attendance.',
        }), 503

    direction = secrets.choice(('left', 'right'))
    challenge_id = secrets.token_urlsafe(24)
    started_at = time.time()
    with liveness_challenges_lock:
        for existing_id, existing in tuple(liveness_challenges.items()):
            existing_started_at = existing.get('started_at')
            if (
                existing.get('user_id') == current_user.id
                or not isinstance(existing_started_at, (int, float))
                or started_at - existing_started_at > LIVENESS_CHALLENGE_TTL_SECONDS
            ):
                liveness_challenges.pop(existing_id, None)
        liveness_challenges[challenge_id] = {
            'user_id': current_user.id,
            'direction': direction,
            'started_at': started_at,
            'next_step': 'baseline',
        }
    return jsonify({
        'status': 'success',
        'challenge_id': challenge_id,
        'direction': direction,
    })


@main_bp.route('/api/liveness-step', methods=['POST'])
@login_required
def record_liveness_step():
    """Sample a server-captured frame and advance the liveness challenge."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'status': 'error', 'message': 'Invalid liveness request.'}), 400

    challenge_id = data.get('challenge_id')
    step = data.get('step')
    challenge = _get_liveness_challenge(challenge_id)
    if challenge is None:
        return jsonify({
            'status': 'error',
            'message': 'The liveness challenge expired or is no longer valid. Try again.',
        }), 403
    if not isinstance(step, str) or step != challenge.get('next_step'):
        return jsonify({
            'status': 'error',
            'message': 'Liveness steps must be completed in order. Start again.',
        }), 409

    frame = global_frames.get(current_user.id)
    if frame is None:
        return jsonify({
            'status': 'error',
            'message': 'Camera is offline. Start the camera before verifying attendance.',
        }), 503

    try:
        settings = load_system_settings(current_user.id)
        yaw = estimate_face_yaw(frame, liveness_threshold=settings.get('liveness_threshold'))
    except FaceLivenessError:
        with liveness_challenges_lock:
            liveness_challenges.pop(challenge_id, None)
        return jsonify({
            'status': 'error',
            'title': 'Liveness Check Failed',
            'message': (
                'InsightFace could not confirm a live face. Keep one face centered, '
                'move back slightly if the camera crop is tight, and try again.'
            ),
        }), 403
    except FaceAnalysisError:
        current_app.logger.exception('Face liveness analysis failed.')
        return jsonify({
            'status': 'error',
            'message': 'Face liveness analysis is unavailable. Please try again later.',
        }), 503

    if yaw is None:
        return jsonify({
            'status': 'retry',
            'message': 'Keep exactly one face in view of the camera.',
        })

    with liveness_challenges_lock:
        challenge = _get_liveness_challenge(challenge_id)
        if challenge is None:
            return jsonify({
                'status': 'error',
                'message': 'The liveness challenge expired or is no longer valid. Try again.',
            }), 403
        if challenge.get('next_step') != step:
            return jsonify({
                'status': 'error',
                'message': 'Liveness steps must be completed in order. Start again.',
            }), 409

        if step == 'baseline':
            if abs(yaw) > LIVENESS_BASELINE_LIMIT:
                return jsonify({
                    'status': 'retry',
                    'message': 'Face the camera and hold still to begin.',
                })
            challenge['baseline_yaw'] = yaw
            challenge['next_step'] = 'turn'
            message = 'Starting position recorded.'
        elif step == 'turn':
            baseline_yaw = challenge.get('baseline_yaw')
            direction = challenge.get('direction')
            if (
                not isinstance(baseline_yaw, (int, float))
                or direction not in {'left', 'right'}
            ):
                liveness_challenges.pop(challenge_id, None)
                return jsonify({
                    'status': 'error',
                    'message': 'The liveness challenge is invalid. Start again.',
                }), 403

            turn_delta = yaw - baseline_yaw
            turned_correctly = (
                turn_delta <= -LIVENESS_TURN_THRESHOLD
                if direction == 'left'
                else turn_delta >= LIVENESS_TURN_THRESHOLD
            )
            if not turned_correctly:
                edge = 'left' if direction == 'left' else 'right'
                return jsonify({
                    'status': 'retry',
                    'message': f'Move your nose farther toward the {edge} edge of the video.',
                })
            challenge['turn_yaw'] = yaw
            challenge['next_step'] = 'center'
            message = 'Head turn detected. Return to your starting position.'
        elif step == 'center':
            baseline_yaw = challenge.get('baseline_yaw')
            turn_yaw = challenge.get('turn_yaw')
            if (
                not isinstance(baseline_yaw, (int, float))
                or not isinstance(turn_yaw, (int, float))
                or abs(yaw - baseline_yaw) > LIVENESS_CENTER_TOLERANCE
                or abs(yaw - turn_yaw) < LIVENESS_RETURN_DISTANCE
            ):
                return jsonify({
                    'status': 'retry',
                    'message': 'Return to your starting position and hold still.',
                })
            challenge['next_step'] = 'complete'
            message = 'Liveness check passed.'
        else:
            return jsonify({
                'status': 'error',
                'message': 'Unknown liveness step. Start again.',
            }), 400

        liveness_challenges[challenge_id] = challenge
    return jsonify({'status': 'success', 'message': message})


# ==============================================================================
# API: MARK ATTENDANCE ROUTE
# ==============================================================================


@main_bp.route('/api/mark-attendance', methods=['POST'])
@login_required
def mark_attendance():
    """API endpoint to capture frame, verify face, and save attendance."""
    global global_frames

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({
            'status': 'error',
            'message': 'Invalid attendance request.',
        }), 400
    if not _consume_liveness_challenge(data.get('liveness_challenge_id')):
        return jsonify({
            'status': 'error',
            'title': 'Liveness Check Required',
            'message': 'Complete the live camera challenge before marking attendance.',
        }), 403

    settings = load_system_settings(current_user.id)
    role = (current_user.role or '').strip().lower()
    profile = current_user.student_profile if role == 'student' else current_user.faculty_profile
    identifier = profile.roll_no if role == 'student' and profile else (
        profile.employee_id if profile else '')

    # 1. Validation Errors (Yellow/Warning)
    if not profile or not identifier:
        return jsonify({'status': 'danger', 'title': 'Profile Error',
                        'message': 'Your account profile is incomplete. Please contact an administrator.'}), 403

    current_frame = global_frames.get(current_user.id)
    if current_frame is None:
        return jsonify({'status': 'danger', 'title': 'Camera Error', 'message': 'Camera is offline. Cannot capture frame.'})

    if not profile.encoding_path:
        return jsonify({'status': 'warning', 'title': 'Profile Incomplete', 'message': 'No registered face found for this user.'})

    # 3. Extract Face Encoding from LIVE Camera Frame
    temp_filename = f"temp_capture_{current_user.id}_{uuid4().hex}.jpg"
    temp_filepath = os.path.join(current_app.config.get(
        'UPLOAD_FOLDER_FACES', 'static/uploads/faces'), temp_filename)

    # Save the current frame to disk temporarily for the extraction service
    cv2.imwrite(temp_filepath, current_frame)
    try:
        live_encoding = extract_face_encoding(
            temp_filepath,
            require_liveness=True,
            liveness_threshold=settings.get('liveness_threshold'),
        )
    except FaceLivenessError:
        return jsonify({
            'status': 'danger',
            'title': 'Liveness Check Failed',
            'message': 'InsightFace did not confirm a live face in the attendance capture.',
        }), 403
    except FaceAnalysisError:
        current_app.logger.exception('Attendance face liveness analysis failed.')
        return jsonify({
            'status': 'danger',
            'title': 'Liveness Service Unavailable',
            'message': 'Face liveness could not be verified. Please try again later.',
        }), 503
    finally:
        if os.path.exists(temp_filepath):
            os.remove(temp_filepath)

    if live_encoding is None:
        return jsonify({'status': 'danger', 'title': 'Face Not Detected', 'message': 'No clear face detected. Please look directly at the camera.'})

    # 4. Load the Saved Database Encoding Safely
    try:
        # Extract just the filename (fixes absolute Windows paths saved in DB)
        encoding_filename = profile.encoding_path.replace(
            '\\', '/').split('/')[-1]

        # Rebuild the correct path dynamically
        encodings_dir = current_app.config.get(
            'UPLOAD_FOLDER_ENCODINGS', 'static/uploads/encodings')
        safe_encoding_path = os.path.join(encodings_dir, encoding_filename)

        # Check if the file actually exists physically
        if not os.path.exists(safe_encoding_path):
            print(f"DEBUG: Missing File! Looked for -> {safe_encoding_path}")
            return jsonify({'status': 'danger', 'title': 'Storage Error', 'message': 'The face data file is missing from the server directory.'})

        # Load the array
        saved_encoding = np.load(safe_encoding_path)

    except Exception as e:
        print(f"DEBUG: Numpy Load Error -> {str(e)}")
        return jsonify({'status': 'danger', 'title': 'Storage Error', 'message': 'Failed to load registered face data.'})

    # 5. Compare the faces using the same cosine-similarity metric used at registration.
    is_match, _similarity = compare_encodings(
        saved_encoding, live_encoding, settings['ai_threshold'])
    if is_match:
        # -- MATCH FOUND --
        user_account = profile.user_account
        today_date = date.today()
        current_time = datetime.now()
        # Check if they sent the "Yes, I want to leave early" override flag
        confirm_early_out = data.get('confirm_early_out', False)
        # Look for today's existing record
        existing_record = AttendanceRecord.query.filter_by(
            user_id=user_account.id,
            date=today_date
        ).first()

        try:
            # SCENARIO A: First punch of the day -> PUNCH IN
            if not existing_record:
                new_record = AttendanceRecord(
                    user_id=user_account.id,
                    verification_method='Face AI',
                    status='Punched In',
                    marked_by_operator_id=current_user.id,
                    date=today_date,
                    time_in=current_time
                )
                db.session.add(new_record)
                db.session.flush()
                db.session.add(
                    AttendancePunch(
                        attendance_record_id=new_record.id,
                        user_id=user_account.id,
                        punched_at=current_time,
                        punch_order=1,
                        verification_method='Face AI',
                        marked_by_operator_id=current_user.id,
                    )
                )
                create_notification(
                    user_id=user_account.id,
                    category='attendance',
                    title='Attendance check-in recorded',
                    message=(
                        f'Your first punch of the day was recorded at '
                        f'{current_time.strftime("%I:%M %p")}.'
                    ),
                )
                db.session.commit()

                return jsonify({
                    'status': 'success',
                    'title': 'Punched In',
                    'message': (
                        f'Good morning, {profile.full_name}! Punch #1 recorded at '
                        f'{current_time.strftime("%I:%M %p")}.'
                    ),
                    'punch_count': 1,
                    'first_punch': current_time.strftime('%I:%M %p'),
                    'last_punch': None,
                    'total_hours': 0.0,
                    'duration': '0 mins',
                })

            # SCENARIO B: Subsequent punches of the day (2nd, 3rd, 4th, ...)
            # Always calculates total duration between FIRST and LAST punch of the day.
            existing_punches = _ensure_legacy_punches(existing_record)
            first_punch_time = min(
                [p.punched_at for p in existing_punches] + ([existing_record.time_in] if existing_record.time_in else [])
            )
            last_punch_time = max(
                [p.punched_at for p in existing_punches]
                + ([existing_record.time_out] if existing_record.time_out else [])
                + ([existing_record.time_in] if existing_record.time_in else [])
            )

            cooldown_mins = settings.get('cooldown_mins', 0)
            elapsed_since_last = (current_time - last_punch_time).total_seconds()
            if cooldown_mins > 0 and elapsed_since_last < (cooldown_mins * 60):
                remaining_secs = int((cooldown_mins * 60) - elapsed_since_last)
                wait_mins = max(1, (remaining_secs + 59) // 60)
                return jsonify({
                    'status': 'warning',
                    'title': 'Too Soon',
                    'message': (
                        f'You just punched at {last_punch_time.strftime("%I:%M %p")}. '
                        f'Please wait about {wait_mins} min(s) before punching again.'
                    ),
                })

            elapsed_from_first = max(0.0, (current_time - first_punch_time).total_seconds())
            hours_worked = elapsed_from_first / 3600.0
            duration_str = _format_duration(elapsed_from_first)

            # FACULTY/STAFF MANDATORY CHECK: Trigger the configured shift warning.
            shift_duration = settings['shift_duration']
            if role != 'student' and hours_worked < shift_duration and not confirm_early_out:
                worked_mins_total = int(hours_worked * 60)
                short_total = max(0, int(shift_duration * 60) - worked_mins_total)
                short_str = _format_duration(short_total * 60)

                return jsonify({
                    'status': 'confirm',
                    'title': 'Confirm Punch',
                    'message': (
                        f'You have logged {duration_str} since your first punch '
                        f'({first_punch_time.strftime("%I:%M %p")}), which is {short_str} short '
                        f'of the standard {shift_duration:g} working hours.\n\n'
                        f'Do you want to record this punch now? (You can still punch again later today.)'
                    ),
                })

            next_order = len(existing_punches) + 1
            db.session.add(
                AttendancePunch(
                    attendance_record_id=existing_record.id,
                    user_id=user_account.id,
                    punched_at=current_time,
                    punch_order=next_order,
                    verification_method='Face AI',
                    marked_by_operator_id=current_user.id,
                )
            )
            existing_record.time_in = first_punch_time
            existing_record.time_out = current_time
            existing_record.total_hours = round(hours_worked, 2)
            existing_record.status = 'Completed'
            create_notification(
                user_id=user_account.id,
                category='attendance',
                title=f'Attendance punch #{next_order} recorded',
                message=(
                    f'Punch #{next_order} recorded at {current_time.strftime("%I:%M %p")}. '
                    f'First punch: {first_punch_time.strftime("%I:%M %p")}. '
                    f'Duration: {duration_str} ({existing_record.total_hours:.2f} hrs).'
                ),
            )
            db.session.commit()

            return jsonify({
                'status': 'success',
                'title': f'Punch #{next_order} Recorded',
                'message': (
                    f'Punch #{next_order} recorded for {profile.full_name} at '
                    f'{current_time.strftime("%I:%M %p")}. '
                    f'Duration from first punch ({first_punch_time.strftime("%I:%M %p")}): '
                    f'{duration_str} ({existing_record.total_hours:.2f} hrs).'
                ),
                'punch_count': next_order,
                'first_punch': first_punch_time.strftime('%I:%M %p'),
                'last_punch': current_time.strftime('%I:%M %p'),
                'total_hours': existing_record.total_hours,
                'duration': duration_str,
            })

        except Exception as e:
            db.session.rollback()
            print(f"Database Error: {e}")
            return jsonify({'status': 'danger', 'title': 'Database Error', 'message': 'Error while saving attendance.'})

    else:
        # -- NO MATCH --
        return jsonify({'status': 'danger', 'title': 'Verification Failed', 'message': 'Face mismatch. You do not match the registered user for this ID.'})


# ==============================================================================
# PROFILE ROUTE
# ==============================================================================

@main_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    # Determine the correct profile table based on user role
    if current_user.role == 'student':
        user_profile = current_user.student_profile
    else:
        user_profile = current_user.faculty_profile

    if request.method == 'POST':
        try:
            # Update editable fields from the form
            user_profile.mobile_no = request.form.get('mobile_no', '').strip()
            user_profile.father_name = request.form.get(
                'father_name', '').strip()
            user_profile.mother_name = request.form.get(
                'mother_name', '').strip()
            user_profile.address = request.form.get('address', '').strip()
            user_profile.city = request.form.get('city', '').strip()
            user_profile.state = request.form.get('state', '').strip()
            user_profile.pin_code = request.form.get('pin_code', '').strip()

            db.session.commit()
            flash('Your profile has been successfully updated.', 'success')
            return redirect(url_for('main.profile'))

        except SQLAlchemyError as err:
            db.session.rollback()
            flash('Database error occurred while updating profile.', 'danger')
            print(f"Profile Update Error: {err}")

    # Render template on GET request
    return render_template('profile.html', user=current_user)


# ==============================================================================
# CHANGE PASSWORD ROUTE
# ==============================================================================

@main_bp.route('/change-password', methods=['GET', 'POST'])
@login_required
@limiter.limit("5 per minute", key_func=get_remote_address)
def change_password():
    if request.method == 'POST':
        current_password = request.form.get('current_password')
        new_password = request.form.get('new_password')
        confirm_password = request.form.get('confirm_password')

        # Basic Validation
        if not current_password or not new_password or not confirm_password:
            flash('All fields are required.', 'warning')
            return redirect(url_for('main.change_password'))

        # Verify new passwords match
        if new_password != confirm_password:
            flash('New passwords do not match. Please try again.', 'danger')
            return redirect(url_for('main.change_password'))

        # Verify current password is correct (Updated to password_hash)
        if not check_password_hash(current_user.password_hash, current_password):
            flash('The current password you entered is incorrect.', 'danger')
            return redirect(url_for('main.change_password'))

        # Prevent reusing the same password (Updated to password_hash)
        if check_password_hash(current_user.password_hash, new_password):
            flash(
                'Your new password must be different from your current password.', 'warning')
            return redirect(url_for('main.change_password'))

        # Update and hash the new password (Updated to password_hash)
        try:
            current_user.password_hash = generate_password_hash(new_password)
            create_notification(
                user_id=current_user.id,
                category='security',
                title='Password changed',
                message='Your account password was changed successfully.',
            )
            db.session.commit()
            flash(
                'Your password has been successfully updated! Please use it for future logins.', 'success')
            # Redirect to profile on success
            return redirect(url_for('main.attendance'))

        except Exception as e:
            db.session.rollback()
            flash('A database error occurred. Please try again.', 'danger')
            print(f"Password Change Error: {e}")

    return render_template('change_password.html')


# ==============================================================================
# system settings
# ==============================================================================

THRESHOLD_SETTING_KEYS = (
    'ai_threshold',
    'same_person_angle_threshold',
    'liveness_threshold',
    'min_human_det_score',
)

DEFAULT_SYSTEM_SETTINGS = {
    'ai_threshold': DEFAULT_AI_THRESHOLD,
    'same_person_angle_threshold': DEFAULT_SAME_PERSON_ANGLE_THRESHOLD,
    'liveness_threshold': DEFAULT_LIVENESS_THRESHOLD,
    'min_human_det_score': DEFAULT_MIN_HUMAN_DET_SCORE,
    'camera_source': '0',
    'shift_duration': 8.5,
    'cooldown_mins': 5,
    'session_timeout': 10,
    'maintenance_mode': False,
    'email_notifications': True,
    'theme_preference': 'dark'
}


def load_system_settings(user_id=None):
    settings = DEFAULT_SYSTEM_SETTINGS.copy()
    for setting in SystemSetting.query.all():
        if setting.key not in settings:
            continue
        default_value = settings[setting.key]
        if isinstance(default_value, bool):
            settings[setting.key] = setting.value == 'true'
        elif isinstance(default_value, float):
            try:
                settings[setting.key] = float(setting.value)
            except (TypeError, ValueError):
                settings[setting.key] = default_value
        elif isinstance(default_value, int):
            try:
                settings[setting.key] = int(setting.value)
            except (TypeError, ValueError):
                settings[setting.key] = default_value
        else:
            settings[setting.key] = setting.value
    for key in THRESHOLD_SETTING_KEYS:
        val = settings[key]
        if not math.isfinite(val) or not 0 <= val <= 1:
            settings[key] = DEFAULT_SYSTEM_SETTINGS[key]
    if user_id is not None:
        user_camera = SystemSetting.query.filter_by(key=f'camera_source_user_{user_id}').first()
        if user_camera:
            settings['camera_source'] = user_camera.value
    return settings


def save_system_settings(settings, user_id=None, commit=True):
    for key, value in settings.items():
        if key == 'camera_source':
            continue
        setting = SystemSetting.query.filter_by(key=key).first()
        if setting is None:
            setting = SystemSetting(key=key, value=str(value).lower() if isinstance(value, bool) else str(value))
            db.session.add(setting)
        else:
            setting.value = str(value).lower() if isinstance(value, bool) else str(value)
    if user_id is not None:
        camera_key = f'camera_source_user_{user_id}'
        camera_setting = SystemSetting.query.filter_by(key=camera_key).first()
        if camera_setting is None:
            db.session.add(SystemSetting(key=camera_key, value=settings['camera_source']))
        else:
            camera_setting.value = settings['camera_source']
    if commit:
        db.session.commit()

@main_bp.route('/settings', methods=['GET', 'POST'])
@login_required
def system_settings():
    role = current_user.role.lower() if current_user.role else 'student'
    app_env = current_app.config.get('APP_ENV', 'development')
    current_settings = load_system_settings(current_user.id)
    current_email_settings: PasswordResetEmailSettings | None = (
        load_password_reset_settings() if role == 'admin' else None
    )

    if request.method == 'POST':
        try:
            email_settings_to_save: EmailSettingsUpdate | None = None
            smtp_password = ''
            clear_smtp_password = False
            current_settings['theme_preference'] = request.form.get(
                'theme_preference', current_settings['theme_preference'])
            current_settings['email_notifications'] = request.form.get('email_notifications') == 'on'
            current_settings['camera_source'] = request.form.get(
                'camera_source', current_settings['camera_source'])
            if current_settings['camera_source'] not in ('0', '1'):
                raise ValueError

            if role in ['admin', 'teacher', 'faculty', 'staff']:
                current_settings['cooldown_mins'] = int(request.form.get(
                    'cooldown_mins', current_settings['cooldown_mins']))

            if role == 'admin':
                assert current_email_settings is not None
                threshold_updates = {}
                for key in THRESHOLD_SETTING_KEYS:
                    parsed = float(request.form.get(key, current_settings[key]))
                    if not math.isfinite(parsed) or not 0 <= parsed <= 1:
                        raise ValueError(
                            f'{key.replace("_", " ").title()} must be between 0.00 and 1.00.'
                        )
                    threshold_updates[key] = parsed
                current_settings.update({
                    **threshold_updates,
                    'camera_source': request.form.get('camera_source', current_settings['camera_source']),
                    'shift_duration': float(request.form.get('shift_duration', current_settings['shift_duration'])),
                    'session_timeout': int(request.form.get('session_timeout', current_settings['session_timeout'])),
                    'maintenance_mode': request.form.get('maintenance_mode') == 'on'
                })
                email_mode = request.form.get(
                    'password_reset_email_mode',
                    current_email_settings['password_reset_email_mode'],
                ).strip().lower()
                if email_mode not in {'console', 'smtp', 'both'}:
                    raise ValueError(
                        'Choose console, SMTP, or both for reset delivery.'
                    )
                if email_mode == 'both' and app_env != 'development':
                    raise ValueError(
                        'Both delivery mode is available only in development.'
                    )
                if email_mode in {'smtp', 'both'}:
                    smtp_security = request.form.get(
                        'smtp_security', 'starttls'
                    ).strip().lower()
                    if smtp_security not in {'starttls', 'ssl', 'none'}:
                        raise ValueError(
                            'Choose a supported SMTP security mode.'
                        )

                    smtp_password = request.form.get(
                        'smtp_password', ''
                    ).strip()
                    clear_smtp_password = (
                        request.form.get('clear_smtp_password') == 'on'
                    )
                    if smtp_password and clear_smtp_password:
                        raise ValueError(
                            'Enter a new password or clear the saved password, '
                            'not both.'
                        )

                    smtp_username = request.form.get(
                        'smtp_username', ''
                    ).strip()
                    password_will_be_configured = (
                        not clear_smtp_password
                        and (
                            bool(smtp_password)
                            or current_email_settings[
                                'smtp_password_configured'
                            ]
                        )
                    )
                    smtp_host = request.form.get('smtp_host', '').strip()
                    mail_default_sender = request.form.get(
                        'mail_default_sender', ''
                    ).strip()
                    if not smtp_host:
                        raise ValueError('SMTP host is required for SMTP delivery.')
                    if not mail_default_sender:
                        raise ValueError('A sender email address is required.')
                    if bool(smtp_username) != password_will_be_configured:
                        raise ValueError(
                            'SMTP username and password must both be configured, '
                            'or both left blank for an unauthenticated relay.'
                        )

                    email_settings_to_save = {
                        'mode': email_mode,
                        'smtp_host': smtp_host,
                        'smtp_port': int(request.form.get('smtp_port', '587')),
                        'smtp_use_tls': smtp_security == 'starttls',
                        'smtp_use_ssl': smtp_security == 'ssl',
                        'smtp_username': smtp_username,
                        'mail_default_sender': mail_default_sender,
                    }
                    if not 1 <= email_settings_to_save['smtp_port'] <= 65535:
                        raise ValueError(
                            'SMTP port must be between 1 and 65535.'
                        )
                else:
                    email_settings_to_save = {
                        'mode': email_mode,
                        'smtp_host': current_email_settings['smtp_host'],
                        'smtp_port': current_email_settings['smtp_port'],
                        'smtp_use_tls': current_email_settings['smtp_use_tls'],
                        'smtp_use_ssl': current_email_settings['smtp_use_ssl'],
                        'smtp_username': current_email_settings['smtp_username'],
                        'mail_default_sender': current_email_settings[
                            'mail_default_sender'
                        ],
                    }

            if current_settings['cooldown_mins'] < 0 or current_settings['session_timeout'] < 1:
                raise ValueError
            save_system_settings(
                current_settings,
                current_user.id,
                commit=False,
            )
            if email_settings_to_save is not None:
                save_password_reset_settings(
                    email_settings_to_save,
                    password=smtp_password,
                    clear_password=clear_smtp_password,
                )
            db.session.commit()
        except (TypeError, ValueError, EmailDeliveryError) as error:
            db.session.rollback()
            flash(str(error) or 'Please enter valid settings.', 'danger')
            return render_template(
                'system_settings.html',
                settings=current_settings,
                email_settings=current_email_settings,
                role=role,
                app_env=app_env,
            )
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.exception('Failed to save system settings.')
            flash('Unable to save settings right now. Please try again.', 'danger')
            return render_template(
                'system_settings.html',
                settings=current_settings,
                email_settings=current_email_settings,
                role=role,
                app_env=app_env,
            )

        flash('Settings have been successfully updated.', 'success')
        return redirect(url_for('main.system_settings'))

    return render_template(
        'system_settings.html',
        settings=current_settings,
        email_settings=current_email_settings,
        role=role,
        app_env=app_env,
    )
