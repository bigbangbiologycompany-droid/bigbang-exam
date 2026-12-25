import os
import sqlite3
import math
from datetime import datetime
from functools import wraps
from flask import (
    Flask, render_template, request, redirect, url_for, session, flash, jsonify
)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "bigbang-super-secret-key-1406")

DB_PATH = os.environ.get("DATABASE_PATH", "bigbang.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db()
    cur = conn.cursor()

    # جدول کاربران (دانش‌آموز و ادمین)
    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        full_name TEXT NOT NULL,
        phone TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # جدول آزمون‌ها
    cur.execute("""
    CREATE TABLE IF NOT EXISTS exams (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT NOT NULL,
        subject TEXT DEFAULT 'زیست‌شناسی',
        duration_minutes INTEGER NOT NULL DEFAULT 30,
        has_negative INTEGER DEFAULT 1,
        is_active INTEGER DEFAULT 1,
        description TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
    """)

    # جدول سوالات
    cur.execute("""
    CREATE TABLE IF NOT EXISTS questions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        exam_id INTEGER NOT NULL,
        text TEXT NOT NULL,
        option_1 TEXT NOT NULL,
        option_2 TEXT NOT NULL,
        option_3 TEXT NOT NULL,
        option_4 TEXT NOT NULL,
        correct_option INTEGER NOT NULL,
        explanation TEXT DEFAULT '',
        topic TEXT DEFAULT '',
        image_url TEXT DEFAULT '',
        FOREIGN KEY (exam_id) REFERENCES exams(id) ON DELETE CASCADE
    )
    """)

    # جدول نتایج / کارنامه‌ها
    cur.execute("""
    CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        exam_id INTEGER NOT NULL,
        correct_count INTEGER NOT NULL,
        wrong_count INTEGER NOT NULL,
        blank_count INTEGER NOT NULL,
        percentage REAL NOT NULL,
        answers_json TEXT NOT NULL,
        submitted_at TEXT DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id),
        FOREIGN KEY (exam_id) REFERENCES exams(id)
    )
    """)

    # ساخت اکانت ادمین پیش‌فرض (می‌تونی از Environment Variables هم تغییرش بدی)
    admin_phone = os.environ.get("ADMIN_PHONE", "09120000000")
    admin_pass = os.environ.get("ADMIN_PASSWORD", "Bigbang@1406")
    cur.execute("SELECT id FROM users WHERE phone = ?", (admin_phone,))
    if not cur.fetchone():
        cur.execute(
            "INSERT INTO users (full_name, phone, password_hash, is_admin) VALUES (?, ?, ?, 1)",
            ("حمید (مدیریت بیگ بنگ)", admin_phone, generate_password_hash(admin_pass)),
        )

    conn.commit()
    conn.close()


init_db()


# --- دکوراتورهای دسترسی ---
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("لطفاً ابتدا وارد حساب کاربری خود شوید.", "warning")
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return wrapper


def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session or not session.get("is_admin"):
            flash("شما دسترسی به پنل مدیریت را ندارید.", "danger")
            return redirect(url_for("index"))
        return f(*args, **kwargs)
    return wrapper


# --- محاسبه درصد و تراز ---
def calculate_score(correct, wrong, total, has_negative=True):
    if total == 0:
        return 0.0
    if has_negative:
        pct = ((3 * correct - wrong) / (3 * total)) * 100
    else:
        pct = (correct / total) * 100
    return round(pct, 2)


def calculate_rank_and_taraz(exam_id, user_percentage):
    conn = get_db()
    rows = conn.execute(
        "SELECT percentage FROM attempts WHERE exam_id = ? ORDER BY percentage DESC",
        (exam_id,),
    ).fetchall()
    conn.close()

    scores = [r["percentage"] for r in rows]
    if not scores:
        return 1, 1, 5000

    # رتبه
    rank = 1
    for s in scores:
        if s > user_percentage:
            rank += 1
    total_participants = len(scores)

    # تراز استاندارد (میانگین و انحراف معیار)
    mean = sum(scores) / len(scores)
    variance = sum((x - mean) ** 2 for x in scores) / len(scores)
    std = math.sqrt(variance)
    if std == 0:
        taraz = 5000 + int(user_percentage * 20)
    else:
        z = (user_percentage - mean) / std
        taraz = int(5000 + (z * 1000))
    taraz = max(1000, min(11000, taraz))

    return rank, total_participants, taraz


# --- روت‌های عمومی ---
@app.route("/")
def index():
    conn = get_db()
    exams = conn.execute("""
        SELECT e.*, (SELECT COUNT(*) FROM questions q WHERE q.exam_id = e.id) as q_count
        FROM exams e
        WHERE e.is_active = 1
        ORDER BY e.id DESC
    """).fetchall()
    conn.close()
    return render_template("index.html", exams=exams)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        full_name = request.form.get("full_name", "").strip()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")

        if not full_name or not phone or len(password) < 4:
            flash("لطفاً تمام فیلدها را کامل پر کنید (رمز عبور حداقل ۴ کاراکتر).", "danger")
            return redirect(url_for("register"))

        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO users (full_name, phone, password_hash) VALUES (?, ?, ?)",
                (full_name, phone, generate_password_hash(password)),
            )
            conn.commit()
            flash("ثبت‌نام با موفقیت انجام شد! حالا وارد شوید.", "success")
            return redirect(url_for("login"))
        except sqlite3.IntegrityError:
            flash("این شماره موبایل قبلاً ثبت شده است.", "danger")
        finally:
            conn.close()
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")

        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE phone = ?", (phone,)).fetchone()
        conn.close()

        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["full_name"] = user["full_name"]
            session["is_admin"] = bool(user["is_admin"])
            flash(f"{user['full_name']} عزیز، خوش آمدی!", "success")
            if user["is_admin"]:
                return redirect(url_for("admin_dashboard"))
            return redirect(url_for("student_dashboard"))
        flash("شماره موبایل یا رمز عبور اشتباه است.", "danger")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("با موفقیت خارج شدید.", "info")
    return redirect(url_for("index"))


