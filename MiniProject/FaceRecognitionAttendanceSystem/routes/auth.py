# Purpose: Authentication, registration, and password recovery routes.
# Registered by app.py; uses models.py/services and renders login, register, forgot/reset, and 500 templates.

import hashlib
import os
import re
import secrets
import shutil
import time
from datetime import datetime, date
import random
import string
from threading import RLock
from flask import Blueprint, Response, render_template, request, redirect, url_for, flash, jsonify, current_app, session
from flask_login import login_user, logout_user, current_user, login_required
from flask_wtf.csrf import validate_csrf, ValidationError
from sqlalchemy import func
from werkzeug.utils import secure_filename
from extensions import db
# Ensure Department and Course are imported
from models import User, Student, FacultyStaff, Department, Course
from services.notifications import create_notification
from services.face_detection import (
    FaceAnalysisError,
    FaceLivenessError,
    HumanFaceValidationError,
    REQUIRED_REGISTRATION_ANGLES,
    SAME_PERSON_ANGLE_THRESHOLD,
    analyze_human_face,
    compare_encodings,
    compute_average_embedding,
    decode_image_bytes,
    evaluate_registration_angle,
    save_encoding,
)
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.security import generate_password_hash
from itsdangerous import URLSafeTimedSerializer, SignatureExpired, BadTimeSignature
from rate_limiter import get_remote_address, limiter
from services.email import EmailDeliveryError, deliver_password_reset_email


auth_bp = Blueprint('auth', __name__)

EMAIL_REGEX = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'

# Server-side multi-angle live face capture sessions for registration
registration_face_sessions = {}
registration_face_sessions_lock = RLock()
REGISTRATION_FACE_SESSION_TTL_SECONDS = 600
MAX_CAPTURE_FRAME_BYTES = 2 * 1024 * 1024


def _prune_expired_face_sessions(now=None):
    current_time = time.time() if now is None else now
    expired_ids = [
        sid for sid, entry in registration_face_sessions.items()
        if current_time - entry.get('updated_at', 0) > REGISTRATION_FACE_SESSION_TTL_SECONDS
    ]
    for sid in expired_ids:
        registration_face_sessions.pop(sid, None)


def _empty_face_session_summary():
    return {
        'required_angles': list(REQUIRED_REGISTRATION_ANGLES),
        'captured_angles': [],
        'remaining_angles': list(REQUIRED_REGISTRATION_ANGLES),
        'next_angle': REQUIRED_REGISTRATION_ANGLES[0],
        'completed': False,
    }


def _face_session_summary(face_session):
    if not isinstance(face_session, dict):
        return _empty_face_session_summary()
    captures = face_session.get('captures', {})
    captured = [angle for angle in REQUIRED_REGISTRATION_ANGLES if angle in captures]
    remaining = [angle for angle in REQUIRED_REGISTRATION_ANGLES if angle not in captures]
    return {
        'required_angles': list(REQUIRED_REGISTRATION_ANGLES),
        'captured_angles': captured,
        'remaining_angles': remaining,
        'next_angle': remaining[0] if remaining else None,
        'completed': len(remaining) == 0,
    }


def _get_registration_face_session():
    sid = session.get('registration_face_session_id')
    if not isinstance(sid, str) or not sid:
        return None, None
    with registration_face_sessions_lock:
        _prune_expired_face_sessions()
        entry = registration_face_sessions.get(sid)
        if not isinstance(entry, dict):
            return None, None
        return sid, entry


def _clear_registration_face_session():
    sid = session.pop('registration_face_session_id', None)
    if isinstance(sid, str) and sid:
        with registration_face_sessions_lock:
            registration_face_sessions.pop(sid, None)


def allowed_file(filename):
    """Check if uploaded file extension is in ALLOWED_EXTENSIONS."""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in current_app.config['ALLOWED_EXTENSIONS']


