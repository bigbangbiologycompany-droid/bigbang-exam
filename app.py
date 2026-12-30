import csv
import io
import json
import os
import re
import sqlite3
from datetime import timedelta
from pathlib import Path

from flask import (
    Flask,
    Response,
    abort,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

BASE_DIR = Path(__file__).resolve().parent


def resolve_db_path() -> Path:
    raw_db = (os.environ.get("DB_PATH") or "").strip()
    if raw_db:
        p = Path(raw_db)
        return p if p.suffix == ".db" else p / "exam.db"
    raw_data_dir = (os.environ.get("DATA_DIR") or "").strip()
    if raw_data_dir:
        return Path(raw_data_dir) / "exam.db"
    tmp_dir = Path("/tmp/bigbang_data")
    if tmp_dir.parent.exists():
        return tmp_dir / "exam.db"
    return BASE_DIR / "data" / "exam.db"


DB_PATH = resolve_db_path()
DATA_DIR = DB_PATH.parent
UPLOAD_ROOT = Path((os.environ.get("UPLOAD_ROOT") or str(DATA_DIR / "uploads")).strip())

app.config["SECRET_KEY"] = (os.environ.get("SECRET_KEY") or "bigbang-biology-dev-secret-key").strip()
app.config["SESSION_COOKIE_NAME"] = "bigbang_session"
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = (
    os.environ.get("SESSION_COOKIE_SECURE", "0").strip().lower() in {"1", "true", "yes"}
)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024

ADMIN_PHONE = (os.environ.get("ADMIN_PHONE") or "09000000000").strip()
ADMIN_PASSWORD = (os.environ.get("ADMIN_PASSWORD") or "admin123").strip()
ENV_ADMIN_PASSWORD_HASH = (os.environ.get("ADMIN_PASSWORD_HASH") or "").strip()
ADMIN_PASSWORD_HASH = ENV_ADMIN_PASSWORD_HASH or generate_password_hash(ADMIN_PASSWORD)

ALLOWED_EXAM_EXTS = {".pdf", ".zip"}

DIGIT_TRANS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
PHONE_REGEX = re.compile(r"(?:\+?98|0098|0)?9\d{9}")


def normalize_phone(raw: str) -> str:
    if not raw:
        return ""
    digits = "".join(ch for ch in str(raw).translate(DIGIT_TRANS).strip() if ch.isdigit())
    if digits.startswith("0098") and len(digits) > 4:
        digits = "0" + digits[4:]
    elif digits.startswith("98") and len(digits) == 12:
        digits = "0" + digits[2:]
    if len(digits) == 10 and digits.startswith("9"):
        digits = "0" + digits
    return digits if re.fullmatch(r"09\d{9}", digits) else ""


def extract_phones_from_text(text: str) -> set[str]:
    phones: set[str] = set()
    if not text:
        return phones
    norm_text = str(text).translate(DIGIT_TRANS)
    for match in PHONE_REGEX.findall(norm_text):
        clean = normalize_phone(match)
        if clean:
            phones.add(clean)
    return phones


def _parse_optional_int(val) -> int | None:
    if val is None or val == "":
        return None
    cleaned = str(val).translate(DIGIT_TRANS).strip()
    return int(cleaned) if cleaned.isdigit() else None


def _parse_int_default(val, default: int = 0) -> int:
    parsed = _parse_optional_int(val)
    return parsed if parsed is not None else default


def _connect_sqlite() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = _connect_sqlite()
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.after_request
def add_no_cache_for_admin(response: Response) -> Response:
    if request.path.startswith("/admin"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
    return response


def _ensure_exam_files_columns(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(exam_files)").fetchall()}
    if "file_blob" not in cols:
        conn.execute("ALTER TABLE exam_files ADD COLUMN file_blob BLOB")
    if "file_mime" not in cols:
        conn.execute("ALTER TABLE exam_files ADD COLUMN file_mime TEXT DEFAULT ''")


def init_db() -> None:
    try:
        conn = _connect_sqlite()
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS students (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                full_name TEXT DEFAULT '',
                phone TEXT UNIQUE NOT NULL,
                grade_track TEXT DEFAULT '',
                password_hash TEXT DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS exams (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                price INTEGER DEFAULT 0,
                has_negative INTEGER DEFAULT 1,
                neg_ratio INTEGER DEFAULT 3,
                registered_only INTEGER DEFAULT 1,
                same_grade_only INTEGER DEFAULT 0,
                absent_access INTEGER DEFAULT 1,
                allow_edit_before_report INTEGER DEFAULT 0,
                show_answer_after INTEGER DEFAULT 1,
                in_person_exam INTEGER DEFAULT 0,
                question_mode TEXT DEFAULT 'pdf',
                start_at TEXT DEFAULT '',
                end_at TEXT DEFAULT '',
                report_access_mode TEXT DEFAULT 'scheduled',
                answer_release_at TEXT DEFAULT '',
                show_participants_count INTEGER DEFAULT 1,
                show_total_score INTEGER DEFAULT 1,
                show_rank INTEGER DEFAULT 1,
                show_highest_taraaz INTEGER DEFAULT 1,
                show_top_ranks INTEGER DEFAULT 1,
                top_ranks_count INTEGER DEFAULT 100,
                taraaz_coef INTEGER DEFAULT 1000,
                taraaz_base INTEGER DEFAULT 5000,
                question_file TEXT DEFAULT '',
                answer_key_file TEXT DEFAULT '',
                file_description TEXT DEFAULT '',
                bulk_keys TEXT DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS exam_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                file_type TEXT DEFAULT 'question',
                description TEXT DEFAULT '',
                file_path TEXT NOT NULL,
                file_blob BLOB,
                file_mime TEXT DEFAULT '',
                duration_minutes INTEGER DEFAULT 0,
                question_from INTEGER,
                question_to INTEGER,
                access_at TEXT DEFAULT '',
                is_active INTEGER DEFAULT 1,
                sort_order INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        _ensure_exam_files_columns(conn)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS enrollments (
                exam_id INTEGER NOT NULL,
                phone TEXT NOT NULL,
                PRIMARY KEY (exam_id, phone)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                exam_id INTEGER NOT NULL,
                phone TEXT NOT NULL,
                answers_text TEXT DEFAULT '',
                score REAL DEFAULT 0,
                submitted_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (exam_id, phone)
            )
            """
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


init_db()


def parse_keys_dict(bulk_keys: str) -> dict[int, int]:
    result: dict[int, int] = {}
    if not bulk_keys:
        return result
    cleaned = bulk_keys.translate(DIGIT_TRANS).replace("،", ",")
    for part in re.split(r"[\n,]+", cleaned):
        item = part.strip()
        if ":" not in item:
            continue
        q_raw, o_raw = item.split(":", 1)
        q_raw, o_raw = q_raw.strip(), o_raw.strip()
        if q_raw.isdigit() and o_raw in {"1", "2", "3", "4", "5"}:
            result[int(q_raw)] = int(o_raw)
    return result


def compute_score(exam: sqlite3.Row, answers_text: str) -> tuple[float, dict[str, int]]:
    key_map = parse_keys_dict(exam["bulk_keys"] or "")
    ans_map = parse_keys_dict(answers_text)
    correct = 0
    wrong = 0
    for q, ans in ans_map.items():
        if q in key_map:
            if ans == key_map[q]:
                correct += 1
            else:
                wrong += 1
    blank = max(0, len(key_map) - (correct + wrong)) if key_map else 0
    neg_ratio = exam["neg_ratio"] or 3
    score = correct - (wrong / neg_ratio if exam["has_negative"] else 0.0)
    return float(score), {"correct": correct, "wrong": wrong, "blank": blank}


def _guess_mime_from_ext(ext: str) -> str:
    if ext == ".pdf":
        return "application/pdf"
    if ext == ".zip":
        return "application/zip"
    return "application/octet-stream"


def _read_upload_bytes(file_storage) -> tuple[bytes, str, str]:
    if not file_storage or not file_storage.filename:
        return b"", "", ""
    ext = Path(file_storage.filename).suffix.lower()
    if ext not in ALLOWED_EXAM_EXTS:
        return b"", "", ""
    try:
        file_storage.stream.seek(0)
        data = file_storage.stream.read()
        file_storage.stream.seek(0)
        mime = (file_storage.mimetype or "").strip() or _guess_mime_from_ext(ext)
        return data, ext, mime
    except Exception:
        return b"", "", ""


def save_exam_upload(file_storage, exam_id: int, prefix: str) -> str:
    data, ext, _ = _read_upload_bytes(file_storage)
    if not data or not ext:
        return ""
    try:
        safe_name = secure_filename(f"exam_{exam_id}_{prefix}{ext}")
        exam_dir = UPLOAD_ROOT / f"exam_{exam_id}"
        exam_dir.mkdir(parents=True, exist_ok=True)
        target = exam_dir / safe_name
        target.write_bytes(data)
        return f"exam_{exam_id}/{safe_name}"
    except Exception:
        return ""


def save_exam_list_file(file_storage, exam_id: int, file_id: int, file_type: str) -> tuple[str, bytes, str]:
    data, ext, mime = _read_upload_bytes(file_storage)
    if not data or not ext:
        return "", b"", ""
    try:
        safe_name = secure_filename(f"exam_{exam_id}_{file_type}_{file_id}{ext}")
        exam_dir = UPLOAD_ROOT / f"exam_{exam_id}"
        exam_dir.mkdir(parents=True, exist_ok=True)
        target = exam_dir / safe_name
        target.write_bytes(data)
        rel_path = f"exam_{exam_id}/{safe_name}"
    except Exception:
        rel_path = f"exam_{exam_id}/{file_type}_{file_id}{ext}"
    return rel_path, data, mime


def is_admin_logged_in() -> bool:
    return bool(session.get("is_admin"))


def verify_admin_credentials(phone_raw: str, password_raw: str) -> bool:
    phone = normalize_phone(phone_raw)
    expected_phone = normalize_phone(ADMIN_PHONE)
    password = (password_raw or "").strip()
    if not phone or not expected_phone or phone != expected_phone or not password:
        return False
    if ENV_ADMIN_PASSWORD_HASH:
        return check_password_hash(ENV_ADMIN_PASSWORD_HASH, password)
    return check_password_hash(ADMIN_PASSWORD_HASH, password)


def current_student(db: sqlite3.Connection):
    phone = session.get("student_phone")
    if not phone:
        return None
    return db.execute("SELECT * FROM students WHERE phone = ?", (phone,)).fetchone()


@app.route("/favicon.ico")
def favicon():
    return ("", 204)


@app.route("/uploads/<path:filename>")
def uploaded_file(filename: str):
    if not is_admin_logged_in() and not session.get("student_phone"):
        abort(403)
    clean_name = filename.lstrip("/")
    if not clean_name or ".." in Path(clean_name).parts:
        abort(404)
    target = UPLOAD_ROOT / clean_name
    if target.is_file():
        return send_from_directory(str(UPLOAD_ROOT), clean_name, as_attachment=False)

    db = get_db()
    row = db.execute(
        "SELECT file_blob, file_mime FROM exam_files WHERE file_path = ? AND file_blob IS NOT NULL ORDER BY id DESC LIMIT 1",
        (clean_name,),
    ).fetchone()
    if row and row["file_blob"]:
        mime = (row["file_mime"] or "").strip() or _guess_mime_from_ext(Path(clean_name).suffix.lower())
        return Response(bytes(row["file_blob"]), mimetype=mime)
    abort(404)


@app.route("/")
def index():
    db = get_db()
    student = current_student(db)
    if student:
        return redirect(url_for("student_panel"))
    return render_template("index.html", auth_tab="login", error=None)


@app.route("/student", methods=["GET", "POST"])
@app.route("/student_panel", methods=["GET", "POST"])
def student_panel():
    db = get_db()
    error = None
    auth_tab = "login"

    if request.method == "POST":
        action = (request.form.get("action") or "login").strip()
        if action == "logout":
            session.pop("student_phone", None)
            return redirect(url_for("index"))

        phone = normalize_phone(request.form.get("phone", ""))
        password = (request.form.get("password") or "").strip()
        full_name = (request.form.get("full_name") or "").strip()
        grade_track = (request.form.get("grade_track") or "").strip()

        if not phone:
            error = "شماره موبایل معتبر وارد کنید."
            auth_tab = "register" if action == "register" else "login"
        else:
            existing = db.execute("SELECT * FROM students WHERE phone = ?", (phone,)).fetchone()
            if action == "register":
                auth_tab = "register"
                if existing is not None:
                    error = "این شماره موبایل قبلاً ثبت شده است؛ وارد شوید."
                else:
                    pw_hash = generate_password_hash(password) if password else ""
                    db.execute(
                        "INSERT INTO students (full_name, phone, grade_track, password_hash) VALUES (?, ?, ?, ?)",
                        (full_name, phone, grade_track, pw_hash),
                    )
                    db.commit()
                    session.permanent = True
                    session["student_phone"] = phone
                    return redirect(url_for("student_panel"))
            else:
                if existing is None:
                    pw_hash = generate_password_hash(password) if password else ""
                    db.execute(
                        "INSERT INTO students (full_name, phone, grade_track, password_hash) VALUES (?, ?, ?, ?)",
                        (full_name, phone, grade_track, pw_hash),
                    )
                    db.commit()
                    session.permanent = True
                    session["student_phone"] = phone
                    return redirect(url_for("student_panel"))

                if existing["password_hash"] and (
                    not password or not check_password_hash(existing["password_hash"], password)
                ):
                    error = "رمز عبور اشتباه است."
                else:
                    if full_name and not existing["full_name"]:
                        db.execute("UPDATE students SET full_name = ? WHERE phone = ?", (full_name, phone))
                    if grade_track and not existing["grade_track"]:
                        db.execute("UPDATE students SET grade_track = ? WHERE phone = ?", (grade_track, phone))
                    db.commit()
                    session.permanent = True
                    session["student_phone"] = phone
                    return redirect(url_for("student_panel"))

    student = current_student(db)
    if not student and not is_admin_logged_in():
        return render_template("login.html", error=error)

    all_exams = db.execute("SELECT * FROM exams ORDER BY id DESC").fetchall()
    enrolled_ids = set()
    submissions_map = {}

    if student:
        enrolled_ids = {
            r["exam_id"]
            for r in db.execute("SELECT exam_id FROM enrollments WHERE phone = ?", (student["phone"],)).fetchall()
        }
        subs = db.execute("SELECT * FROM submissions WHERE phone = ?", (student["phone"],)).fetchall()
        submissions_map = {s["exam_id"]: s for s in subs}

    active_exams = []
    ended_exams = []
    catalog_exams = []

    for e in all_exams:
        sub = submissions_map.get(e["id"])
        is_enrolled = (e["id"] in enrolled_ids) or (not e["registered_only"]) or is_admin_logged_in()

        all_subs = db.execute(
            "SELECT phone, score FROM submissions WHERE exam_id = ? ORDER BY score DESC",
            (e["id"],),
        ).fetchall()
        participants_count = len(all_subs)
        coef = e["taraaz_coef"] or 1000
        base = e["taraaz_base"] or 5000

        highest_taraaz = None
        if all_subs:
            highest_taraaz = round(base + coef * (all_subs[0]["score"] / 100.0))

        taraaz = None
        rank = None
        score_val = None
        if sub is not None:
            score_val = round(float(sub["score"]), 2)
            taraaz = round(base + coef * (score_val / 100.0))
            for idx, row in enumerate(all_subs, start=1):
                if row["phone"] == (student["phone"] if student else ""):
                    rank = idx
                    break

        item = {
            "exam": e,
            "phase": "active",
            "submitted": sub is not None,
            "is_absent": sub is None,
            "score": score_val,
            "taraaz": taraaz,
            "rank": rank,
            "highest_taraaz": highest_taraaz,
            "participants_count": participants_count,
        }

        if sub is not None:
            ended_exams.append(item)
        elif is_enrolled:
            active_exams.append(item)
        else:
            catalog_exams.append(item)

    phone_label = student["phone"] if student else ADMIN_PHONE

    return render_template(
        "panel.html",
        student=student,
        phone_label=phone_label,
        active_exams=active_exams,
        ended_exams=ended_exams,
        catalog_exams=catalog_exams,
        submissions_map=submissions_map,
        error=error,
        is_admin=is_admin_logged_in(),
    )


@app.route("/student/logout")
def student_logout():
    session.pop("student_phone", None)
    return redirect(url_for("index"))


@app.route("/exams/<int:exam_id>/enroll", methods=["POST"])
def panel_enroll_exam(exam_id: int):
    db = get_db()
    student = current_student(db)
    if not student:
        return redirect(url_for("student_panel"))
    exam = db.execute("SELECT id FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if exam:
        db.execute(
            "INSERT OR IGNORE INTO enrollments (exam_id, phone) VALUES (?, ?)",
            (exam_id, student["phone"]),
        )
        db.commit()
    return redirect(url_for("student_panel"))


@app.route("/admin", methods=["GET", "POST"])
def admin():
    db = get_db()
    error = None

    if request.args.get("logout") == "1":
        session.pop("is_admin", None)
        return redirect(url_for("admin"))

    if not is_admin_logged_in():
        if request.method == "POST":
            phone_raw = request.form.get("phone") or request.form.get("mobile") or ""
            password_raw = request.form.get("password") or request.form.get("pass") or ""
            if verify_admin_credentials(phone_raw, password_raw):
                session.permanent = True
                session["is_admin"] = True
                return redirect(url_for("admin"))
            error = "شماره موبایل یا رمز عبور ادمین اشتباه است."
        return render_template("admin.html", logged_in=False, error=error)

    if request.method == "POST":
        action = request.form.get("action", "")

        if action == "create_exam":
            title = (request.form.get("title") or "").strip()
            if not title:
                return redirect(url_for("admin"))

            price = _parse_int_default(request.form.get("price"), 0)
            has_negative = 1 if request.form.get("has_negative") else 0
            neg_ratio = _parse_int_default(request.form.get("neg_ratio"), 3)
            registered_only = 1 if request.form.get("registered_only") else 0
            same_grade_only = 1 if request.form.get("same_grade_only") else 0
            absent_access = 1 if request.form.get("absent_access") else 0
            allow_edit_before_report = 1 if request.form.get("allow_edit_before_report") else 0
            show_answer_after = 1 if request.form.get("show_answer_after") else 0
            in_person_exam = 1 if request.form.get("in_person_exam") else 0

            question_mode = (request.form.get("question_mode") or "pdf").strip()
            start_at = (request.form.get("start_at") or "").strip()
            end_at = (request.form.get("end_at") or "").strip()

            report_access_mode = (request.form.get("report_access_mode") or "scheduled").strip()
            answer_release_at = (request.form.get("answer_release_at") or "").strip()
            show_participants_count = 1 if request.form.get("show_participants_count") else 0
            show_total_score = 1 if request.form.get("show_total_score") else 0
            show_rank = 1 if request.form.get("show_rank") else 0
            show_highest_taraaz = 1 if request.form.get("show_highest_taraaz") else 0
            show_top_ranks = 1 if request.form.get("show_top_ranks") else 0
            top_ranks_count = _parse_int_default(request.form.get("top_ranks_count"), 100)
            taraaz_coef = _parse_int_default(request.form.get("taraaz_coef"), 1000)
            taraaz_base = _parse_int_default(request.form.get("taraaz_base"), 5000)

            file_description = (request.form.get("file_description") or "").strip()
            bulk_keys = (request.form.get("bulk_keys") or "").strip()

            cur = db.execute(
                """
                INSERT INTO exams (
                    title, price, has_negative, neg_ratio, registered_only, same_grade_only,
                    absent_access, allow_edit_before_report, show_answer_after, in_person_exam,
                    question_mode, start_at, end_at, report_access_mode, answer_release_at,
                    show_participants_count, show_total_score, show_rank, show_highest_taraaz,
                    show_top_ranks, top_ranks_count, taraaz_coef, taraaz_base,
                    file_description, bulk_keys
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title, price, has_negative, neg_ratio, registered_only, same_grade_only,
                    absent_access, allow_edit_before_report, show_answer_after, in_person_exam,
                    question_mode, start_at, end_at, report_access_mode, answer_release_at,
                    show_participants_count, show_total_score, show_rank, show_highest_taraaz,
                    show_top_ranks, top_ranks_count, taraaz_coef, taraaz_base,
                    file_description, bulk_keys,
                ),
            )
            exam_id = cur.lastrowid

            max_blob_bytes = 8 * 1024 * 1024
            saved_notices: list[str] = []

            for upload_key, prefix, f_type, default_title, sort_idx in (
                ("question_file", "questions", "question", "دفترچه سوالات", 1),
                ("answer_key_file", "answers", "answer", "پاسخنامه تشریحی", 2),
            ):
                up = request.files.get(upload_key)
                data, ext, mime = _read_upload_bytes(up)
                if not data or not ext:
                    continue
                rel_path = ""
                try:
                    safe_name = secure_filename(f"exam_{exam_id}_{prefix}{ext}")
                    exam_dir = UPLOAD_ROOT / f"exam_{exam_id}"
                    exam_dir.mkdir(parents=True, exist_ok=True)
                    (exam_dir / safe_name).write_bytes(data)
                    rel_path = f"exam_{exam_id}/{safe_name}"
                except Exception:
                    rel_path = f"exam_{exam_id}/{prefix}{ext}"

                col_name = "question_file" if prefix == "questions" else "answer_key_file"
                db.execute(f"UPDATE exams SET {col_name} = ? WHERE id = ?", (rel_path, exam_id))

                blob_to_store = data if len(data) <= max_blob_bytes else None
                if blob_to_store is None:
                    saved_notices.append(f"{default_title} بزرگ‌تر از ۸MB بود و فقط روی دیسک ذخیره شد.")
                try:
                    db.execute(
                        "INSERT INTO exam_files (exam_id, title, file_type, description, file_path, file_blob, file_mime, is_active, sort_order) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)",
                        (exam_id, default_title, f_type, file_description, rel_path, blob_to_store, mime, sort_idx),
                    )
                except sqlite3.Error:
                    db.execute(
                        "INSERT INTO exam_files (exam_id, title, file_type, description, file_path, file_blob, file_mime, is_active, sort_order) "
                        "VALUES (?, ?, ?, ?, ?, NULL, ?, 1, ?)",
                        (exam_id, default_title, f_type, file_description, rel_path, mime, sort_idx),
                    )
                    saved_notices.append(f"ذخیره دیتابیس برای {default_title} انجام نشد؛ مسیر فایل نگه داشته شد.")

            staged_files = request.files.getlist("staged_files[]")
            staged_meta_raw = request.form.get("staged_files_meta") or "[]"
            try:
                staged_meta = json.loads(staged_meta_raw)
                if not isinstance(staged_meta, list):
                    staged_meta = []
            except Exception:
                staged_meta = []

            base_order = db.execute(
                "SELECT COALESCE(MAX(sort_order), 0) AS n FROM exam_files WHERE exam_id = ?",
                (exam_id,),
            ).fetchone()["n"]

            for idx, up in enumerate(staged_files):
                meta = staged_meta[idx] if idx < len(staged_meta) and isinstance(staged_meta[idx], dict) else {}
                f_title = (meta.get("title") or f"فایل {idx + 1}").strip()
                f_type = (meta.get("file_type") or "question").strip()
                f_desc = (meta.get("description") or "").strip()
                f_duration = _parse_int_default(meta.get("duration_minutes"), 0)
                f_from = _parse_optional_int(meta.get("question_from"))
                f_to = _parse_optional_int(meta.get("question_to"))
                f_access = (meta.get("access_at") or "").strip()
                f_active = 1 if meta.get("is_active", 1) else 0

                data, ext, mime = _read_upload_bytes(up)
                if not data or not ext:
                    continue

                cur_f = db.execute(
                    """
                    INSERT INTO exam_files (
                        exam_id, title, file_type, description, file_path, file_blob, file_mime,
                        duration_minutes, question_from, question_to, access_at, is_active, sort_order
                    ) VALUES (?, ?, ?, ?, '', NULL, '', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        exam_id, f_title, f_type, f_desc,
                        f_duration, f_from, f_to, f_access, f_active, base_order + idx + 1,
                    ),
                )
                file_id = cur_f.lastrowid
                rel_path = ""
                try:
                    safe_name = secure_filename(f"exam_{exam_id}_{f_type}_{file_id}{ext}")
                    exam_dir = UPLOAD_ROOT / f"exam_{exam_id}"
                    exam_dir.mkdir(parents=True, exist_ok=True)
                    (exam_dir / safe_name).write_bytes(data)
                    rel_path = f"exam_{exam_id}/{safe_name}"
                except Exception:
                    rel_path = f"exam_{exam_id}/{f_type}_{file_id}{ext}"

                blob_to_store = data if len(data) <= max_blob_bytes else None
                try:
                    db.execute(
                        "UPDATE exam_files SET file_path = ?, file_blob = ?, file_mime = ? WHERE id = ?",
                        (rel_path, blob_to_store, mime, file_id),
                    )
                except sqlite3.Error:
                    db.execute(
                        "UPDATE exam_files SET file_path = ?, file_mime = ? WHERE id = ?",
                        (rel_path, mime, file_id),
                    )
                    saved_notices.append(f"ذخیره دیتابیس برای «{f_title}» انجام نشد.")

            db.commit()
            flash_msg = f"آزمون «{title}» با موفقیت ثبت شد."
            if saved_notices:
                flash_msg += " (" + " | ".join(saved_notices) + ")"
            session["invite_flash"] = flash_msg
            return redirect(url_for("admin", invite_exam_id=exam_id))

        if action == "invite_students":
            exam_id_raw = request.form.get("exam_id")
            if not exam_id_raw:
                return redirect(url_for("admin"))
            exam_id = int(exam_id_raw)
            clear_flag = request.form.get("clear_invited") == "1"

            db.execute("DELETE FROM enrollments WHERE exam_id = ?", (exam_id,))
            phones: set[str] = set()

            if not clear_flag:
                for p in request.form.getlist("invite_phones[]"):
                    clean = normalize_phone(p)
                    if clean:
                        phones.add(clean)

                phones |= extract_phones_from_text(request.form.get("bulk_phones", ""))

                invite_file = request.files.get("invite_file")
                if invite_file and invite_file.filename:
                    ext = Path(invite_file.filename).suffix.lower()
                    if ext in {".csv", ".txt"}:
                        raw = invite_file.stream.read().decode("utf-8-sig", errors="ignore")
                        reader = csv.reader(io.StringIO(raw))
                        for row in reader:
                            phones |= extract_phones_from_text(" ".join(row))
                    else:
                        session["invite_flash"] = "فایل اکسل (.xlsx) مستقیم خوانده نشد؛ لطفاً CSV آپلود کنید."

                for phone in phones:
                    db.execute(
                        "INSERT OR IGNORE INTO students (full_name, phone, grade_track, password_hash) VALUES ('', ?, '', '')",
                        (phone,),
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO enrollments (exam_id, phone) VALUES (?, ?)",
                        (exam_id, phone),
                    )

            db.commit()
            if "invite_flash" not in session:
                session["invite_flash"] = (
                    "لیست مدعوین پاک شد."
                    if clear_flag
                    else f"{len(phones)} دانش‌آموز به آزمون #{exam_id} دعوت شدند."
                )
            return redirect(url_for("admin", invite_exam_id=exam_id))

        if action == "add_student":
            full_name = (request.form.get("full_name") or "").strip()
            phone = normalize_phone(request.form.get("phone", ""))
            grade_track = (request.form.get("grade_track") or "").strip()
            raw_pass = (request.form.get("password") or "").strip()
            if phone:
                pw_hash = generate_password_hash(raw_pass) if raw_pass else ""
                db.execute(
                    """
                    INSERT INTO students (full_name, phone, grade_track, password_hash)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(phone) DO UPDATE SET
                        full_name = COALESCE(NULLIF(excluded.full_name, ''), students.full_name),
                        grade_track = COALESCE(NULLIF(excluded.grade_track, ''), students.grade_track),
                        password_hash = CASE
                            WHEN excluded.password_hash != '' THEN excluded.password_hash
                            ELSE students.password_hash
                        END
                    """,
                    (full_name, phone, grade_track, pw_hash),
                )
                db.commit()
            return redirect(url_for("admin"))

    exams = db.execute("SELECT * FROM exams ORDER BY id DESC").fetchall()
    students = db.execute("SELECT * FROM students ORDER BY id DESC").fetchall()
    enrolled_map = {}
    for e in exams:
        rows = db.execute("SELECT phone FROM enrollments WHERE exam_id = ?", (e["id"],)).fetchall()
        enrolled_map[e["id"]] = [r["phone"] for r in rows]

    selected_invite_exam_id = request.args.get("invite_exam_id", type=int)
    if not selected_invite_exam_id and exams:
        selected_invite_exam_id = exams[0]["id"]

    invite_flash = session.pop("invite_flash", None)

    return render_template(
        "admin.html",
        logged_in=True,
        error=error,
        invite_flash=invite_flash,
        exams=exams,
        students=students,
        enrolled_map=enrolled_map,
        selected_invite_exam_id=selected_invite_exam_id,
    )


@app.route("/admin/students/export.csv")
def export_students_csv():
    if not is_admin_logged_in():
        abort(403)
    db = get_db()
    rows = db.execute("SELECT full_name, phone, grade_track FROM students ORDER BY id ASC").fetchall()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["full_name", "phone", "grade_track"])
    for r in rows:
        writer.writerow([r["full_name"] or "", r["phone"] or "", r["grade_track"] or ""])
    content = "\ufeff" + buf.getvalue()
    return Response(
        content,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=students.csv"},
    )


@app.route("/admin/students/import", methods=["POST"])
def import_students_csv():
    if not is_admin_logged_in():
        abort(403)
    file = request.files.get("students_csv")
    if not file or not file.filename:
        return redirect(url_for("admin"))

    raw = file.stream.read().decode("utf-8-sig", errors="ignore")
    reader = csv.DictReader(io.StringIO(raw))
    db = get_db()

    for row in reader:
        phone = normalize_phone(row.get("phone", ""))
        if not phone:
            continue
        full_name = (row.get("full_name") or "").strip()
        grade_track = (row.get("grade_track") or "").strip()
        raw_pass = (row.get("password") or "").strip()
        pw_hash = generate_password_hash(raw_pass) if raw_pass else ""

        db.execute(
            """
            INSERT INTO students (full_name, phone, grade_track, password_hash)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(phone) DO UPDATE SET
                full_name = COALESCE(NULLIF(excluded.full_name, ''), students.full_name),
                grade_track = COALESCE(NULLIF(excluded.grade_track, ''), students.grade_track),
                password_hash = CASE
                    WHEN excluded.password_hash != '' THEN excluded.password_hash
                    ELSE students.password_hash
                END
            """,
            (full_name, phone, grade_track, pw_hash),
        )
    db.commit()
    return redirect(url_for("admin"))


@app.route("/admin/exams/<int:exam_id>/edit", methods=["GET", "POST"])
def edit_exam(exam_id: int):
    if not is_admin_logged_in():
        return redirect(url_for("admin"))
    db = get_db()
    exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if not exam:
        abort(404)

    saved = request.args.get("saved") == "1"
    file_error = request.args.get("err")

    if request.method == "POST":
        action = (request.form.get("action") or "update_exam").strip()

        if action == "save_keys":
            bulk_keys = (request.form.get("bulk_keys") or "").strip()
            db.execute("UPDATE exams SET bulk_keys = ? WHERE id = ?", (bulk_keys, exam_id))
            updated_exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
            subs = db.execute("SELECT id, answers_text FROM submissions WHERE exam_id = ?", (exam_id,)).fetchall()
            for s in subs:
                new_score, _ = compute_score(updated_exam, s["answers_text"] or "")
                db.execute("UPDATE submissions SET score = ? WHERE id = ?", (new_score, s["id"]))
            db.commit()
            return redirect(url_for("edit_exam", exam_id=exam_id, tab="keys", saved=1))

        if action == "save_invites":
            clear_flag = request.form.get("clear_invited") == "1"
            db.execute("DELETE FROM enrollments WHERE exam_id = ?", (exam_id,))
            phones: set[str] = set()

            if not clear_flag:
                phones |= extract_phones_from_text(request.form.get("bulk_phones", ""))
                invite_file = request.files.get("invite_file")
                if invite_file and invite_file.filename:
                    ext = Path(invite_file.filename).suffix.lower()
                    if ext in {".csv", ".txt"}:
                        raw = invite_file.stream.read().decode("utf-8-sig", errors="ignore")
                        reader = csv.reader(io.StringIO(raw))
                        for row in reader:
                            phones |= extract_phones_from_text(" ".join(row))
                for phone in phones:
                    db.execute(
                        "INSERT OR IGNORE INTO students (full_name, phone, grade_track, password_hash) VALUES ('', ?, '', '')",
                        (phone,),
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO enrollments (exam_id, phone) VALUES (?, ?)",
                        (exam_id, phone),
                    )
            db.commit()
            return redirect(url_for("edit_exam", exam_id=exam_id, tab="invite", saved=1))

        title = (request.form.get("title") or exam["title"]).strip()
        price = _parse_int_default(request.form.get("price"), 0)
        question_mode = (request.form.get("question_mode") or exam["question_mode"] or "pdf").strip()
        file_description = (request.form.get("file_description") or "").strip()
        start_at = (request.form.get("start_at") or "").strip()
        end_at = (request.form.get("end_at") or "").strip()
        report_access_mode = (request.form.get("report_access_mode") or exam["report_access_mode"] or "scheduled").strip()
        answer_release_at = (request.form.get("answer_release_at") or "").strip()
        neg_ratio = _parse_int_default(request.form.get("neg_ratio"), 3)
        top_ranks_count = _parse_int_default(request.form.get("top_ranks_count"), 100)
        taraaz_coef = _parse_int_default(request.form.get("taraaz_coef"), 1000)
        taraaz_base = _parse_int_default(request.form.get("taraaz_base"), 5000)
        bulk_keys = (request.form.get("bulk_keys") if "bulk_keys" in request.form else exam["bulk_keys"]) or ""
        bulk_keys = bulk_keys.strip()

        has_negative = 1 if request.form.get("has_negative") else 0
        registered_only = 1 if request.form.get("registered_only") else 0
        same_grade_only = 1 if request.form.get("same_grade_only") else 0
        absent_access = 1 if request.form.get("absent_access") else 0
        allow_edit_before_report = 1 if request.form.get("allow_edit_before_report") else 0
        show_answer_after = 1 if request.form.get("show_answer_after") else 0
        in_person_exam = 1 if request.form.get("in_person_exam") else 0

        show_participants_count = 1 if request.form.get("show_participants_count") else 0
        show_total_score = 1 if request.form.get("show_total_score") else 0
        show_highest_taraaz = 1 if request.form.get("show_highest_taraaz") else 0
        show_top_ranks = 1 if request.form.get("show_top_ranks") else 0
        show_rank = 1 if request.form.get("show_rank") else 0

        q_path = "" if request.form.get("remove_question_file") else (
            save_exam_upload(request.files.get("question_file"), exam_id, "questions") or exam["question_file"]
        )
        a_path = "" if request.form.get("remove_answer_key_file") else (
            save_exam_upload(request.files.get("answer_key_file"), exam_id, "answers") or exam["answer_key_file"]
        )

        db.execute(
            """
            UPDATE exams
            SET title = ?, price = ?, question_mode = ?, file_description = ?,
                start_at = ?, end_at = ?, report_access_mode = ?, answer_release_at = ?,
                neg_ratio = ?, top_ranks_count = ?, taraaz_coef = ?, taraaz_base = ?,
                has_negative = ?, registered_only = ?, same_grade_only = ?, absent_access = ?,
                allow_edit_before_report = ?, show_answer_after = ?, in_person_exam = ?,
                show_participants_count = ?, show_total_score = ?, show_highest_taraaz = ?,
                show_top_ranks = ?, show_rank = ?,
                question_file = ?, answer_key_file = ?, bulk_keys = ?
            WHERE id = ?
            """,
            (
                title, price, question_mode, file_description,
                start_at, end_at, report_access_mode, answer_release_at,
                neg_ratio, top_ranks_count, taraaz_coef, taraaz_base,
                has_negative, registered_only, same_grade_only, absent_access,
                allow_edit_before_report, show_answer_after, in_person_exam,
                show_participants_count, show_total_score, show_highest_taraaz,
                show_top_ranks, show_rank,
                q_path, a_path, bulk_keys, exam_id,
            ),
        )
        subs = db.execute("SELECT id, answers_text FROM submissions WHERE exam_id = ?", (exam_id,)).fetchall()
        updated_exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
        for s in subs:
            new_score, _ = compute_score(updated_exam, s["answers_text"] or "")
            db.execute("UPDATE submissions SET score = ? WHERE id = ?", (new_score, s["id"]))
        db.commit()
        return redirect(url_for("edit_exam", exam_id=exam_id, saved=1))

    key_map = parse_keys_dict(exam["bulk_keys"] or "")
    keys = [{"question_no": q, "correct_option": o} for q, o in sorted(key_map.items())]
    exam_files = db.execute(
        "SELECT * FROM exam_files WHERE exam_id = ? ORDER BY sort_order ASC, id ASC",
        (exam_id,),
    ).fetchall()
    invited_phones = [
        r["phone"]
        for r in db.execute(
            "SELECT phone FROM enrollments WHERE exam_id = ? ORDER BY phone ASC",
            (exam_id,),
        ).fetchall()
    ]

    return render_template(
        "edit_exam.html",
        exam=exam,
        keys=keys,
        exam_files=exam_files,
        invited_phones=invited_phones,
        saved=saved,
        file_error=file_error,
    )


@app.route("/admin/exams/<int:exam_id>/files", methods=["POST"])
def admin_add_exam_file(exam_id: int):
    if not is_admin_logged_in():
        return redirect(url_for("admin"))
    db = get_db()
    if not db.execute("SELECT id FROM exams WHERE id = ?", (exam_id,)).fetchone():
        abort(404)

    title = (request.form.get("title") or "").strip()
    file_type = (request.form.get("file_type") or "question").strip()
    description = (request.form.get("description") or "").strip()
    duration_minutes = _parse_int_default(request.form.get("duration_minutes"), 0)
    question_from = _parse_optional_int(request.form.get("question_from"))
    question_to = _parse_optional_int(request.form.get("question_to"))
    access_at = (request.form.get("access_at") or "").strip()
    is_active = 1 if request.form.get("is_active", "1") else 0

    upload = request.files.get("file")
    if not title or not upload or not upload.filename:
        return redirect(url_for("edit_exam", exam_id=exam_id, tab="files", err="file"))

    next_order = db.execute(
        "SELECT COALESCE(MAX(sort_order), 0) + 1 AS n FROM exam_files WHERE exam_id = ?",
        (exam_id,),
    ).fetchone()["n"]

    cur = db.execute(
        """
        INSERT INTO exam_files (
            exam_id, title, file_type, description, file_path, file_blob, file_mime,
            duration_minutes, question_from, question_to, access_at, is_active, sort_order
        ) VALUES (?, ?, ?, ?, '', NULL, '', ?, ?, ?, ?, ?, ?)
        """,
        (
            exam_id, title, file_type, description,
            duration_minutes, question_from, question_to, access_at, is_active, next_order,
        ),
    )
    file_id = cur.lastrowid
    rel_path, blob_data, mime = save_exam_list_file(upload, exam_id, file_id, file_type)
    if not rel_path or not blob_data:
        db.execute("DELETE FROM exam_files WHERE id = ?", (file_id,))
        db.commit()
        return redirect(url_for("edit_exam", exam_id=exam_id, tab="files", err="ext"))

    blob_to_store = blob_data if len(blob_data) <= 8 * 1024 * 1024 else None
    db.execute(
        "UPDATE exam_files SET file_path = ?, file_blob = ?, file_mime = ? WHERE id = ?",
        (rel_path, blob_to_store, mime, file_id),
    )
    db.commit()
    return redirect(url_for("edit_exam", exam_id=exam_id, tab="files", saved=1))


@app.route("/admin/exams/<int:exam_id>/files/<int:file_id>/edit", methods=["POST"])
def admin_edit_exam_file(exam_id: int, file_id: int):
    if not is_admin_logged_in():
        return redirect(url_for("admin"))
    db = get_db()
    row = db.execute(
        "SELECT * FROM exam_files WHERE id = ? AND exam_id = ?",
        (file_id, exam_id),
    ).fetchone()
    if not row:
        abort(404)

    title = (request.form.get("title") or row["title"]).strip()
    file_type = (request.form.get("file_type") or row["file_type"]).strip()
    description = (request.form.get("description") or "").strip()
    duration_minutes = _parse_int_default(request.form.get("duration_minutes"), 0)
    question_from = _parse_optional_int(request.form.get("question_from"))
    question_to = _parse_optional_int(request.form.get("question_to"))
    access_at = (request.form.get("access_at") or "").strip()
    is_active = 1 if request.form.get("is_active") else 0

    new_rel, new_blob, new_mime = save_exam_list_file(request.files.get("file"), exam_id, file_id, file_type)
    file_path = new_rel or row["file_path"]
    if new_blob:
        file_blob = new_blob if len(new_blob) <= 8 * 1024 * 1024 else None
    else:
        file_blob = row["file_blob"]
    file_mime = new_mime or row["file_mime"]

    db.execute(
        """
        UPDATE exam_files
        SET title = ?, file_type = ?, description = ?, file_path = ?, file_blob = ?, file_mime = ?,
            duration_minutes = ?, question_from = ?, question_to = ?,
            access_at = ?, is_active = ?
        WHERE id = ? AND exam_id = ?
        """,
        (
            title, file_type, description, file_path, file_blob, file_mime,
            duration_minutes, question_from, question_to,
            access_at, is_active, file_id, exam_id,
        ),
    )
    db.commit()
    return redirect(url_for("edit_exam", exam_id=exam_id, tab="files", saved=1))


@app.route("/admin/exams/<int:exam_id>/files/<int:file_id>/delete", methods=["POST"])
def admin_delete_exam_file(exam_id: int, file_id: int):
    if not is_admin_logged_in():
        return redirect(url_for("admin"))
    db = get_db()
    row = db.execute(
        "SELECT file_path FROM exam_files WHERE id = ? AND exam_id = ?",
        (file_id, exam_id),
    ).fetchone()
    if row and row["file_path"]:
        target = UPLOAD_ROOT / row["file_path"]
        if target.exists():
            try:
                target.unlink()
            except Exception:
                pass
    db.execute("DELETE FROM exam_files WHERE id = ? AND exam_id = ?", (file_id, exam_id))
    db.commit()
    return redirect(url_for("edit_exam", exam_id=exam_id, tab="files", saved=1))


@app.route("/exams/<int:exam_id>", methods=["GET", "POST"])
def exam_view(exam_id: int):
    db = get_db()
    exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if not exam:
        abort(404)

    student = current_student(db)
    message = None
    error = None
    grade_stats = None

    if request.method == "POST":
        if not student:
            error = "برای ثبت پاسخنامه ابتدا وارد پنل دانش‌آموز شوید."
        else:
            answers_text = (request.form.get("answers_text") or request.form.get("answers") or "").strip()
            score, grade_stats = compute_score(exam, answers_text)
            db.execute(
                """
                INSERT INTO submissions (exam_id, phone, answers_text, score)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(exam_id, phone) DO UPDATE SET
                    answers_text = excluded.answers_text,
                    score = excluded.score,
                    submitted_at = CURRENT_TIMESTAMP
                """,
                (exam_id, student["phone"], answers_text, score),
            )
            db.commit()
            message = f"پاسخنامه ثبت شد. نمره محاسبه‌شده: {score:.2f}"

    submission = None
    if student:
        submission = db.execute(
            "SELECT * FROM submissions WHERE exam_id = ? AND phone = ?",
            (exam_id, student["phone"]),
        ).fetchone()

    all_subs = db.execute(
        "SELECT phone, score FROM submissions WHERE exam_id = ? ORDER BY score DESC",
        (exam_id,),
    ).fetchall()
    participants_count = len(all_subs)
    coef = exam["taraaz_coef"] or 1000
    base = exam["taraaz_base"] or 5000
    highest_taraaz = round(base + coef * (all_subs[0]["score"] / 100.0)) if all_subs else None

    student_score = round(float(submission["score"]), 2) if submission else None
    student_taraaz = round(base + coef * (student_score / 100.0)) if student_score is not None else None
    student_rank = None
    if submission and student:
        for idx, row in enumerate(all_subs, start=1):
            if row["phone"] == student["phone"]:
                student_rank = idx
                break

    key_map = parse_keys_dict(exam["bulk_keys"] or "")
    keys = [{"question_no": q, "correct_option": o} for q, o in sorted(key_map.items())]
    exam_files = db.execute(
        "SELECT * FROM exam_files WHERE exam_id = ? AND is_active = 1 ORDER BY sort_order ASC, id ASC",
        (exam_id,),
    ).fetchall()

    return render_template(
        "exam_view.html",
        exam=exam,
        exam_files=exam_files,
        student=student,
        submission=submission,
        message=message,
        error=error,
        grade_stats=grade_stats,
        participants_count=participants_count,
        highest_taraaz=highest_taraaz,
        student_score=student_score,
        student_taraaz=student_taraaz,
        student_rank=student_rank,
        keys=keys,
        is_admin=is_admin_logged_in(),
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    app.run(host="0.0.0.0", port=port)