# --- پنل دانش‌آموز ---
@app.route("/dashboard")
@login_required
def student_dashboard():
    conn = get_db()
    exams = conn.execute("""
        SELECT e.*, (SELECT COUNT(*) FROM questions q WHERE q.exam_id = e.id) as q_count
        FROM exams e
        WHERE e.is_active = 1
        ORDER BY e.id DESC
    """).fetchall()
    attempts = conn.execute("""
        SELECT a.*, e.title as exam_title, e.subject
        FROM attempts a
        JOIN exams e ON e.id = a.exam_id
        WHERE a.user_id = ?
        ORDER BY a.id DESC
    """, (session["user_id"],)).fetchall()
    conn.close()
    return render_template("dashboard.html", exams=exams, attempts=attempts)


@app.route("/exam/<int:exam_id>")
@login_required
def take_exam(exam_id):
    conn = get_db()
    exam = conn.execute("SELECT * FROM exams WHERE id = ? AND is_active = 1", (exam_id,)).fetchone()
    if not exam:
        conn.close()
        flash("آزمون یافت نشد یا غیرفعال است.", "danger")
        return redirect(url_for("student_dashboard"))

    questions = conn.execute("SELECT * FROM questions WHERE exam_id = ? ORDER BY id ASC", (exam_id,)).fetchall()
    conn.close()
    return render_template("exam.html", exam=exam, questions=questions)