# =================================================
# Captcha Puzzle (Updated to track type)
# =================================================
def generate_random_captcha():
    """Randomly returns EITHER a complex alphanumeric string (case-sensitive) OR a math puzzle."""
    choice = random.choice(['alphanumeric', 'math'])

    if choice == 'alphanumeric':
        upper = "ABCDEFGHJKLMNPQRSTUVWXYZ"
        lower = "abcdefghijkmnpqrstuvwxyz"
        symbols = "!@#$%&*"

        code_chars = [
            random.choice(upper),
            random.choice(lower),
            random.choice(symbols),
            random.choice(upper),
            random.choice(lower)
        ]
        random.shuffle(code_chars)
        code = "".join(code_chars)

        # Store both the exact answer and its type in session
        return code, code, 'alphanumeric'
    else:
        num1 = random.randint(1, 10)
        num2 = random.randint(1, 10)
        operator = random.choice(['+', '-', '*'])

        if operator == '-' and num1 < num2:
            num1, num2 = num2, num1
        elif operator == '*':
            num1 = random.randint(1, 5)
            num2 = random.randint(1, 5)

        if operator == '+':
            answer = num1 + num2
        elif operator == '-':
            answer = num1 - num2
        else:
            answer = num1 * num2

        question = f"{num1} {operator} {num2} = ?"
        return question, str(answer), 'math'

# ==============================================================================
# LOGIN ROUTE (UPDATED WITH CASE-SENSITIVE CAPTCHA VERIFICATION)
# ==============================================================================


@auth_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit("8 per minute", key_func=get_remote_address)
def login():
    """Login route with role validation and captcha verification."""
    if current_user.is_authenticated:
        return redirect(url_for('main.attendance'))

    if request.method == 'POST':
        user_answer = request.form.get('captcha_answer', '').strip()
        correct_answer = session.get('captcha_answer', '')
        captcha_type = session.get('captcha_type', 'math')

        # Clear captcha data from session immediately
        session.pop('captcha_answer', None)
        session.pop('captcha_type', None)

        # Validate based on type: Alphanumeric is strict case-sensitive, Math is evaluated as value
        if captcha_type == 'alphanumeric':
            is_valid = (user_answer == correct_answer)
        else:
            is_valid = (user_answer.strip() == correct_answer.strip())

        if not correct_answer or not is_valid:
            flash('Incorrect Captcha code or answer. Please try again.', 'danger')
            return redirect(url_for('auth.login'))

        selected_role = request.form.get('userRole', '').strip().lower()
        username_or_email = request.form.get('username', '').strip().lower()
        password = request.form.get('password', '')
        remember = True if request.form.get('rememberMe') else False

        user = User.query.filter(
            (func.lower(User.email) == username_or_email) |
            (func.lower(User.username) == username_or_email)
        ).first()

        if not user or not user.check_password(password):
            flash(
                'Invalid credentials. Please check your username/email and password.', 'danger')
            return redirect(url_for('auth.login'))

        if user.role.lower() != selected_role:
            if not (selected_role == 'teacher' and user.role.lower() in ['teacher', 'faculty']):
                role_label = 'Teacher / Faculty' if selected_role == 'teacher' else selected_role.capitalize()
                flash(
                    f'Account exists, but assigned role is not "{role_label}". Please select your correct login role.', 'warning')
                return redirect(url_for('auth.login'))

        if not user.is_active:
            flash(
                'Your account has been deactivated. Please contact the administrator.', 'warning')
            return redirect(url_for('auth.login'))

        login_user(user, remember=remember)
        flash(f'Welcome back, {user.username}!', 'success')
        return redirect(url_for('main.attendance'))

    # Initial GET Request
    question, answer, c_type = generate_random_captcha()
    session['captcha_answer'] = answer
    session['captcha_type'] = c_type
    return render_template('login.html', captcha_question=question)


@auth_bp.route('/refresh-captcha', methods=['GET'])
def refresh_captcha():
    """Refreshes the captcha question, answer, and type."""
    question, answer, c_type = generate_random_captcha()
    session['captcha_answer'] = answer
    session['captcha_type'] = c_type
    return jsonify({'captcha': question})
# def login():
#     if current_user.is_authenticated:
#         return redirect(url_for('main.attendance'))

