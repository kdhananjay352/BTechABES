# Purpose: Face embedding, image validation, and liveness helpers.
# References: used by routes/auth.py, routes/main.py, and import_image_users.py.

import os
import numpy as np
import cv2

face_app = None

# Default AI recognition & anti-spoof thresholds (overridable via Admin System Settings)
DEFAULT_AI_THRESHOLD = 0.55
DEFAULT_SAME_PERSON_ANGLE_THRESHOLD = 0.50
DEFAULT_LIVENESS_THRESHOLD = 0.85
DEFAULT_MIN_HUMAN_DET_SCORE = 0.68

# Multi-angle live human face registration constants
REQUIRED_REGISTRATION_ANGLES = ('front', 'left', 'right', 'up', 'down')
MIN_FRAME_WIDTH = 240
MIN_FRAME_HEIGHT = 180
MIN_HUMAN_DET_SCORE = DEFAULT_MIN_HUMAN_DET_SCORE
MIN_FACE_SIZE_PX = 80
MIN_FACE_HEIGHT_RATIO = 0.15
MIN_FACE_ASPECT_RATIO = 0.50
MAX_FACE_ASPECT_RATIO = 1.45
MIN_EYE_DISTANCE_PX = 20.0
MIN_MOUTH_WIDTH_RATIO = 0.35
MAX_MOUTH_WIDTH_RATIO = 2.20
MIN_FACE_BRIGHTNESS = 35.0
MAX_FACE_BRIGHTNESS = 235.0
MIN_FACE_SHARPNESS = 20.0
SAME_PERSON_ANGLE_THRESHOLD = DEFAULT_SAME_PERSON_ANGLE_THRESHOLD

FRONT_MAX_ABS_YAW = 0.25
FRONT_MIN_PITCH = 0.32
FRONT_MAX_PITCH = 0.82
ANGLE_YAW_TURN_THRESHOLD = 0.14
ANGLE_PITCH_TURN_THRESHOLD = 0.08
ANGLE_CROSS_AXIS_MAX_DRIFT = 0.25


class FaceAnalysisError(RuntimeError):
    """Raised when the face-analysis engine cannot process a camera frame."""


class FaceLivenessError(FaceAnalysisError):
    """Raised when InsightFace does not confirm that a face is live."""


class HumanFaceValidationError(FaceAnalysisError):
    """Raised when a frame fails human-face, quality, or single-face checks."""


def get_face_app():
    """Initialize the face engine only when a face operation is requested."""
    global face_app
    if face_app is None:
        from insightface.app import FaceAnalysis

        face_app = FaceAnalysis(
            name='buffalo_l',
            addons=['liveness'],
            liveness_mode='observe',
            liveness_threshold=DEFAULT_LIVENESS_THRESHOLD,
            providers=['CPUExecutionProvider'],
        )
        face_app.prepare(ctx_id=0, det_size=(640, 640))
    return face_app


def _require_live_face(face, liveness_threshold=None):
    liveness = getattr(face, 'liveness', None)
    if liveness is None:
        raise FaceAnalysisError('InsightFace did not return a liveness result.')
    if getattr(liveness, 'status', None) != 'ok':
        raise FaceLivenessError('InsightFace did not confirm a live face.')

    if liveness_threshold is not None:
        live_score = getattr(liveness, 'live_score', None)
        if live_score is not None and np.isfinite(live_score):
            if float(live_score) < float(liveness_threshold):
                raise FaceLivenessError(
                    f'Liveness score ({float(live_score):.3f}) is below the required threshold '
                    f'({float(liveness_threshold):.2f}).'
                )
            return

    if getattr(liveness, 'is_live', None) is not True:
        raise FaceLivenessError('InsightFace did not confirm a live face.')


