import os
import sqlite3
from datetime import datetime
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

            has_negative INTEGER NOT NULL DEFAULT 1,
            neg_ratio INTEGER NOT NULL DEFAULT 3,
            registered_only INTEGER NOT NULL DEFAULT 1,
            absent_access INTEGER NOT NULL DEFAULT 1,
            show_answer_after INTEGER NOT NULL DEFAULT 1,

            start_at TEXT,
            end_at TEXT,
            answer_release_at TEXT,

            show_participants_count INTEGER NOT NULL DEFAULT 1,
            show_highest_taraaz INTEGER NOT NULL DEFAULT 1,
            show_rank INTEGER NOT NULL DEFAULT 1,
            taraaz_coef INTEGER NOT NULL DEFAULT 1000,
            taraaz_base INTEGER NOT NULL DEFAULT 5000,

            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL UNIQUE,
            grade_track TEXT NOT NULL DEFAULT ''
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
    ensure_column(db, "exams", "answer_key_file", "TEXT")
    ensure_column(db, "exams", "answer_release_at", "TEXT")
    ensure_column(db, "exams", "show_highest_taraaz", "INTEGER NOT NULL DEFAULT 1")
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
        digits = [int(ch) for ch in (raw_text or "") if ch in "1234"]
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


@app.route("/")
def index():
    db = get_db()
    exams = db.execute("SELECT * FROM exams ORDER BY id DESC").fetchall()
    return render_template("index.html", exams=exams)