#     if request.method == 'POST':
#         # 1. Capture Form Inputs
#         selected_role = request.form.get('userRole', '').strip().lower()
#         username_or_email = request.form.get('username', '').strip().lower()
#         password = request.form.get('password', '')
#         remember = True if request.form.get('rememberMe') else False

#         # 2. Query User by Email or Username (Case-Insensitive)
#         user = User.query.filter(
#             (func.lower(User.email) == username_or_email) |
#             (func.lower(User.username) == username_or_email)
#         ).first()

#         # 3. Credential Check
#         if not user or not user.check_password(password):
#             flash(
#                 'Invalid credentials. Please check your username/email and password.', 'danger')
#             return redirect(url_for('auth.login'))

#         # 4. Role Match Check
#         if user.role.lower() != selected_role:
#             if not (selected_role == 'teacher' and user.role.lower() in ['teacher', 'faculty']):
#                 role_label = 'Teacher / Faculty' if selected_role == 'teacher' else selected_role.capitalize()
#                 flash(
#                     f'Account exists, but assigned role is not "{role_label}". Please select your correct login role.', 'warning')
#                 return redirect(url_for('auth.login'))

#         # 5. Account Deactivation Check
#         if not user.is_active:
#             flash(
#                 'Your account has been deactivated. Please contact the administrator.', 'warning')
#             return redirect(url_for('auth.login'))

#         # 6. Authenticate User
#         login_user(user, remember=remember)
#         flash(f'Welcome back, {user.username}!', 'success')
#         return redirect(url_for('main.attendance'))

#     return render_template('login.html')