def extract_face_encoding(image_path, require_liveness=False, liveness_threshold=None):
    """Reads image from path, detects face, and returns feature vector embedding."""
    if not os.path.exists(image_path):
        return None

    img = cv2.imread(image_path)  # pylint: disable=no-member
    if img is None:
        return None

    try:
        faces = get_face_app().get(img)
    except Exception as error:
        if require_liveness:
            raise FaceAnalysisError('Unable to analyze face liveness.') from error
        print(f"Face engine unavailable: {error}")
        return None
    if len(faces) != 1:
        return None

    if require_liveness:
        _require_live_face(faces[0], liveness_threshold=liveness_threshold)

    return faces[0].embedding


def estimate_face_yaw(image: np.ndarray, liveness_threshold=None) -> float | None:
    """Estimate horizontal head turn from normalized eye and nose landmarks."""
    try:
        faces = get_face_app().get(image)
    except Exception as error:
        raise FaceAnalysisError('Unable to analyze the liveness frame.') from error

    if len(faces) != 1:
        return None

    _require_live_face(faces[0], liveness_threshold=liveness_threshold)

    keypoints = getattr(faces[0], 'kps', None)
    if keypoints is None:
        return None

    try:
        points = np.asarray(keypoints, dtype=np.float32)
    except (TypeError, ValueError) as error:
        raise FaceAnalysisError('The face engine returned invalid landmarks.') from error
    if points.shape != (5, 2) or not np.isfinite(points).all():
        return None

    eye_distance = float(np.linalg.norm(points[0] - points[1]))
    if not np.isfinite(eye_distance) or eye_distance < 1:
        return None

    eye_midpoint_x = float((points[0, 0] + points[1, 0]) / 2)
    nose_x = float(points[2, 0])
    return (nose_x - eye_midpoint_x) / eye_distance


def save_encoding(filepath, embedding):
    """Saves feature vector array to disk as a binary .npy file."""
    os.makedirs(os.path.dirname(filepath), exist_ok=True)
    np.save(filepath, embedding)


def load_encoding(filepath):
    """Loads saved feature vector array from disk."""
    if os.path.exists(filepath):
        return np.load(filepath)
    return None


def compare_encodings(known_embedding, candidate_embedding, threshold=DEFAULT_AI_THRESHOLD):
    """Computes cosine similarity between two feature vectors."""
    if known_embedding is None or candidate_embedding is None:
        return False, 0.0

    dot_product = np.dot(known_embedding, candidate_embedding)
    norm_a = np.linalg.norm(known_embedding)
    norm_b = np.linalg.norm(candidate_embedding)

    if norm_a == 0 or norm_b == 0:
        return False, 0.0

    similarity = dot_product / (norm_a * norm_b)
    return similarity >= threshold, float(similarity)


def check_duplicate_face(candidate_embedding, encodings_folder, threshold=DEFAULT_AI_THRESHOLD):
    """
    Checks if candidate_embedding matches any existing .npy file in encodings_folder.
    Returns (is_duplicate, matched_filename).
    """
    if candidate_embedding is None or not os.path.exists(encodings_folder):
        return False, None

    for file_name in os.listdir(encodings_folder):
        if file_name.endswith('.npy'):
            file_path = os.path.join(encodings_folder, file_name)
            known_embedding = load_encoding(file_path)
            if known_embedding is not None:
                is_match, similarity = compare_encodings(
                    known_embedding, candidate_embedding, threshold)
                if is_match:
                    return True, file_name

    return False, None


def decode_image_bytes(image_bytes):
    """Decode raw JPEG/PNG bytes into a BGR OpenCV image array."""
    if not image_bytes:
        raise HumanFaceValidationError('Empty camera frame received. Please capture again.')
    buffer = np.frombuffer(image_bytes, dtype=np.uint8)
    image = cv2.imdecode(buffer, cv2.IMREAD_COLOR)  # pylint: disable=no-member
    if image is None or image.ndim != 3 or image.shape[2] != 3:
        raise HumanFaceValidationError('Invalid image data. Use the live camera to capture your face.')
    height, width = image.shape[:2]
    if width < MIN_FRAME_WIDTH or height < MIN_FRAME_HEIGHT:
        raise HumanFaceValidationError(
            f'Camera frame resolution is too low ({width}x{height}). Move to a clearer camera feed.'
        )
    return image