@app.route("/exam/<int:exam_id>/submit", methods=["POST"])
@login_required
def submit_exam(exam_id):
    import json
    conn = get_db()
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    questions = conn.execute("SELECT * FROM questions WHERE exam_id = ?", (exam_id,)).fetchall()

    correct = wrong = blank = 0
    answers = {}

    for q in questions:
        chosen = request.form.get(f"q_{q['id']}")
        if not chosen:
            blank += 1
            answers[str(q["id"])] = 0
        else:
            chosen_int = int(chosen)
            answers[str(q["id"])] = chosen_int
            if chosen_int == q["correct_option"]:
                correct += 1
            else:
                wrong += 1

    pct = calculate_score(correct, wrong, len(questions), bool(exam["has_negative"]))

    cur = conn.cursor()
    cur.execute("""
        INSERT INTO attempts (user_id, exam_id, correct_count, wrong_count, blank_count, percentage, answers_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (session["user_id"], exam_id, correct, wrong, blank, pct, json.dumps(answers)))
    attempt_id = cur.lastrowid
    conn.commit()
    conn.close()

    return redirect(url_for("view_report", attempt_id=attempt_id))


@app.route("/report/<int:attempt_id>")
@login_required
def view_report(attempt_id):
    import json
    conn = get_db()
    attempt = conn.execute("""
        SELECT a.*, e.title as exam_title, e.subject, e.has_negative, u.full_name
        FROM attempts a
        JOIN exams e ON e.id = a.exam_id
        JOIN users u ON u.id = a.user_id
        WHERE a.id = ?
    """, (attempt_id,)).fetchone()

    if not attempt:
        conn.close()
        flash("کارنامه یافت نشد.", "danger")
        return redirect(url_for("student_dashboard"))

    if attempt["user_id"] != session["user_id"] and not session.get("is_admin"):
        conn.close()
        flash("شما اجازه مشاهده این کارنامه را ندارید.", "danger")
        return redirect(url_for("student_dashboard"))

    questions = conn.execute("SELECT * FROM questions WHERE exam_id = ? ORDER BY id ASC", (attempt["exam_id"],)).fetchall()
    conn.close()

    answers = json.loads(attempt["answers_json"])
    rank, total_participants, taraz = calculate_rank_and_taraz(attempt["exam_id"], attempt["percentage"])

    return render_template(
        "report.html",
        attempt=attempt,
        questions=questions,
        answers=answers,
        rank=rank,
        total_participants=total_participants,
        taraz=taraz,
    )


# --- پنل مدیریت (ادمین) ---
@app.route("/admin")
@admin_required
def admin_dashboard():
    conn = get_db()
    exams = conn.execute("""
        SELECT e.*,
               (SELECT COUNT(*) FROM questions q WHERE q.exam_id = e.id) as q_count,
               (SELECT COUNT(*) FROM attempts a WHERE a.exam_id = e.id) as attempt_count
        FROM exams e
        ORDER BY e.id DESC
    """).fetchall()
    students_count = conn.execute("SELECT COUNT(*) as c FROM users WHERE is_admin = 0").fetchone()["c"]
    attempts_count = conn.execute("SELECT COUNT(*) as c FROM attempts").fetchone()["c"]
    conn.close()
    return render_template(
        "admin.html",
        exams=exams,
        students_count=students_count,
        attempts_count=attempts_count,
    )


@app.route("/admin/exam/create", methods=["POST"])
@admin_required
def create_exam():
    title = request.form.get("title", "").strip()
    subject = request.form.get("subject", "زیست‌شناسی").strip()
    duration = int(request.form.get("duration_minutes", 30))
    has_negative = 1 if request.form.get("has_negative") == "on" else 0
    description = request.form.get("description", "").strip()

    conn = get_db()
    conn.execute("""
        INSERT INTO exams (title, subject, duration_minutes, has_negative, description)
        VALUES (?, ?, ?, ?, ?)
    """, (title, subject, duration, has_negative, description))
    conn.commit()
    conn.close()
    flash("آزمون جدید با موفقیت ساخته شد.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/exam/<int:exam_id>/questions", methods=["GET", "POST"])
@admin_required
def manage_questions(exam_id):
    conn = get_db()
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    if not exam:
        conn.close()
        flash("آزمون یافت نشد.", "danger")
        return redirect(url_for("admin_dashboard"))

    if request.method == "POST":
        text = request.form.get("text", "").strip()
        op1 = request.form.get("option_1", "").strip()
        op2 = request.form.get("option_2", "").strip()
        op3 = request.form.get("option_3", "").strip()
        op4 = request.form.get("option_4", "").strip()
        correct = int(request.form.get("correct_option", 1))
        explanation = request.form.get("explanation", "").strip()
        topic = request.form.get("topic", "").strip()
        image_url = request.form.get("image_url", "").strip()

        conn.execute("""
            INSERT INTO questions (exam_id, text, option_1, option_2, option_3, option_4, correct_option, explanation, topic, image_url)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (exam_id, text, op1, op2, op3, op4, correct, explanation, topic, image_url))
        conn.commit()
        flash("سوال جدید به آزمون اضافه شد.", "success")
        return redirect(url_for("manage_questions", exam_id=exam_id))

    questions = conn.execute("SELECT * FROM questions WHERE exam_id = ? ORDER BY id ASC", (exam_id,)).fetchall()
    conn.close()
    return render_template("manage_questions.html", exam=exam, questions=questions)


@app.route("/admin/exam/<int:exam_id>/results")
@admin_required
def exam_results(exam_id):
    conn = get_db()
    exam = conn.execute("SELECT * FROM exams WHERE id = ?", (exam_id,)).fetchone()
    results = conn.execute("""
        SELECT a.*, u.full_name, u.phone
        FROM attempts a
        JOIN users u ON u.id = a.user_id
        WHERE a.exam_id = ?
        ORDER BY a.percentage DESC
    """, (exam_id,)).fetchall()
    conn.close()
    return render_template("exam_results.html", exam=exam, results=results)


if __name__ == "__main__":
    app.run(debug=True, port=5000)