# ==============================================================================
# REGISTER ROUTE
# ==============================================================================
@auth_bp.route('/register', methods=['GET', 'POST'])
@limiter.limit("5 per minute", key_func=get_remote_address)
def register():
    if request.method == 'POST':
        role = request.form.get('role')
        allowed_roles = {'student', 'teacher', 'faculty', 'staff'}
        if role not in allowed_roles:
            flash('Invalid registration role. Please choose a supported role.', 'danger')
            return redirect(url_for('auth.register', step=1))

        username = request.form.get('username', '').strip().lower()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        # Shared Demographics
        full_name = request.form.get('full_name', '').strip()
        gender = request.form.get('gender')
        dob_str = request.form.get('dob', '').strip()
        mobile_no = request.form.get('mobile_no', '').strip()
        father_name = request.form.get('father_name', '').strip()
        mother_name = request.form.get('mother_name', '').strip()
        city = request.form.get('city', '').strip()
        state = request.form.get('state', '').strip()
        pin_code = request.form.get('pincode', '').strip()
        address = request.form.get('address', '').strip()

        # Capture dynamic FK IDs instead of strings
        current_draft = {
            'role': role,
            'username': username,
            'email': email,
            'full_name': full_name,
            'gender': gender,
            'dob': dob_str,
            'mobile_no': mobile_no,
            'father_name': father_name,
            'mother_name': mother_name,
            'city': city,
            'state': state,
            'pincode': pin_code,
            'address': address,
            'roll_no': request.form.get('roll_no', '').strip(),
            'admission_no': request.form.get('admission_no', '').strip(),
            'course_id': request.form.get('course_id', ''),
            'session': request.form.get('session', ''),
            'student_qualification': request.form.get('student_qualification', '').strip(),
            'employee_id': request.form.get('employee_id', '').strip(),
            'designation': request.form.get('designation', '').strip(),
            'department_id': request.form.get('department_id', ''),
            'faculty_qualification': request.form.get('faculty_qualification', '').strip()
        }

        # 1. Case-Insensitive Duplicate Verification
        existing_user = User.query.filter(
            (func.lower(User.email) == email) | (
                func.lower(User.username) == username)
        ).first()

        if existing_user:
            session['registration_draft'] = current_draft
            flash('Username or Email is already registered.', 'warning')
            return redirect(url_for('auth.register', step=1))

        if password != confirm_password:
            session['registration_draft'] = current_draft
            flash('Passwords do not match.', 'danger')
            return redirect(url_for('auth.register', step=1))

        # 2. Date of Birth Validation
        dob = None
        if dob_str:
            try:
                dob = datetime.strptime(dob_str, '%Y-%m-%d').date()
                today = date.today()
                age = today.year - dob.year - \
                    ((today.month, today.day) < (dob.month, dob.day))

                if dob >= today:
                    session['registration_draft'] = current_draft
                    flash('Date of birth cannot be today or in the future.', 'danger')
                    return redirect(url_for('auth.register', step=2))

                if age < 17:
                    session['registration_draft'] = current_draft
                    flash(
                        f'Registration rejected: Minimum required age is 17 years (Calculated age: {age}).', 'danger')
                    return redirect(url_for('auth.register', step=2))

            except ValueError:
                session['registration_draft'] = current_draft
                flash(
                    'Invalid Date of Birth format. Please select a valid date.', 'danger')
                return redirect(url_for('auth.register', step=2))

        # 3. Verified Multi-Angle Live Human Face Capture
        face_session_id, face_session = _get_registration_face_session()
        face_summary = _face_session_summary(face_session)
        if not face_session_id or not face_session or not face_summary['completed']:
            session['registration_draft'] = current_draft
            flash(
                'Please complete the live multi-angle human face capture (Front, Left, Right, Up, Down) before submitting.',
                'danger',
            )
            return redirect(url_for('auth.register', step=4))

        captures = face_session['captures']
        safe_username = secure_filename(username) or f"user_{secrets.token_hex(6)}"
        front_filename = f"{safe_username}_front.jpg"
        faces_dir = current_app.config['UPLOAD_FOLDER_FACES']
        encodings_dir = current_app.config['UPLOAD_FOLDER_ENCODINGS']
        angles_dir = os.path.join(faces_dir, 'angles', safe_username)
        face_img_path = os.path.join(faces_dir, front_filename)
        enc_filename = f"{safe_username}_encoding.npy"
        encoding_file_path = os.path.join(encodings_dir, enc_filename)

        try:
            os.makedirs(faces_dir, exist_ok=True)
            os.makedirs(encodings_dir, exist_ok=True)
            os.makedirs(angles_dir, exist_ok=True)

            embedding = compute_average_embedding(
                [captures[angle]['embedding'] for angle in REQUIRED_REGISTRATION_ANGLES]
            )
            with open(face_img_path, 'wb') as front_file:
                front_file.write(captures['front']['image_bytes'])

            for angle in REQUIRED_REGISTRATION_ANGLES:
                angle_path = os.path.join(angles_dir, f"{angle}.jpg")
                with open(angle_path, 'wb') as angle_file:
                    angle_file.write(captures[angle]['image_bytes'])

            save_encoding(encoding_file_path, embedding)
        except Exception as err:
            if os.path.exists(face_img_path):
                os.remove(face_img_path)
            if os.path.exists(encoding_file_path):
                os.remove(encoding_file_path)
            if os.path.exists(angles_dir):
                shutil.rmtree(angles_dir, ignore_errors=True)
            current_app.logger.exception('Failed to save multi-angle face enrollment files.')
            session['registration_draft'] = current_draft
            flash(f'Could not process captured face images: {str(err)}', 'danger')
            return redirect(url_for('auth.register', step=4))

        # 4. Database Transaction
        try:
            new_user = User(
                username=username,
                email=email,
                role=role
            )
            new_user.set_password(password)
            db.session.add(new_user)
            db.session.flush()

            if role == 'student':
                # Convert the course ID to an integer securely
                course_val = int(current_draft['course_id']) if current_draft.get(
                    'course_id') and current_draft['course_id'].isdigit() else None

                student_profile = Student(
                    student_id=new_user.id,
                    roll_no=current_draft['roll_no'],
                    admission_no=current_draft['admission_no'],
                    full_name=full_name,
                    gender=gender,
                    dob=dob,
                    course_id=course_val,
                    session=current_draft['session'],
                    mobile_no=mobile_no,
                    father_name=father_name,
                    mother_name=mother_name,
                    city=city,
                    state=state,
                    pin_code=pin_code,
                    address=address,
                    last_qualification=current_draft['student_qualification'],
                    photo_path=face_img_path,
                    encoding_path=encoding_file_path
                )
                db.session.add(student_profile)

            elif role in ['teacher', 'faculty', 'staff']:
                # Convert the department ID to an integer securely
                dept_val = int(current_draft['department_id']) if current_draft.get(
                    'department_id') and current_draft['department_id'].isdigit() else None

                faculty_profile = FacultyStaff(
                    staff_id=new_user.id,
                    employee_id=current_draft['employee_id'],
                    full_name=full_name,
                    gender=gender,
                    dob=dob,
                    department_id=dept_val,
                    designation=current_draft['designation'],
                    mobile_no=mobile_no,
                    father_name=father_name,
                    mother_name=mother_name,
                    city=city,
                    state=state,
                    pin_code=pin_code,
                    address=address,
                    qualification=current_draft['faculty_qualification'],
                    photo_path=face_img_path,
                    encoding_path=encoding_file_path
                )
                db.session.add(faculty_profile)

            db.session.commit()
            _clear_registration_face_session()
            session.pop('registration_draft', None)
            flash('Registration completed successfully! Please sign in.', 'success')
            return redirect(url_for('auth.login'))

        except SQLAlchemyError as err:
            db.session.rollback()
            if os.path.exists(face_img_path):
                os.remove(face_img_path)
            if os.path.exists(encoding_file_path):
                os.remove(encoding_file_path)
            if os.path.exists(angles_dir):
                shutil.rmtree(angles_dir, ignore_errors=True)
            session['registration_draft'] = current_draft
            flash(
                f'An error occurred during registration: {str(err)}', 'danger')
            return redirect(url_for('auth.register'))

    # Retrieve draft data and fetch the lists to populate HTML dropdowns
    draft_data = session.pop('registration_draft', None)
    departments = Department.query.order_by(Department.name).all()
    courses = Course.query.order_by(Course.name).all()
    _, face_session = _get_registration_face_session()
    face_capture_summary = _face_session_summary(face_session)

    return render_template(
        'register.html',
        draft_data=draft_data,
        departments=departments,
        courses=courses,
        face_capture_summary=face_capture_summary,
    )


