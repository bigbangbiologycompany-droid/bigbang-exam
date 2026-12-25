import os
import sqlite3
from datetime import datetime
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from flask import (
    Flask,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "dev-secret-change-me")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
if os.getenv("SESSION_COOKIE_SECURE", "").lower() in ("1", "true", "yes"):
    app.config["SESSION_COOKIE_SECURE"] = True

ADMIN_PHONE = os.getenv("ADMIN_PHONE", "09000000000")
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "admin123")
DB_PATH = os.getenv("DB_PATH", os.path.join("data", "exam.db"))
UPLOAD_ROOT = os.getenv("UPLOAD_ROOT", os.path.join("data", "uploads"))

ALLOWED_EXTENSIONS = {"pdf", "zip"}


def get_db():
    if "db" not in g:
        parent = os.path.dirname(DB_PATH)
        if parent:
            os.makedirs(parent, exist_ok=True)
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def ensure_column(db, table, column, definition):
    cols = {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db():
    db = get_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS exams (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            price INTEGER NOT NULL DEFAULT 0,
            question_mode TEXT NOT NULL DEFAULT 'pdf',
            question_file TEXT,
            answer_key_file TEXT,
            file_description TEXT,

            has_negative INTEGER NOT NULL DEFAULT 1,
            neg_ratio INTEGER NOT NULL DEFAULT 3,
            registered_only INTEGER NOT NULL DEFAULT 1,
            same_grade_only INTEGER NOT NULL DEFAULT 0,
            absent_access INTEGER NOT NULL DEFAULT 1,
            allow_edit_before_report INTEGER NOT NULL DEFAULT 0,
            show_answer_after INTEGER NOT NULL DEFAULT 1,
            in_person_exam INTEGER NOT NULL DEFAULT 0,

            start_at TEXT,
            end_at TEXT,
            answer_release_at TEXT,

            show_participants_count INTEGER NOT NULL DEFAULT 1,
            show_total_score INTEGER NOT NULL DEFAULT 1,
            show_highest_taraaz INTEGER NOT NULL DEFAULT 1,
            show_rank INTEGER NOT NULL DEFAULT 1,
            show_top_ranks INTEGER NOT NULL DEFAULT 1,
            top_ranks_count INTEGER NOT NULL DEFAULT 100,
            taraaz_coef INTEGER NOT NULL DEFAULT 1000,
            taraaz_base INTEGER NOT NULL DEFAULT 5000,

            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL UNIQUE,
            grade_track TEXT NOT NULL DEFAULT '',
            password_hash TEXT NOT NULL DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS enrollments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            phone TEXT NOT NULL,
            UNIQUE(exam_id, phone)
        );

        CREATE TABLE IF NOT EXISTS exam_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            question_no INTEGER NOT NULL,
            correct_option INTEGER NOT NULL,
            score_weight REAL NOT NULL DEFAULT 1.0,
            UNIQUE(exam_id, question_no)
        );

        CREATE TABLE IF NOT EXISTS submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            exam_id INTEGER NOT NULL,
            phone TEXT NOT NULL,
            answers TEXT NOT NULL,
            score REAL NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(exam_id, phone)
        );
        """
    )
    ensure_column(db, "exams", "file_description", "TEXT")
    ensure_column(db, "exams", "answer_key_file", "TEXT")
    ensure_column(db, "exams", "same_grade_only", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(db, "exams", "allow_edit_before_report", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(db, "exams", "in_person_exam", "INTEGER NOT NULL DEFAULT 0")
    ensure_column(db, "exams", "answer_release_at", "TEXT")
    ensure_column(db, "exams", "show_total_score", "INTEGER NOT NULL DEFAULT 1")
    ensure_column(db, "exams", "show_highest_taraaz", "INTEGER NOT NULL DEFAULT 1")
    ensure_column(db, "exams", "show_top_ranks", "INTEGER NOT NULL DEFAULT 1")
    ensure_column(db, "exams", "top_ranks_count", "INTEGER NOT NULL DEFAULT 100")
    ensure_column(db, "students", "password_hash", "TEXT NOT NULL DEFAULT ''")
    db.commit()


@app.before_request
def ensure_tables():
    init_db()


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def save_exam_file(exam_id, file_storage, prefix):
    if not file_storage or not file_storage.filename:
        return None
    if not allowed_file(file_storage.filename):
        return None
    safe_name = f"{prefix}_{secure_filename(file_storage.filename)}"
    folder = os.path.join(UPLOAD_ROOT, f"exam_{exam_id}")
    os.makedirs(folder, exist_ok=True)
    file_storage.save(os.path.join(folder, safe_name))
    return safe_name


def delete_exam_file(exam_id, filename):
    if not filename:
        return
    path = os.path.join(UPLOAD_ROOT, f"exam_{exam_id}", filename)
    if os.path.exists(path):
        os.remove(path)


def current_student_phone(exam_id=None):
    if session.get("student_phone"):
        return session["student_phone"]
    if exam_id is not None:
        return session.get(f"student_phone_{exam_id}", "")
    return ""


def exam_phase(exam, now_str=None):
    now_str = now_str or datetime.now().strftime("%Y/%m/%d %H:%M")
    start_at = exam["start_at"] or ""
    end_at = exam["end_at"] or ""
    if start_at and now_str < start_at:
        return "upcoming"
    if end_at and now_str >= end_at:
        return "ended"
    return "active"


def parse_answers_map(raw_text):
    result = {}
    cleaned = (raw_text or "").replace("،", ",").replace("\n", ",")
    parts = [p.strip() for p in cleaned.split(",") if p.strip()]
    has_colon = any(":" in p for p in parts)

    if has_colon:
        for part in parts:
            if ":" in part:
                q_str, opt_str = part.split(":", 1)
                if q_str.strip().isdigit() and opt_str.strip().isdigit():
                    result[int(q_str.strip())] = int(opt_str.strip())
    else:
        digits = [int(ch) for ch in (raw_text or "") if ch in "12345"]
        for idx, opt in enumerate(digits, start=1):
            result[idx] = opt
    return result


def grade_submission(db, exam, answers_raw):
    keys = db.execute(
        "SELECT question_no, correct_option, score_weight FROM exam_keys WHERE exam_id = ? ORDER BY question_no",
        (exam["id"],),
    ).fetchall()
    if not keys:
        return None, {"correct": 0, "wrong": 0, "blank": 0}

    user_map = parse_answers_map(answers_raw)
    correct = wrong = blank = 0
    total_score = 0.0
    ratio = max(1, int(exam["neg_ratio"] or 3))

    for k in keys:
        q_no = k["question_no"]
        weight = float(k["score_weight"] or 1.0)
        chosen = user_map.get(q_no)
        if not chosen:
            blank += 1
        elif chosen == k["correct_option"]:
            correct += 1
            total_score += weight
        else:
            wrong += 1
            if exam["has_negative"]:
                total_score -= weight / ratio

    return round(total_score, 3), {"correct": correct, "wrong": wrong, "blank": blank}


def compute_scoreboard(submissions, coef, base):
    if not submissions:
        return {}, None, 0
    scores = [float(s["score"]) for s in submissions]
    n = len(scores)
    mean = sum(scores) / n
    std = (sum((x - mean) ** 2 for x in scores) / n) ** 0.5

    taraaz_by_phone = {}
    for s in submissions:
        if std == 0:
            t = float(base)
        else:
            t = round(base + coef * ((float(s["score"]) - mean) / std), 2)
        taraaz_by_phone[s["phone"]] = t

    sorted_phones = sorted(taraaz_by_phone.keys(), key=lambda p: taraaz_by_phone[p], reverse=True)
    ranks = {phone: idx + 1 for idx, phone in enumerate(sorted_phones)}
    highest_taraaz = max(taraaz_by_phone.values()) if taraaz_by_phone else None

    result = {
        phone: {"taraaz": taraaz_by_phone[phone], "rank": ranks[phone]}
        for phone in taraaz_by_phone
    }
    return result, highest_taraaz, n


def normalize_phone(raw_phone):
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return "".join((raw_phone or "").translate(trans).split())


def is_admin_credentials(phone, password):
    return phone == normalize_phone(ADMIN_PHONE) and password == (ADMIN_PASSWORD or "").strip()


@app.route("/", methods=["GET", "POST"])
def index():
    db = get_db()
    error = None
    auth_tab = "login"

    if request.method == "POST":
        action = (request.form.get("action") or "login").strip()
        phone = normalize_phone(request.form.get("phone"))
        password = (request.form.get("password") or "").strip()

        if action == "register":
            auth_tab = "register"
            full_name = (request.form.get("full_name") or "").strip()
            grade_track = (request.form.get("grade_track") or "").strip()

            if not phone or not password:
                error = "شماره موبایل و رمز عبور الزامی است."
            else:
                existing = db.execute("SELECT * FROM students WHERE phone = ?", (phone,)).fetchone()
                pw_hash = generate_password_hash(password)
                if existing and existing["password_hash"]:
                    error = "این شماره موبایل قبلاً ثبت‌نام شده است. از تب ورود استفاده کنید."
                else:
                    db.execute(
                        """
                        INSERT INTO students (full_name, phone, grade_track, password_hash)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(phone) DO UPDATE SET
                            full_name = COALESCE(NULLIF(excluded.full_name, ''), students.full_name),
                            grade_track = COALESCE(NULLIF(excluded.grade_track, ''), students.grade_track),
                            password_hash = excluded.password_hash
                        """,
                        (full_name, phone, grade_track, pw_hash),
                    )
                    db.commit()
                    session.permanent = True
                    session["student_phone"] = phone
                    return redirect(url_for("student_panel"))
        else:
            auth_tab = "login"
            if is_admin_credentials(phone, password):
                session.permanent = True
                session["is_admin"] = True
                return redirect(url_for("admin"))

            student = db.execute("SELECT * FROM students WHERE phone = ?", (phone,)).fetchone()
            if student and student["password_hash"] and check_password_hash(student["password_hash"], password):
                session.permanent = True
                session["student_phone"] = student["phone"]
                return redirect(url_for("student_panel"))
            error = "شماره موبایل یا رمز عبور اشتباه است (یا رمز برای حساب شما تنظیم نشده)."

    exams = db.execute("SELECT * FROM exams ORDER BY id DESC").fetchall()
    return render_template(
        "index.html",
        exams=exams,
        error=error,
        auth_tab=auth_tab,
        logged_in_student=bool(session.get("student_phone")),
    )


@app.route("/login", methods=["GET", "POST"])
def student_login():
    db = get_db()
    error = None
    auth_tab = "login"

    if request.method == "POST":
        action = (request.form.get("action") or "login").strip()
        phone = normalize_phone(request.form.get("phone"))
        password = (request.form.get("password") or "").strip()

        if action == "register":
            auth_tab = "register"
            full_name = (request.form.get("full_name") or "").strip()
            grade_track = (request.form.get("grade_track") or "").strip()
            existing = db.execute("SELECT * FROM students WHERE phone = ?", (phone,)).fetchone()
            if existing and existing["password_hash"]:
                error = "این شماره موبایل قبلاً ثبت‌نام شده است."
            else:
                db.execute(
                    """
                    INSERT INTO students (full_name, phone, grade_track, password_hash)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(phone) DO UPDATE SET
                        full_name = COALESCE(NULLIF(excluded.full_name, ''), students.full_name),
                        grade_track = COALESCE(NULLIF(excluded.grade_track, ''), students.grade_track),
                        password_hash = excluded.password_hash
                    """,
                    (full_name, phone, grade_track, generate_password_hash(password)),
                )
                db.commit()
                session.permanent = True
                session["student_phone"] = phone
                return redirect(url_for("student_panel"))

        if is_admin_credentials(phone, password):
            session.permanent = True
            session["is_admin"] = True
            return redirect(url_for("admin"))

        student = db.execute("SELECT * FROM students WHERE phone = ?", (phone,)).fetchone()
        if student and student["password_hash"] and check_password_hash(student["password_hash"], password):
            session.permanent = True
            session["student_phone"] = student["phone"]
            return redirect(url_for("student_panel"))
        error = "شماره موبایل یا رمز عبور اشتباه است (یا رمز برای حساب شما تنظیم نشده)."

    return render_template("login.html", error=error, auth_tab=auth_tab)


@app.route("/logout")
def student_logout():
    session.pop("student_phone", None)
    return redirect(url_for("index"))


@app.route("/panel")
def student_panel():
    db = get_db()
    phone = session.get("student_phone")
    preview_mode = False

    if not phone and session.get("is_admin"):
        preview_mode = True
        phone = normalize_phone(request.args.get("student_phone"))
        if not phone:
            row = db.execute("SELECT phone FROM students ORDER BY id ASC LIMIT 1").fetchone()
            phone = row["phone"] if row else normalize_phone(ADMIN_PHONE)

    if not phone:
        return redirect(url_for("index"))

    student = db.execute("SELECT * FROM students WHERE phone = ?", (phone,)).fetchone()
    exams = db.execute("SELECT * FROM exams ORDER BY id DESC").fetchall()
    enrolled_ids = {
        r["exam_id"]
        for r in db.execute("SELECT exam_id FROM enrollments WHERE phone = ?", (phone,)).fetchall()
    }

    now_str = datetime.now().strftime("%Y/%m/%d %H:%M")
    active_exams = []
    ended_exams = []
    catalog_exams = []

    for e in exams:
        phase = exam_phase(e, now_str)
        is_enrolled = e["id"] in enrolled_ids
        answer_ready = bool(e["show_answer_after"]) and (
            not e["answer_release_at"] or now_str >= e["answer_release_at"]
        )

        subs = db.execute(
            "SELECT * FROM submissions WHERE exam_id = ? ORDER BY score DESC",
            (e["id"],),
        ).fetchall()
        scoreboard, highest_taraaz, participants_count = compute_scoreboard(
            subs, e["taraaz_coef"], e["taraaz_base"]
        )
        my_sub = next((s for s in subs if s["phone"] == phone), None)
        report = scoreboard.get(phone)

        is_absent = (phase == "ended") and is_enrolled and (my_sub is None)
        can_download_q = bool(e["question_file"]) and (
            preview_mode or (not e["registered_only"]) or is_enrolled or (e["absent_access"] and is_absent)
        )
        can_download_a = bool(e["answer_key_file"]) and (
            preview_mode or (answer_ready and ((not e["registered_only"]) or is_enrolled or (e["absent_access"] and is_absent)))
        )

        item = {
            "exam": e,
            "phase": phase,
            "is_enrolled": is_enrolled,
            "is_absent": is_absent,
            "submitted": my_sub is not None,
            "can_download_q": can_download_q,
            "can_download_a": can_download_a,
            "answer_ready": answer_ready,
            "taraaz": report["taraaz"] if report else None,
            "rank": report["rank"] if report else None,
            "participants_count": participants_count,
            "highest_taraaz": highest_taraaz,
            "score": my_sub["score"] if my_sub else None,
        }

        if phase in ("active", "upcoming") and (is_enrolled or not e["registered_only"] or preview_mode):
            active_exams.append(item)

        if phase == "ended" and (is_enrolled or not e["registered_only"] or preview_mode):
            ended_exams.append(item)

        if not is_enrolled:
            catalog_exams.append(item)

    return render_template(
        "panel.html",
        student=student,
        phone_label=phone,
        active_exams=active_exams,
        ended_exams=ended_exams,
        catalog_exams=catalog_exams,
        preview_mode=preview_mode,
    )


@app.route("/panel/enroll/<int:exam_id>", methods=["POST"])
def panel_enroll_exam(exam_id):
    phone = session.get("student_phone")
    if not phone:
        return redirect(url_for("index"))

    db = get_db()
    exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if exam and (not exam["registered_only"] or int(exam["price"] or 0) == 0):
        db.execute(
            "INSERT OR IGNORE INTO enrollments (exam_id, phone) VALUES (?, ?)",
            (exam_id, phone),
        )
        db.commit()
    return redirect(url_for("student_panel"))


@app.route("/uploads/<int:exam_id>/<path:filename>")
def uploaded_file(exam_id, filename):
    db = get_db()
    exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if not exam:
        return "یافت نشد", 404

    phone = current_student_phone(exam_id)
    is_admin = bool(session.get("is_admin"))

    if not is_admin:
        enrolled = bool(
            db.execute(
                "SELECT 1 FROM enrollments WHERE exam_id = ? AND phone = ?",
                (exam_id, phone),
            ).fetchone()
        )
        now_str = datetime.now().strftime("%Y/%m/%d %H:%M")
        phase = exam_phase(exam, now_str)
        submitted = bool(
            db.execute(
                "SELECT 1 FROM submissions WHERE exam_id = ? AND phone = ?",
                (exam_id, phone),
            ).fetchone()
        )
        is_absent = (phase == "ended") and enrolled and (not submitted)
        has_access = (not exam["registered_only"]) or enrolled or (exam["absent_access"] and is_absent)

        if not has_access:
            return "فقط ثبت‌نام‌کننده‌ها دسترسی دارند.", 403

        if filename == exam["answer_key_file"]:
            answer_ready = bool(exam["show_answer_after"]) and (
                not exam["answer_release_at"] or now_str >= exam["answer_release_at"]
            )
            if not answer_ready:
                return "پاسخنامه هنوز منتشر نشده است.", 403

    folder = os.path.join(UPLOAD_ROOT, f"exam_{exam_id}")
    return send_from_directory(folder, filename, as_attachment=False)


@app.route("/exam/<int:exam_id>", methods=["GET", "POST"])
def exam_view(exam_id):
    db = get_db()
    exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if not exam:
        return redirect(url_for("index"))

    now_str = datetime.now().strftime("%Y/%m/%d %H:%M")
    phase = exam_phase(exam, now_str)
    is_ended = phase == "ended"
    answer_ready = bool(exam["show_answer_after"]) and (
        not exam["answer_release_at"] or now_str >= exam["answer_release_at"]
    )

    phone = current_student_phone(exam_id)
    message = None
    error = None
    grade_stats = None

    if request.method == "POST":
        action = request.form.get("action")
        form_phone = normalize_phone(request.form.get("phone"))
        if form_phone and not session.get("student_phone"):
            phone = form_phone
            session[f"student_phone_{exam_id}"] = phone

        if action == "submit_answers":
            if is_ended:
                error = "مهلت ارسال پاسخ این آزمون به پایان رسیده است."
            elif exam["registered_only"]:
                enrolled = db.execute(
                    "SELECT 1 FROM enrollments WHERE exam_id = ? AND phone = ?",
                    (exam_id, phone),
                ).fetchone()
                if not enrolled:
                    error = "شماره شما در لیست دعوت‌شده‌های این آزمون نیست."

            if not error:
                sheet_parts = []
                for key, val in request.form.items():
                    if key.startswith("ans_") and val in ("1", "2", "3", "4", "5"):
                        q_num = key.replace("ans_", "", 1)
                        if q_num.isdigit():
                            sheet_parts.append(f"{q_num}:{val}")

                answers = request.form.get("answers", "").strip()
                if sheet_parts:
                    answers = ",".join(sheet_parts)

                auto_score, grade_stats = grade_submission(db, exam, answers)
                final_score = auto_score if auto_score is not None else float(request.form.get("self_score", 0) or 0)

                db.execute(
                    """
                    INSERT INTO submissions (exam_id, phone, answers, score, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(exam_id, phone) DO UPDATE SET
                        answers = excluded.answers,
                        score = excluded.score,
                        created_at = excluded.created_at
                    """,
                    (exam_id, phone, answers, final_score, datetime.utcnow().isoformat()),
                )
                db.commit()
                message = "پاسخنامه شما ثبت و تصحیح شد."

    submissions = db.execute(
        "SELECT * FROM submissions WHERE exam_id = ? ORDER BY score DESC",
        (exam_id,),
    ).fetchall()
    scoreboard, highest_taraaz, participants_count = compute_scoreboard(
        submissions, exam["taraaz_coef"], exam["taraaz_base"]
    )

    enrolled_phones = {
        r["phone"]
        for r in db.execute("SELECT phone FROM enrollments WHERE exam_id = ?", (exam_id,)).fetchall()
    }
    submitted_phones = {s["phone"] for s in submissions}
    is_absent_after_exam = is_ended and (phone in enrolled_phones) and (phone not in submitted_phones)

    can_view_questions = (
        (not exam["registered_only"])
        or (phone in enrolled_phones)
        or (exam["absent_access"] and is_absent_after_exam)
    )

    exam_keys = db.execute(
        "SELECT question_no, score_weight FROM exam_keys WHERE exam_id = ? ORDER BY question_no",
        (exam_id,),
    ).fetchall()

    my_sub = next((s for s in submissions if s["phone"] == phone), None)
    saved_answers_map = parse_answers_map(my_sub["answers"]) if my_sub else {}
    user_report = scoreboard.get(phone)

    return render_template(
        "exam.html",
        exam=exam,
        phone=phone,
        message=message,
        error=error,
        exam_keys=exam_keys,
        saved_answers_map=saved_answers_map,
        grade_stats=grade_stats,
        is_ended=is_ended,
        answer_ready=answer_ready,
        can_view_questions=can_view_questions,
        is_absent_after_exam=is_absent_after_exam,
        participants_count=participants_count,
        highest_taraaz=highest_taraaz,
        user_report=user_report,
    )


@app.route("/admin", methods=["GET", "POST"])
def admin():
    db = get_db()

    if request.method == "POST" and not session.get("is_admin"):
        phone = normalize_phone(request.form.get("phone"))
        password = (request.form.get("password") or "").strip()
        if is_admin_credentials(phone, password):
            session.permanent = True
            session["is_admin"] = True
            return redirect(url_for("admin"))
        return render_template("admin.html", logged_in=False, error="اطلاعات ورود اشتباه است.")

    if request.args.get("logout"):
        session.pop("is_admin", None)
        return redirect(url_for("admin"))

    if not session.get("is_admin"):
        return render_template("admin.html", logged_in=False, error=None)

    if request.method == "POST":
        action = request.form.get("action")

        if action == "create_exam":
            f = request.form
            report_mode = f.get("report_access_mode", "scheduled")
            release_at = None if report_mode == "immediate" else (f.get("answer_release_at", "").strip() or None)

            cur = db.execute(
                """
                INSERT INTO exams (
                    title, price, question_mode, question_file, answer_key_file, file_description,
                    has_negative, neg_ratio, registered_only, same_grade_only, absent_access,
                    allow_edit_before_report, show_answer_after, in_person_exam,
                    start_at, end_at, answer_release_at,
                    show_participants_count, show_total_score, show_highest_taraaz,
                    show_rank, show_top_ranks, top_ranks_count,
                    taraaz_coef, taraaz_base, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f.get("title", "").strip(),
                    int(f.get("price", 0) or 0),
                    f.get("question_mode", "pdf"),
                    None,
                    None,
                    f.get("file_description", "").strip() or None,
                    1 if f.get("has_negative") else 0,
                    int(f.get("neg_ratio", 3) or 3),
                    1 if f.get("registered_only") else 0,
                    1 if f.get("same_grade_only") else 0,
                    1 if f.get("absent_access") else 0,
                    1 if f.get("allow_edit_before_report") else 0,
                    1 if f.get("show_answer_after") else 0,
                    1 if f.get("in_person_exam") else 0,
                    f.get("start_at", "").strip() or None,
                    f.get("end_at", "").strip() or None,
                    release_at,
                    1 if f.get("show_participants_count") else 0,
                    1 if f.get("show_total_score") else 0,
                    1 if f.get("show_highest_taraaz") else 0,
                    1 if f.get("show_rank") else 0,
                    1 if f.get("show_top_ranks") else 0,
                    int(f.get("top_ranks_count", 100) or 100),
                    int(f.get("taraaz_coef", 1000) or 1000),
                    int(f.get("taraaz_base", 5000) or 5000),
                    datetime.utcnow().isoformat(),
                ),
            )
            exam_id = cur.lastrowid

            bulk_keys = (f.get("bulk_keys") or "").strip()
            if bulk_keys:
                for q_no, opt in parse_answers_map(bulk_keys).items():
                    db.execute(
                        """
                        INSERT INTO exam_keys (exam_id, question_no, correct_option, score_weight)
                        VALUES (?, ?, ?, 1.0)
                        ON CONFLICT(exam_id, question_no) DO UPDATE SET correct_option = excluded.correct_option
                        """,
                        (exam_id, q_no, opt),
                    )

            q_file = save_exam_file(exam_id, request.files.get("question_file"), "questions")
            a_file = save_exam_file(exam_id, request.files.get("answer_key_file"), "answers")
            db.execute(
                "UPDATE exams SET question_file = ?, answer_key_file = ? WHERE id = ?",
                (q_file, a_file, exam_id),
            )
            db.commit()
            return redirect(url_for("admin", invite_exam_id=exam_id))

        if action == "add_student":
            full_name = request.form.get("full_name", "").strip()
            phone = normalize_phone(request.form.get("phone"))
            grade_track = request.form.get("grade_track", "").strip()
            raw_pass = request.form.get("password", "").strip()
            pw_hash = generate_password_hash(raw_pass) if raw_pass else ""

            if phone:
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

        if action == "invite_students":
            exam_id = int(request.form["exam_id"])
            clear_flag = request.form.get("clear_invited") == "1"

            db.execute("DELETE FROM enrollments WHERE exam_id = ?", (exam_id,))
            if not clear_flag:
                phones = {normalize_phone(p) for p in request.form.getlist("invite_phones[]") if normalize_phone(p)}
                bulk_phones = request.form.get("bulk_phones", "")
                for token in bulk_phones.replace("،", ",").replace("\n", ",").split(","):
                    clean = normalize_phone(token)
                    if clean:
                        phones.add(clean)
                        db.execute(
                            "INSERT OR IGNORE INTO students (full_name, phone, grade_track, password_hash) VALUES ('', ?, '', '')",
                            (clean,),
                        )
                for phone in phones:
                    db.execute(
                        "INSERT OR IGNORE INTO enrollments (exam_id, phone) VALUES (?, ?)",
                        (exam_id, phone),
                    )
            db.commit()
            return redirect(url_for("admin", invite_exam_id=exam_id))

    exams = db.execute("SELECT * FROM exams ORDER BY id DESC").fetchall()
    students = db.execute("SELECT * FROM students ORDER BY id DESC").fetchall()
    enrollment_rows = db.execute("SELECT exam_id, phone FROM enrollments").fetchall()
    enrolled_map = {}
    for r in enrollment_rows:
        enrolled_map.setdefault(r["exam_id"], []).append(r["phone"])

    selected_invite_exam_id = request.args.get("invite_exam_id", type=int)
    if not selected_invite_exam_id and exams:
        selected_invite_exam_id = exams[0]["id"]

    return render_template(
        "admin.html",
        logged_in=True,
        exams=exams,
        students=students,
        enrolled_map=enrolled_map,
        selected_invite_exam_id=selected_invite_exam_id,
    )