@app.route("/uploads/<int:exam_id>/<path:filename>")
def uploaded_file(exam_id, filename):
    db = get_db()
    exam = db.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if not exam:
        return "یافت نشد", 404

    phone = session.get(f"student_phone_{exam_id}", "")
    is_admin = bool(session.get("is_admin"))

    if not is_admin:
        if exam["registered_only"]:
            enrolled = db.execute(
                "SELECT 1 FROM enrollments WHERE exam_id = ? AND phone = ?",
                (exam_id, phone),
            ).fetchone()
            if not enrolled:
                return "فقط ثبت‌نام‌کننده‌ها دسترسی دارند.", 403

        if filename == exam["answer_key_file"]:
            now_str = datetime.now().strftime("%Y/%m/%d %H:%M")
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
    is_ended = bool(exam["end_at"]) and now_str >= exam["end_at"]
    answer_ready = bool(exam["show_answer_after"]) and (
        not exam["answer_release_at"] or now_str >= exam["answer_release_at"]
    )

    phone = session.get(f"student_phone_{exam_id}", "")
    message = None
    error = None
    grade_stats = None

    if request.method == "POST":
        action = request.form.get("action")
        phone = request.form.get("phone", "").strip()
        session[f"student_phone_{exam_id}"] = phone

        if action == "submit_answers":
            if exam["registered_only"]:
                enrolled = db.execute(
                    "SELECT 1 FROM enrollments WHERE exam_id = ? AND phone = ?",
                    (exam_id, phone),
                ).fetchone()
                if not enrolled:
                    error = "شماره شما در لیست دعوت‌شده‌های این آزمون نیست."

            if not error:
                answers = request.form.get("answers", "").strip()
                auto_score, grade_stats = grade_submission(db, exam, answers)
                if auto_score is not None:
                    final_score = auto_score
                else:
                    final_score = float(request.form.get("self_score", 0) or 0)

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

    has_keys = bool(
        db.execute("SELECT 1 FROM exam_keys WHERE exam_id = ? LIMIT 1", (exam_id,)).fetchone()
    )
    user_report = scoreboard.get(phone)

    return render_template(
        "exam.html",
        exam=exam,
        phone=phone,
        message=message,
        error=error,
        has_keys=has_keys,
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
        if (
            request.form.get("phone", "").strip() == ADMIN_PHONE
            and request.form.get("password", "").strip() == ADMIN_PASSWORD
        ):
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
            cur = db.execute(
                """
                INSERT INTO exams (
                    title, price, question_mode, question_file, answer_key_file,
                    has_negative, neg_ratio, registered_only, absent_access, show_answer_after,
                    start_at, end_at, answer_release_at,
                    show_participants_count, show_highest_taraaz, show_rank,
                    taraaz_coef, taraaz_base, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f.get("title", "").strip(),
                    int(f.get("price", 0) or 0),
                    f.get("question_mode", "pdf"),
                    None,
                    None,
                    1 if f.get("has_negative") else 0,
                    int(f.get("neg_ratio", 3) or 3),
                    1 if f.get("registered_only") else 0,
                    1 if f.get("absent_access") else 0,
                    1 if f.get("show_answer_after") else 0,
                    f.get("start_at", "").strip() or None,
                    f.get("end_at", "").strip() or None,
                    f.get("answer_release_at", "").strip() or None,
                    1 if f.get("show_participants_count") else 0,
                    1 if f.get("show_highest_taraaz") else 0,
                    1 if f.get("show_rank") else 0,
                    int(f.get("taraaz_coef", 1000) or 1000),
                    int(f.get("taraaz_base", 5000) or 5000),
                    datetime.utcnow().isoformat(),
                ),
            )
            exam_id = cur.lastrowid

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
            phone = request.form.get("phone", "").strip()
            grade_track = request.form.get("grade_track", "").strip()
            if phone:
                db.execute(
                    """
                    INSERT INTO students (full_name, phone, grade_track)
                    VALUES (?, ?, ?)
                    ON CONFLICT(phone) DO UPDATE SET
                        full_name = COALESCE(NULLIF(excluded.full_name, ''), students.full_name),
                        grade_track = COALESCE(NULLIF(excluded.grade_track, ''), students.grade_track)
                    """,
                    (full_name, phone, grade_track),
                )
                db.commit()
            return redirect(url_for("admin"))

        if action == "invite_students":
            exam_id = int(request.form["exam_id"])
            phones = set(request.form.getlist("invite_phones[]"))

            bulk_phones = request.form.get("bulk_phones", "")
            for token in bulk_phones.replace("،", ",").replace("\n", ",").split(","):
                clean = token.strip()
                if clean:
                    phones.add(clean)
                    db.execute(
                        "INSERT OR IGNORE INTO students (full_name, phone, grade_track) VALUES ('', ?, '')",
                        (clean,),
                    )

            db.execute("DELETE FROM enrollments WHERE exam_id = ?", (exam_id,))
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
        enrolled_map.setdefault(r["exam_id"], set()).add(r["phone"])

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
                        "INSERT INTO exam_keys (exam_id, question_no, correct_option, score_weight) VALUES (?, ?, ?, 1.0)",
                        (exam_id, q_no, opt),
                    )
            else:
                q_nos = f.getlist("q_no[]")
                q_opts = f.getlist("q_opt[]")
                q_weights = f.getlist("q_weight[]")
                for no_s, opt_s, w_s in zip(q_nos, q_opts, q_weights):
                    if no_s.isdigit() and opt_s in ("1", "2", "3", "4"):
                        db.execute(
                            "INSERT INTO exam_keys (exam_id, question_no, correct_option, score_weight) VALUES (?, ?, ?, ?)",
                            (exam_id, int(no_s), int(opt_s), float(w_s or 1.0)),
                        )

            subs = db.execute("SELECT id, answers FROM submissions WHERE exam_id = ?", (exam_id,)).fetchall()
            for s in subs:
                new_score, _ = grade_submission(db, exam, s["answers"])
                if new_score is not None:
                    db.execute("UPDATE submissions SET score = ? WHERE id = ?", (new_score, s["id"]))

            db.commit()
            return redirect(url_for("edit_exam", exam_id=exam_id, saved="keys"))

        remove_q = bool(f.get("remove_question_file"))
        remove_a = bool(f.get("remove_answer_key_file"))

        new_q = save_exam_file(exam_id, request.files.get("question_file"), "questions")
        new_a = save_exam_file(exam_id, request.files.get("answer_key_file"), "answers")

        if remove_q:
            delete_exam_file(exam_id, exam["question_file"])
            q_file = None
        else:
            if new_q and exam["question_file"] and new_q != exam["question_file"]:
                delete_exam_file(exam_id, exam["question_file"])
            q_file = new_q or exam["question_file"]

        if remove_a:
            delete_exam_file(exam_id, exam["answer_key_file"])
            a_file = None
        else:
            if new_a and exam["answer_key_file"] and new_a != exam["answer_key_file"]:
                delete_exam_file(exam_id, exam["answer_key_file"])
            a_file = new_a or exam["answer_key_file"]

        db.execute(
            """
            UPDATE exams SET
                title = ?, price = ?, question_mode = ?,
                question_file = ?, answer_key_file = ?,
                has_negative = ?, neg_ratio = ?, registered_only = ?,
                absent_access = ?, show_answer_after = ?,
                start_at = ?, end_at = ?, answer_release_at = ?,
                show_participants_count = ?, show_highest_taraaz = ?, show_rank = ?,
                taraaz_coef = ?, taraaz_base = ?
            WHERE id = ?
            """,
            (
                f.get("title", "").strip(),
                int(f.get("price", 0) or 0),
                f.get("question_mode", "pdf"),
                q_file,
                a_file,
                1 if f.get("has_negative") else 0,
                int(f.get("neg_ratio", 3) or 3),
                1 if f.get("registered_only") else 0,
                1 if f.get("absent_access") else 0,
                1 if f.get("show_answer_after") else 0,
                f.get("start_at", "").strip() or None,
                f.get("end_at", "").strip() or None,
                f.get("answer_release_at", "").strip() or None,
                1 if f.get("show_participants_count") else 0,
                1 if f.get("show_highest_taraaz") else 0,
                1 if f.get("show_rank") else 0,
                int(f.get("taraaz_coef", 1000) or 1000),
                int(f.get("taraaz_base", 5000) or 5000),
                exam_id,
            ),
        )
        db.commit()
        return redirect(url_for("edit_exam", exam_id=exam_id, saved="exam"))

    keys = db.execute(
        "SELECT * FROM exam_keys WHERE exam_id = ? ORDER BY question_no",
        (exam_id,),
    ).fetchall()
    return render_template("edit_exam.html", exam=exam, keys=keys, saved=request.args.get("saved"))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", 5000)), debug=True)