# ==============================================================================
# LIVE MULTI-ANGLE HUMAN FACE REGISTRATION API
# ==============================================================================
@auth_bp.route('/register/face-session', methods=['POST'])
@limiter.limit("15 per minute", key_func=get_remote_address)
def start_registration_face_session():
    """Start a fresh server-side multi-angle human face enrollment session."""
    now = time.time()
    new_sid = secrets.token_urlsafe(24)
    old_sid = session.get('registration_face_session_id')
    entry = {
        'created_at': now,
        'updated_at': now,
        'captures': {},
    }
    with registration_face_sessions_lock:
        _prune_expired_face_sessions(now)
        if isinstance(old_sid, str) and old_sid:
            registration_face_sessions.pop(old_sid, None)
        registration_face_sessions[new_sid] = entry
    session['registration_face_session_id'] = new_sid

    return jsonify({
        'status': 'success',
        'message': 'Live face scan session started. Look straight ahead to capture the Front angle.',
        **_face_session_summary(entry),
    })


@auth_bp.route('/register/face-capture', methods=['POST'])
@limiter.limit("60 per minute", key_func=get_remote_address)
def capture_registration_face():
    """Validate a single live webcam frame for human face, liveness, pose angle, and identity consistency."""
    sid, face_session = _get_registration_face_session()
    if not sid or face_session is None:
        return jsonify({
            'status': 'error',
            'reason': 'session_expired',
            'message': 'Face capture session expired. Click Start Live Camera to begin again.',
            **_empty_face_session_summary(),
        }), 403

    angle = request.form.get('angle', '').strip().lower()
    if angle not in REQUIRED_REGISTRATION_ANGLES:
        return jsonify({
            'status': 'error',
            'reason': 'invalid_angle',
            'message': f'Unsupported face angle: {angle or "unknown"}.',
            **_face_session_summary(face_session),
        }), 400

    with registration_face_sessions_lock:
        summary = _face_session_summary(face_session)
        expected_angle = summary['next_angle']
        if expected_angle is None:
            return jsonify({
                'status': 'success',
                'message': 'All required face angles are already captured.',
                **summary,
            })
        if angle != expected_angle:
            return jsonify({
                'status': 'retry',
                'reason': 'out_of_order',
                'message': f'Please capture the {expected_angle.capitalize()} angle next.',
                **summary,
            })

    frame_file = request.files.get('frame')
    if not frame_file:
        return jsonify({
            'status': 'retry',
            'reason': 'missing_frame',
            'message': 'No live camera frame received. Try capturing again.',
            **_face_session_summary(face_session),
        })

    frame_bytes = frame_file.read(MAX_CAPTURE_FRAME_BYTES + 1)
    if len(frame_bytes) > MAX_CAPTURE_FRAME_BYTES:
        return jsonify({
            'status': 'error',
            'reason': 'frame_too_large',
            'message': 'Captured frame exceeds the maximum allowed size.',
            **_face_session_summary(face_session),
        }), 413

    frame_hash = hashlib.sha256(frame_bytes).hexdigest()
    with registration_face_sessions_lock:
        existing_hashes = {
            item.get('sha256') for item in face_session.get('captures', {}).values()
        }
    if frame_hash in existing_hashes:
        return jsonify({
            'status': 'retry',
            'reason': 'duplicate_frame',
            'message': 'Duplicate frame detected. Move your head to the requested angle and capture a live frame.',
            **_face_session_summary(face_session),
        })

    try:
        from routes.main import load_system_settings
        ai_settings = load_system_settings()
        image = decode_image_bytes(frame_bytes)
        analysis = analyze_human_face(
            image,
            require_liveness=True,
            min_det_score=ai_settings['min_human_det_score'],
            liveness_threshold=ai_settings['liveness_threshold'],
        )
    except HumanFaceValidationError as error:
        return jsonify({
            'status': 'retry',
            'reason': 'human_face',
            'message': str(error),
            **_face_session_summary(face_session),
        })
    except FaceLivenessError:
        return jsonify({
            'status': 'error',
            'reason': 'liveness',
            'message': (
                'Live human face could not be confirmed. Printed photos, phone screens, '
                'and static images are not allowed.'
            ),
            **_face_session_summary(face_session),
        }), 403
    except FaceAnalysisError:
        current_app.logger.exception('Registration human-face analysis failed.')
        return jsonify({
            'status': 'error',
            'reason': 'engine',
            'message': 'Face analysis service is currently unavailable. Please try again shortly.',
            **_face_session_summary(face_session),
        }), 503

    with registration_face_sessions_lock:
        # Re-verify session is still valid and angle matches expected next step
        current_sid, current_session = _get_registration_face_session()
        if current_sid != sid or current_session is None:
            return jsonify({
                'status': 'error',
                'reason': 'session_expired',
                'message': 'Face capture session expired. Click Start Live Camera to begin again.',
                **_empty_face_session_summary(),
            }), 403

        summary = _face_session_summary(current_session)
        if angle != summary['next_angle']:
            return jsonify({
                'status': 'retry',
                'reason': 'out_of_order',
                'message': f'Please capture the {(summary["next_angle"] or "front").capitalize()} angle next.',
                **summary,
            })

        baseline = current_session['captures'].get('front')
        angle_valid, angle_message = evaluate_registration_angle(
            angle,
            analysis['yaw'],
            analysis['pitch'],
            baseline=baseline,
        )
        if not angle_valid:
            return jsonify({
                'status': 'retry',
                'reason': 'angle',
                'message': angle_message,
                'yaw': round(analysis['yaw'], 3),
                'pitch': round(analysis['pitch'], 3),
                **summary,
            })

        if angle != 'front' and baseline is not None:
            same_person_threshold = ai_settings['same_person_angle_threshold']
            same_person, _similarity = compare_encodings(
                baseline['embedding'],
                analysis['embedding'],
                same_person_threshold,
            )
            if not same_person:
                return jsonify({
                    'status': 'retry',
                    'reason': 'identity_mismatch',
                    'message': (
                        'Face does not match the person captured in the Front angle. '
                        'Please keep the same person in front of the camera.'
                    ),
                    **summary,
                })

        current_session['captures'][angle] = {
            'image_bytes': frame_bytes,
            'embedding': analysis['embedding'],
            'yaw': analysis['yaw'],
            'pitch': analysis['pitch'],
            'det_score': analysis['det_score'],
            'live_score': analysis['live_score'],
            'sha256': frame_hash,
            'captured_at': time.time(),
        }
        current_session['updated_at'] = time.time()
        updated_summary = _face_session_summary(current_session)

    return jsonify({
        'status': 'success',
        'angle': angle,
        'message': (
            'All 5 live human face angles captured and verified!'
            if updated_summary['completed']
            else angle_message
        ),
        'det_score': round(analysis['det_score'], 3),
        'live_score': (
            round(analysis['live_score'], 3)
            if analysis['live_score'] is not None
            else None
        ),
        'yaw': round(analysis['yaw'], 3),
        'pitch': round(analysis['pitch'], 3),
        **updated_summary,
    })