@app.route("/admin/exam/<int:exam_id>/edit", methods=["GET", "POST"])
def edit_exam(exam_id):
    if not session.get("is_admin"):
        return redirect(url_for("admin"))

    db = get_db()
    exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if not exam:
        return redirect(url_for("admin"))

    message = None
    if request.method == "POST":
        action = request.form.get("action", "update_exam")
        f = request.form

        if action == "save_keys":
            bulk_text = f.get("bulk_keys", "").strip()
            db.execute("DELETE FROM exam_keys WHERE exam_id = ?", (exam_id,))
            if bulk_text:
                pairs = parse_answers_map(bulk_text)
                for q_no, opt in pairs.items():
                    db.execute(
                        """
                        INSERT INTO exam_keys (exam_id, question_no, correct_option, score_weight)
                        VALUES (?, ?, ?, 1.0)
                        ON CONFLICT(exam_id, question_no) DO UPDATE SET correct_option = excluded.correct_option
                        """,
                        (exam_id, q_no, opt),
                    )
            db.commit()
            message = "کلید سوالات ذخیره شد."
        else:
            report_mode = f.get("report_access_mode", "scheduled")
            release_at = None if report_mode == "immediate" else (f.get("answer_release_at", "").strip() or None)

            q_file = exam["question_file"]
            a_file = exam["answer_key_file"]
            new_q = save_exam_file(exam_id, request.files.get("question_file"), "questions")
            new_a = save_exam_file(exam_id, request.files.get("answer_key_file"), "answers")
            if new_q:
                delete_exam_file(exam_id, q_file)
                q_file = new_q
            if new_a:
                delete_exam_file(exam_id, a_file)
                a_file = new_a

            db.execute(
                """
                UPDATE exams SET
                    title = ?,
                    price = ?,
                    question_mode = ?,
                    question_file = ?,
                    answer_key_file = ?,
                    file_description = ?,
                    has_negative = ?,
                    neg_ratio = ?,
                    registered_only = ?,
                    same_grade_only = ?,
                    absent_access = ?,
                    allow_edit_before_report = ?,
                    show_answer_after = ?,
                    in_person_exam = ?,
                    start_at = ?,
                    end_at = ?,
                    answer_release_at = ?,
                    show_participants_count = ?,
                    show_total_score = ?,
                    show_highest_taraaz = ?,
                    show_rank = ?,
                    show_top_ranks = ?,
                    top_ranks_count = ?,
                    taraaz_coef = ?,
                    taraaz_base = ?
                WHERE id = ?
                """,
                (
                    f.get("title", exam["title"]).strip(),
                    int(f.get("price", exam["price"] or 0) or 0),
                    f.get("question_mode", exam["question_mode"] or "pdf"),
                    q_file,
                    a_file,
                    f.get("file_description", "").strip() or None,
                    1 if f.get("has_negative") else 0,
                    int(f.get("neg_ratio", exam["neg_ratio"] or 3) or 3),
                    1 if f.get("registered_only") else 0,
                    1 if f.get("same_grade_only") else 0,
                    1 if f.get("absent_access") else 0,
                    1 if f.get("allow_edit_before_report") else 0,
                    1 if f.get("show_answer_after") else 0,
                    1 if f.get("in_person_exam") else 0,
                    f.get("start_at", "").strip() or None,
                    f.get("end_at", "").strip() or None,
                    release_at,
                    1 if f.get("show_participants_count") else 0,
                    1 if f.get("show_total_score") else 0,
                    1 if f.get("show_highest_taraaz") else 0,
                    1 if f.get("show_rank") else 0,
                    1 if f.get("show_top_ranks") else 0,
                    int(f.get("top_ranks_count", exam["top_ranks_count"] or 100) or 100),
                    int(f.get("taraaz_coef", exam["taraaz_coef"] or 1000) or 1000),
                    int(f.get("taraaz_base", exam["taraaz_base"] or 5000) or 5000),
                    exam_id,
                ),
            )
            db.commit()
            message = "تغییرات آزمون ذخیره شد."

        exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()

    keys = db.execute(
        "SELECT question_no, correct_option FROM exam_keys WHERE exam_id = ? ORDER BY question_no",
        (exam_id,),
    ).fetchall()
    bulk_keys = ", ".join(f"{k['question_no']}:{k['correct_option']}" for k in keys)

    return render_template("edit_exam.html", exam=exam, bulk_keys=bulk_keys, message=message)


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