def _validate_human_face_geometry(face, image_shape, min_det_score=None):
    """Verify bbox, detection score, and 5-point landmarks match a human face."""
    img_h, img_w = image_shape[:2]
    det_floor = MIN_HUMAN_DET_SCORE if min_det_score is None else float(min_det_score)

    det_score = getattr(face, 'det_score', None)
    if det_score is None or not np.isfinite(det_score) or float(det_score) < det_floor:
        raise HumanFaceValidationError(
            'Only a clear human face is allowed. Objects, animals, drawings, and low-confidence detections are rejected.'
        )

    bbox_raw = getattr(face, 'bbox', None)
    if bbox_raw is None:
        raise HumanFaceValidationError('Could not verify human face boundaries. Please face the camera clearly.')
    try:
        bbox = np.asarray(bbox_raw, dtype=np.float32).reshape(-1)
    except (TypeError, ValueError) as error:
        raise HumanFaceValidationError('Invalid face boundary data returned by engine.') from error
    if bbox.shape != (4,) or not np.isfinite(bbox).all():
        raise HumanFaceValidationError('Invalid face boundary coordinates detected.')

    x1, y1, x2, y2 = float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])
    face_w = x2 - x1
    face_h = y2 - y1
    if face_w < MIN_FACE_SIZE_PX or face_h < MIN_FACE_SIZE_PX or (face_h / img_h) < MIN_FACE_HEIGHT_RATIO:
        raise HumanFaceValidationError(
            'Move closer to the camera so your human face fills more of the oval guide.'
        )

    aspect_ratio = face_w / face_h
    if aspect_ratio < MIN_FACE_ASPECT_RATIO or aspect_ratio > MAX_FACE_ASPECT_RATIO:
        raise HumanFaceValidationError(
            'Detected region proportions do not match a human face. Keep only your face inside the oval guide.'
        )

    # Clamp to image boundaries for quality checks
    cx1 = max(0, min(int(round(x1)), img_w - 1))
    cy1 = max(0, min(int(round(y1)), img_h - 1))
    cx2 = max(cx1 + 1, min(int(round(x2)), img_w))
    cy2 = max(cy1 + 1, min(int(round(y2)), img_h))

    keypoints = getattr(face, 'kps', None)
    if keypoints is None:
        raise HumanFaceValidationError('Could not detect human facial landmarks (eyes, nose, mouth).')
    try:
        points = np.asarray(keypoints, dtype=np.float32)
    except (TypeError, ValueError) as error:
        raise HumanFaceValidationError('Invalid facial landmarks returned by engine.') from error
    if points.shape != (5, 2) or not np.isfinite(points).all():
        raise HumanFaceValidationError('Human facial landmarks are incomplete. Keep your full face visible.')

    left_eye, right_eye, nose, left_mouth, right_mouth = points
    eye_distance = float(np.linalg.norm(left_eye - right_eye))
    if not np.isfinite(eye_distance) or eye_distance < MIN_EYE_DISTANCE_PX:
        raise HumanFaceValidationError(
            'Face is too small or too far away to confirm human facial features.'
        )

    if abs(float(left_eye[1] - right_eye[1])) > 0.65 * eye_distance:
        raise HumanFaceValidationError(
            'Keep your head upright inside the oval guide (avoid tilting sideways).'
        )

    if float(right_eye[0]) <= float(left_eye[0]):
        raise HumanFaceValidationError(
            'Could not verify valid human eye alignment. Face the camera directly.'
        )

    mouth_width = float(np.linalg.norm(right_mouth - left_mouth))
    if (
        float(right_mouth[0]) <= float(left_mouth[0])
        or mouth_width < MIN_MOUTH_WIDTH_RATIO * eye_distance
        or mouth_width > MAX_MOUTH_WIDTH_RATIO * eye_distance
    ):
        raise HumanFaceValidationError(
            'Could not verify valid human mouth proportions. Keep your full face visible and unobstructed.'
        )

    eye_mid_x = float((left_eye[0] + right_eye[0]) / 2.0)
    eye_mid_y = float((left_eye[1] + right_eye[1]) / 2.0)
    mouth_mid_y = float((left_mouth[1] + right_mouth[1]) / 2.0)
    vertical_span = mouth_mid_y - eye_mid_y

    if vertical_span <= 0 or vertical_span < 0.45 * eye_distance or vertical_span > 2.4 * eye_distance:
        raise HumanFaceValidationError(
            'Detected proportions do not match a clear human face. Please look at the camera without obstructions.'
        )

    nose_x = float(nose[0])
    nose_y = float(nose[1])
    if (
        abs(nose_x - eye_mid_x) > 1.2 * eye_distance
        or nose_y < eye_mid_y - 0.15 * vertical_span
        or nose_y > mouth_mid_y + 0.15 * vertical_span
    ):
        raise HumanFaceValidationError(
            'Human nose, eyes, and mouth landmarks could not be aligned clearly. Keep your face unobstructed.'
        )

    yaw = (nose_x - eye_mid_x) / eye_distance
    pitch = (nose_y - eye_mid_y) / vertical_span
    return float(det_score), [cx1, cy1, cx2, cy2], float(yaw), float(pitch)