@auth_bp.route('/register/face-reset', methods=['POST'])
@limiter.limit("15 per minute", key_func=get_remote_address)
def reset_registration_face_session():
    """Clear any captured live registration angles for the current browser session."""
    _clear_registration_face_session()
    return jsonify({
        'status': 'success',
        'message': 'Captured face angles cleared. Start again from Front.',
        **_empty_face_session_summary(),
    })


@auth_bp.route('/register/face-preview/<angle>', methods=['GET'])
def preview_registration_face_angle(angle):
    """Serve a session-scoped thumbnail preview for an already-verified captured angle."""
    angle_key = (angle or '').strip().lower()
    if angle_key not in REQUIRED_REGISTRATION_ANGLES:
        return '', 404
    _, face_session = _get_registration_face_session()
    if not face_session:
        return '', 404
    capture = face_session.get('captures', {}).get(angle_key)
    if not capture or not capture.get('image_bytes'):
        return '', 404
    response = Response(capture['image_bytes'], mimetype='image/jpeg')
    response.headers['Cache-Control'] = 'no-store'
    return response


# ==============================================================================
# SECURE AJAX USERNAME & EMAIL AVAILABILITY CHECK
# ==============================================================================
@auth_bp.route('/check-availability', methods=['POST'])
def check_availability():
    csrf_token = request.headers.get('X-CSRFToken')
    try:
        validate_csrf(csrf_token)
    except ValidationError:
        return jsonify({'valid': False, 'errors': {'csrf': 'CSRF token is missing or invalid.'}}), 400

    if not request.is_json:
        return jsonify({'valid': False, 'errors': {'request': 'Invalid payload type. Expected JSON.'}}), 400

    data = request.get_json() or {}
    username = str(data.get('username', '')).strip().lower()
    email = str(data.get('email', '')).strip().lower()

    errors = {}

    if username:
        if not re.match(r'^[a-zA-Z0-9_]{3,30}$', username):
            errors['username'] = 'Username must be 3-30 characters long (letters, numbers, underscores).'
        else:
            existing_user = User.query.filter(
                func.lower(User.username) == username).first()
            if existing_user:
                errors['username'] = 'Username is already taken.'

    if email:
        if not re.match(EMAIL_REGEX, email):
            errors[
                'email'] = 'Invalid email format. Please include a valid domain extension (e.g., .com, .ac.in).'
        else:
            existing_email = User.query.filter(
                func.lower(User.email) == email).first()
            if existing_email:
                errors['email'] = 'Email address is already registered.'

    if errors:
        return jsonify({'valid': False, 'errors': errors}), 400

    return jsonify({'valid': True})


