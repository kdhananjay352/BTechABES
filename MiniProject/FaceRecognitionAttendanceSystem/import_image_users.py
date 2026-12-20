"""Import one synthetic student account for each usable face image."""

# Purpose: Optional image-import CLI; uses models.py and services/face_detection.py to enroll users.

import argparse
import hashlib
import random
import secrets
import shutil
from datetime import date, timedelta
from pathlib import Path


FIRST_NAMES = (
    "Aarav", "Aditi", "Ananya", "Arjun", "Diya", "Ishaan", "Kabir",
    "Meera", "Neha", "Rohan", "Sana", "Vihaan",
)
LAST_NAMES = (
    "Agarwal", "Bansal", "Chauhan", "Gupta", "Joshi", "Kumar",
    "Mehta", "Patel", "Sharma", "Singh", "Verma", "Yadav",
)
LOCATIONS = (
    ("Agra", "Uttar Pradesh"),
    ("Delhi", "Delhi"),
    ("Jaipur", "Rajasthan"),
    ("Kanpur", "Uttar Pradesh"),
    ("Lucknow", "Uttar Pradesh"),
    ("Noida", "Uttar Pradesh"),
    ("Patna", "Bihar"),
    ("Pune", "Maharashtra"),
)


def build_parser():
    parser = argparse.ArgumentParser(
        description=(
            "Create a synthetic student account for every image containing "
            "exactly one detectable face."
        )
    )
    parser.add_argument("image_folder", type=Path, help="Folder of JPG/PNG images")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Detect faces and report eligible images without creating accounts or files",
    )
    parser.add_argument(
        "--seed",
        type=int,
        help="Optional seed to make generated profile details repeatable",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if not args.image_folder.is_dir():
        parser.error(f"not a folder: {args.image_folder}")

    from app import app
    from config import Config
    from extensions import db
    from models import Course, Student, User
    from services.face_detection import extract_face_encoding, save_encoding
    from sqlalchemy.exc import SQLAlchemyError

    rng = random.Random(args.seed)
    supported_extensions = {
        f".{extension.lower()}" for extension in Config.ALLOWED_EXTENSIONS
    }
    image_paths = sorted(
        path
        for path in args.image_folder.rglob("*")
        if path.is_file() and path.suffix.lower() in supported_extensions
    )

    if not image_paths:
        print(f"No supported images found in {args.image_folder}")
        return 0

    with app.app_context():
        courses = Course.query.order_by(Course.id).all()
        if not courses:
            print("No courses found. Run `python seed_db.py` before importing images.")
            return 1

        created = 0
        skipped = 0
        for image_path in image_paths:
            image_hash = hashlib.sha256(image_path.read_bytes()).hexdigest()
            username = f"img_{image_hash[:24]}"

            if User.query.filter_by(username=username).first():
                print(f"SKIP already imported: {image_path}")
                skipped += 1
                continue

            embedding = extract_face_encoding(str(image_path))
            if embedding is None:
                print(f"SKIP expected exactly one detectable face: {image_path}")
                skipped += 1
                continue

            if args.dry_run:
                print(f"READY: {image_path}")
                created += 1
                continue

            first_name = rng.choice(FIRST_NAMES)
            last_name = rng.choice(LAST_NAMES)
            full_name = f"{first_name} {last_name}"
            city, state = rng.choice(LOCATIONS)
            dob = date.today() - timedelta(days=rng.randint(18 * 365, 25 * 365))
            course = rng.choice(courses)
            year = date.today().year
            photo_path = Path(Config.UPLOAD_FOLDER_FACES) / (
                f"{username}{image_path.suffix.lower()}"
            )
            encoding_path = Path(Config.UPLOAD_FOLDER_ENCODINGS) / (
                f"{username}_encoding.npy"
            )

            committed = False
            try:
                photo_path.parent.mkdir(parents=True, exist_ok=True)
                encoding_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(image_path, photo_path)
                save_encoding(str(encoding_path), embedding)

                user = User(
                    username=username,
                    email=f"{username}@example.invalid",
                    role="student",
                )
                user.set_password(secrets.token_urlsafe(32))
                db.session.add(user)
                db.session.flush()

                student = Student(
                    student_id=user.id,
                    roll_no=f"R{image_hash[:16].upper()}",
                    admission_no=f"A{image_hash[:16].upper()}",
                    full_name=full_name,
                    gender=rng.choice(("Male", "Female", "Other")),
                    dob=dob,
                    course_id=course.id,
                    session=f"{year}-{year + 4}",
                    mobile_no="0000000000",
                    father_name=f"{rng.choice(FIRST_NAMES)} {last_name}",
                    mother_name=f"{rng.choice(FIRST_NAMES)} {last_name}",
                    city=city,
                    state=state,
                    pin_code=f"{rng.randint(100000, 999999)}",
                    address=f"{rng.randint(1, 999)}, Sample Road, {city}",
                    last_qualification=rng.choice(
                        ("Senior Secondary (10+2)", "Diploma")
                    ),
                    photo_path=str(photo_path),
                    encoding_path=str(encoding_path),
                )
                db.session.add(student)
                db.session.commit()
                committed = True
                print(f"ADDED {username}: {full_name} ({image_path.name})")
                created += 1
            except SQLAlchemyError:
                db.session.rollback()
                raise
            finally:
                if not committed:
                    if photo_path.exists():
                        photo_path.unlink()
                    if encoding_path.exists():
                        encoding_path.unlink()

        label = "would be imported" if args.dry_run else "imported"
        print(f"Finished: {created} {label}, {skipped} skipped.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