def _validate_face_crop_quality(image, clamped_bbox):
    """Reject pitch-dark, blown-out, or severely blurry face crops."""
    x1, y1, x2, y2 = clamped_bbox
    crop = image[y1:y2, x1:x2]
    if crop.size == 0:
        raise HumanFaceValidationError('Captured face region is empty. Please center your face.')

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)  # pylint: disable=no-member
    brightness = float(np.mean(gray))
    if brightness < MIN_FACE_BRIGHTNESS:
        raise HumanFaceValidationError('Lighting is too dark. Move to a well-lit area and try again.')
    if brightness > MAX_FACE_BRIGHTNESS:
        raise HumanFaceValidationError('Image is overexposed. Reduce glare or bright backlight and try again.')

    sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())  # pylint: disable=no-member
    if sharpness < MIN_FACE_SHARPNESS:
        raise HumanFaceValidationError('Image is too blurry. Hold still for a moment and try again.')


def analyze_human_face(
    image: np.ndarray,
    require_liveness: bool = True,
    min_det_score=None,
    liveness_threshold=None,
) -> dict:
    """Validate that an image contains exactly one live human face and return pose + embedding."""
    if image is None or not isinstance(image, np.ndarray) or image.ndim != 3 or image.shape[2] != 3:
        raise HumanFaceValidationError('Invalid camera frame received.')
    img_h, img_w = image.shape[:2]
    if img_w < MIN_FRAME_WIDTH or img_h < MIN_FRAME_HEIGHT:
        raise HumanFaceValidationError(
            f'Camera frame resolution is too low ({img_w}x{img_h}).'
        )

    try:
        faces = get_face_app().get(image)
    except Exception as error:
        raise FaceAnalysisError('Unable to analyze the camera frame right now.') from error

    if len(faces) == 0:
        raise HumanFaceValidationError(
            'No human face detected. Non-human objects, animals, cartoons, and empty frames are not allowed.'
        )
    if len(faces) > 1:
        raise HumanFaceValidationError(
            'Multiple faces detected. Ensure only one human face is visible in the frame.'
        )

    face = faces[0]
    det_score, clamped_bbox, yaw, pitch = _validate_human_face_geometry(
        face, image.shape, min_det_score=min_det_score
    )
    _validate_face_crop_quality(image, clamped_bbox)

    live_score = None
    if require_liveness:
        _require_live_face(face, liveness_threshold=liveness_threshold)
        liveness = getattr(face, 'liveness', None)
        live_score_raw = getattr(liveness, 'live_score', None)
        if live_score_raw is not None and np.isfinite(live_score_raw):
            live_score = float(live_score_raw)

    embedding_raw = getattr(face, 'embedding', None)
    if embedding_raw is None:
        raise HumanFaceValidationError('Unable to extract facial features from this frame.')
    try:
        embedding = np.asarray(embedding_raw, dtype=np.float32).reshape(-1)
    except (TypeError, ValueError) as error:
        raise HumanFaceValidationError('Invalid facial feature vector returned by engine.') from error
    norm = float(np.linalg.norm(embedding))
    if embedding.size == 0 or not np.isfinite(embedding).all() or norm == 0.0:
        raise HumanFaceValidationError('Could not extract valid human facial features. Try again.')

    return {
        'embedding': embedding / norm,
        'yaw': yaw,
        'pitch': pitch,
        'det_score': det_score,
        'live_score': live_score,
        'bbox': clamped_bbox,
    }