# ==============================================================================
# LOGOUT ROUTE
# ==============================================================================
@auth_bp.route('/logout')
@login_required
def logout():
    logout_user()
    flash('You have been signed out successfully.', 'info')
    return redirect(url_for('auth.login'))


@auth_bp.route('/extend-session', methods=['POST'])
@login_required
def extend_session():
    """Refresh the authenticated session after an explicit user action."""
    session.permanent = True
    session.modified = True
    return jsonify({'status': 'success', 'message': 'Your session has been extended.'})


# Helper function to get the serializer
def get_reset_serializer():
    # Uses your app's SECRET_KEY to encrypt the token
    return URLSafeTimedSerializer(current_app.config['SECRET_KEY'])


@auth_bp.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit("5 per minute", key_func=get_remote_address)
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip().lower()
        if not email:
            flash('Please enter your email address.', 'danger')
            return render_template('forgot_password.html', email=email)

        user = User.query.filter_by(email=email).first()
        if user is None:
            flash('Email address not found. Please check it and try again.', 'danger')
            return render_template('forgot_password.html', email=email)

        # Generate a secure token valid for 3600 seconds (1 hour).
        s = get_reset_serializer()
        token = s.dumps(user.email, salt='password-reset-salt')

        reset_path = url_for('auth.reset_password', token=token)
        reset_link = f"{current_app.config['PUBLIC_BASE_URL']}{reset_path}"

        try:
            delivery_mode = deliver_password_reset_email(user.email, reset_link)
        except EmailDeliveryError:
            current_app.logger.exception(
                'Password reset email delivery failed.'
            )
            flash(
                'Unable to send password reset instructions right now. '
                'Please try again later.',
                'danger',
            )
            return render_template('forgot_password.html', email=email)

        if delivery_mode == 'console':
            message = (
                'Password reset instructions for your registered email were '
                'generated. Please check the application console for the link.'
            )
        elif delivery_mode == 'both':
            message = (
                'Password reset instructions have been sent to your registered '
                'email address. Please check your inbox. A development preview '
                'is also available in the console.'
            )
        else:
            message = (
                'Password reset instructions have been sent to your registered '
                'email address. Please check your inbox.'
            )
        flash(message, 'success')
        return redirect(url_for('auth.login'))

    return render_template('forgot_password.html')


@auth_bp.route('/reset-password/<token>', methods=['GET', 'POST'])
@limiter.limit("5 per minute", key_func=get_remote_address)
def reset_password(token):
    s = get_reset_serializer()
    try:
        # Try to decode the token. max_age=3600 means it expires in 1 hour.
        email = s.loads(token, salt='password-reset-salt', max_age=3600)
    except SignatureExpired:
        flash('The password reset link has expired. Please request a new one.', 'danger')
        return redirect(url_for('auth.forgot_password'))
    except BadTimeSignature:
        flash('Invalid password reset link.', 'danger')
        return redirect(url_for('auth.forgot_password'))

    # If we get here, the token is valid! Find the user.
    user = User.query.filter_by(email=email).first()
    if not user:
        flash('User not found.', 'danger')
        return redirect(url_for('auth.login'))

    if request.method == 'POST':
        new_password = request.form.get('new_password')
        confirm_password = request.form.get('confirm_password')

        if not new_password or new_password != confirm_password:
            flash('Passwords do not match.', 'danger')
            return render_template('reset_password.html', token=token)

        # Hash the new password through the model so password metadata is updated too.
        try:
            user.set_password(new_password)
            create_notification(
                user_id=user.id,
                category='security',
                title='Password reset completed',
                message='Your account password was reset successfully.',
            )
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            flash('Unable to reset the password right now. Please try again.', 'danger')
            return render_template('reset_password.html', token=token)

        flash('Your password has been reset successfully! You can now log in.', 'success')
        return redirect(url_for('auth.login'))

    return render_template('reset_password.html', token=token)


# ==============================================================================
# ERROR HANDLERS
# ==============================================================================
@auth_bp.errorhandler(404)
def page_not_found(_e):
    flash('The page you requested was not found. Please sign in to continue.', 'warning')
    return redirect(url_for('auth.login'))


@auth_bp.errorhandler(500)
def internal_server_error(_e):
    return render_template('500.html'), 500


@auth_bp.errorhandler(403)
def forbidden(_e):
    flash('Please sign in with an authorized account to continue.', 'warning')
    return redirect(url_for('auth.login'))