def evaluate_registration_angle(angle: str, yaw: float, pitch: float, baseline=None):
    """Check whether (yaw, pitch) satisfies the requested enrollment angle.

    Returns (is_valid, feedback_message).
    """
    if angle == 'front':
        if abs(yaw) > FRONT_MAX_ABS_YAW:
            return False, 'Look straight ahead at the camera (center your face horizontally).'
        if pitch < FRONT_MIN_PITCH or pitch > FRONT_MAX_PITCH:
            return False, 'Keep your head level looking directly at the camera.'
        return True, 'Front angle captured!'

    if not isinstance(baseline, dict):
        return False, 'Capture your front-facing photo first.'

    yaw_delta = yaw - float(baseline['yaw'])
    pitch_delta = pitch - float(baseline['pitch'])

    if angle == 'left':
        if abs(pitch_delta) > ANGLE_CROSS_AXIS_MAX_DRIFT:
            return False, 'Keep your head level while turning left.'
        if yaw_delta > -ANGLE_YAW_TURN_THRESHOLD:
            return False, 'Turn your head slightly farther to the left.'
        return True, 'Left angle captured!'

    if angle == 'right':
        if abs(pitch_delta) > ANGLE_CROSS_AXIS_MAX_DRIFT:
            return False, 'Keep your head level while turning right.'
        if yaw_delta < ANGLE_YAW_TURN_THRESHOLD:
            return False, 'Turn your head slightly farther to the right.'
        return True, 'Right angle captured!'

    if angle == 'up':
        if abs(yaw_delta) > ANGLE_CROSS_AXIS_MAX_DRIFT:
            return False, 'Face forward while tilting your chin slightly upward.'
        if pitch_delta > -ANGLE_PITCH_TURN_THRESHOLD:
            return False, 'Tilt your head slightly more upward.'
        return True, 'Upward angle captured!'

    if angle == 'down':
        if abs(yaw_delta) > ANGLE_CROSS_AXIS_MAX_DRIFT:
            return False, 'Face forward while tilting your chin slightly downward.'
        if pitch_delta < ANGLE_PITCH_TURN_THRESHOLD:
            return False, 'Tilt your head slightly more downward.'
        return True, 'Downward angle captured!'

    return False, f'Unsupported face angle: {angle}.'


def compute_average_embedding(embeddings):
    """Compute an L2-normalized mean embedding across multiple angle captures."""
    normalized = []
    for raw in embeddings:
        vec = np.asarray(raw, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(vec))
        if vec.size == 0 or not np.isfinite(vec).all() or norm == 0.0:
            raise ValueError('All face embeddings must be finite non-zero vectors.')
        normalized.append(vec / norm)

    if not normalized:
        raise ValueError('At least one face embedding is required.')

    mean_vec = np.mean(np.stack(normalized, axis=0), axis=0).astype(np.float32)
    mean_norm = float(np.linalg.norm(mean_vec))
    if mean_norm == 0.0 or not np.isfinite(mean_norm):
        raise ValueError('Averaged face embedding is invalid.')
    return mean_vec / mean_norm
