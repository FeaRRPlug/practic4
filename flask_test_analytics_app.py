# -*- coding: utf-8 -*-
"""
Flask Web App: Automated Test Result Processing & Analytical Reports
===================================================================

Тема: "Разработка автоматизированной системы обработки результатов тестирования и подготовки аналитических отчетов"

Стек: Flask + SQLite (SQLAlchemy) + Bootstrap 5 (CDN) + Chart.js (CDN)
Роли: student, teacher, admin

Возможности:
- Регистрация/вход по email + роли (teacher/admin по коду).
- Преподаватели/админы создают тесты и вопросы (single + open).
- Индивидуальные варианты: порядок вопросов и вариантов перемешивается и сохраняется.
- Прохождение тестов студентами, автооценка single, ручная проверка open.
- Отчёты по тестам (сводка, гистограмма, сложные вопросы), экспорты CSV.
- Группы, назначение тестов группам/пользователям (окно доступности, лимит попыток).
- Нормализованные таблицы вариантов/ответов (choice/answer_choice) и лог ревью (review) — с обратной совместимостью.

Как запустить (dev):
1) pip install flask sqlalchemy flask_sqlalchemy
2) export FLASK_APP=flask_test_analytics_app.py
   export SECRET_KEY="dev-key"
   export TEACHER_CODE="teach123"
   export ADMIN_CODE="admin123"
3) flask run --debug --host=0.0.0.0 --port=5000

Открой http://127.0.0.1:5000

Примечание: Если у вас уже есть старый app.db, а схема отличается, проще удалить app.db и перезапустить,
чтобы создалась свежая схема. Если в БД уже есть таблицы choice/answer_choice/review — код их подхватит.
"""
import os
import io
import csv
import json
import random
import datetime as dt
from functools import wraps

from flask import (
    Flask, render_template, render_template_string, request, redirect, url_for,
    session, send_file, flash, abort
)
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func, case, and_, or_

# ===================== APP & DB =====================
app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev-key')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///app.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
db = SQLAlchemy(app)

# ===================== MODELS =====================

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120))
    email = db.Column(db.String(180), unique=True, nullable=False)
    role = db.Column(db.String(20), default='student')  # student | teacher | admin
    created_at = db.Column(db.DateTime, default=dt.datetime.utcnow)

    tests = db.relationship('Test', backref='owner', lazy=True)
    attempts = db.relationship('Attempt', backref='user', lazy=True)

# --- Groups & Assignments ---

class Group(db.Model):
    __tablename__ = 'group'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)

class UserGroup(db.Model):
    __tablename__ = 'user_group'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey('group.id'), nullable=False)

    user = db.relationship('User', backref=db.backref('user_groups', cascade='all, delete-orphan'))
    group = db.relationship('Group', backref=db.backref('user_groups', cascade='all, delete-orphan'))

class Assignment(db.Model):
    """Назначение теста группе или конкретному пользователю."""
    __tablename__ = 'assignment'
    id = db.Column(db.Integer, primary_key=True)
    test_id = db.Column(db.Integer, db.ForeignKey('test.id'), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey('group.id'))
    user_id  = db.Column(db.Integer, db.ForeignKey('user.id'))
    start_at = db.Column(db.DateTime)
    end_at   = db.Column(db.DateTime)
    max_attempts = db.Column(db.Integer)  # None = без ограничений

    # Важные связи (для шаблонов, e.g. a.test.title)
    test  = db.relationship('Test',  lazy='joined', backref='assignments')
    group = db.relationship('Group', lazy='joined', backref='assignments')
    user  = db.relationship('User',  lazy='joined', backref='direct_assignments')

# --- Tests/Q&A ---

class Test(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), unique=True, nullable=False)
    description = db.Column(db.Text, default='')
    time_limit_min = db.Column(db.Integer, default=15)
    pass_threshold = db.Column(db.Integer, default=60)
    owner_id = db.Column(db.Integer, db.ForeignKey('user.id'))  # teacher/admin
    variant_size = db.Column(db.Integer)  # ограничение числа вопросов в индивидуальном варианте (опц.)

    questions = db.relationship('Question', backref='test', lazy=True, cascade='all, delete-orphan')
    attempts = db.relationship('Attempt', backref='test', lazy=True, cascade='all, delete-orphan')

class Question(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    test_id = db.Column(db.Integer, db.ForeignKey('test.id'))
    text = db.Column(db.Text, nullable=False)
    options_json = db.Column(db.Text)   # JSON для qtype='single' (совместимость)
    correct_index = db.Column(db.Integer)  # 1-based для single (совместимость)
    qtype = db.Column(db.String(20), default='single')  # 'single' | 'open'
    max_score = db.Column(db.Integer, default=1)

# Нормализованные варианты/ответы/ревью (если таблицы есть, используем их):
class Choice(db.Model):
    __tablename__ = 'choice'
    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey('question.id'), nullable=False)
    text = db.Column(db.Text, nullable=False)
    is_correct = db.Column(db.Boolean, default=False, nullable=False)
    order_index = db.Column(db.Integer, default=1, nullable=False)

    question = db.relationship('Question', backref=db.backref('choices', lazy='dynamic'))

class Attempt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'))
    test_id = db.Column(db.Integer, db.ForeignKey('test.id'))
    started_at = db.Column(db.DateTime, default=dt.datetime.utcnow)
    finished_at = db.Column(db.DateTime)
    score = db.Column(db.Integer, default=0)
    total = db.Column(db.Integer, default=0)
    percentage = db.Column(db.Float, default=0.0)
    passed = db.Column(db.Boolean, default=False)
    # индивидуальный вариант
    variant_qids_json = db.Column(db.Text)  # [qid1, qid2, ...]
    option_map_json = db.Column(db.Text)    # {qid: [orig_index_by_display_pos]}

    answers = db.relationship('Answer', backref='attempt', lazy=True, cascade='all, delete-orphan')

class Answer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    attempt_id = db.Column(db.Integer, db.ForeignKey('attempt.id'))
    question_id = db.Column(db.Integer, db.ForeignKey('question.id'))
    chosen_index = db.Column(db.Integer, default=0)  # для single: оригинальный индекс (1-based)
    is_correct = db.Column(db.Boolean, nullable=True)  # None до ручной проверки open
    answered_at = db.Column(db.DateTime, default=dt.datetime.utcnow)
    # для open:
    text_answer = db.Column(db.Text)
    review_comment = db.Column(db.Text)

    question = db.relationship('Question')

class AnswerChoice(db.Model):
    __tablename__ = 'answer_choice'
    id = db.Column(db.Integer, primary_key=True)
    answer_id = db.Column(db.Integer, db.ForeignKey('answer.id'), nullable=False)
    choice_id = db.Column(db.Integer, db.ForeignKey('choice.id'), nullable=False)

    answer = db.relationship('Answer', backref=db.backref('answer_choices', lazy='dynamic'))
    choice = db.relationship('Choice')

class Review(db.Model):
    __tablename__ = 'review'
    id = db.Column(db.Integer, primary_key=True)
    answer_id = db.Column(db.Integer, db.ForeignKey('answer.id'), nullable=False)
    reviewer_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    decision = db.Column(db.String(16), nullable=False)  # 'correct' | 'wrong'
    comment = db.Column(db.Text)
    reviewed_at = db.Column(db.DateTime, default=dt.datetime.utcnow, nullable=False)

    answer = db.relationship('Answer', backref=db.backref('reviews', lazy='dynamic'))
    reviewer = db.relationship('User')

# ===================== UTILS =====================
TEACHER_CODE = os.getenv('TEACHER_CODE', 'teach123')
ADMIN_CODE = os.getenv('ADMIN_CODE', 'admin123')

ROLE_ICONS = {
    'student': '🎓',
    'teacher': '🧑‍🏫',
    'admin': '🛡️',
}

def current_user():
    uid = session.get('uid')
    return User.query.get(uid) if uid else None

def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if not current_user():
            flash('Требуется вход', 'warning')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return wrapper

def role_required(*roles):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            u = current_user()
            if not u or u.role not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapper
    return decorator

def percent(score, total):
    return round(100.0 * (score or 0) / max(total or 1, 1), 2)

def grade(pct):
    if pct >= 90: return 'A'
    if pct >= 75: return 'B'
    if pct >= 60: return 'C'
    if pct >= 45: return 'D'
    return 'F'

def get_choices_for_question(q):
    """Вернуть список Choice в исходном порядке (order_index). Если нет записей — пустой список."""
    try:
        return q.choices.order_by(Choice.order_index.asc()).all()
    except Exception:
        return []

def get_base_options(q):
    """Список текстов вариантов в исходном порядке: приоритет choice, иначе options_json."""
    ch = get_choices_for_question(q)
    if ch:
        return [c.text for c in ch]
    return json.loads(q.options_json or '[]')

# Глобальные переменные в шаблоны
@app.context_processor
def inject_globals():
    return dict(me=current_user(), ROLE_ICONS=ROLE_ICONS, dt=dt)

# ===================== ROUTES: AUTH & HOME =====================
@app.route('/')
def index():
    counts = {
        'users': db.session.query(func.count(User.id)).scalar() or 0,
        'tests': db.session.query(func.count(Test.id)).scalar() or 0,
        'attempts': db.session.query(func.count(Attempt.id)).scalar() or 0,
    }
    return render_template('index.html',
                           counts=counts,
                           teacher_code=TEACHER_CODE,
                           admin_code=ADMIN_CODE)

@app.route('/register', methods=['GET','POST'])
def register():
    if request.method == 'POST':
        name = request.form.get('name','').strip()
        email = request.form.get('email','').strip().lower()
        role = request.form.get('role','student')
        code = request.form.get('code','').strip()
        if not email:
            flash('Email обязателен', 'error')
            return redirect(url_for('register'))
        if role == 'teacher' and code != TEACHER_CODE:
            flash('Неверный код преподавателя', 'error')
            return redirect(url_for('register'))
        if role == 'admin' and code != ADMIN_CODE:
            flash('Неверный код администратора', 'error')
            return redirect(url_for('register'))
        if role not in ('student','teacher','admin'):
            role='student'
        u = User.query.filter_by(email=email).first()
        if u:
            flash('Такой email уже зарегистрирован, выполните вход.', 'warning')
            return redirect(url_for('login'))
        u = User(name=name or email.split('@')[0], email=email, role=role)
        db.session.add(u)
        db.session.commit()
        session['uid'] = u.id
        flash('Добро пожаловать!', 'success')
        return redirect(url_for('index'))
    return render_template('auth.html', title='Регистрация', btn='Зарегистрироваться', route='register')

@app.route('/login', methods=['GET','POST'])
def login():
    if request.method == 'POST':
        email = request.form.get('email','').strip().lower()
        u = User.query.filter_by(email=email).first()
        if not u:
            flash('Пользователь не найден. Зарегистрируйтесь.', 'warning')
            return redirect(url_for('register'))
        session['uid'] = u.id
        flash('Вы вошли.', 'success')
        return redirect(url_for('index'))
    return render_template('auth.html', title='Вход', btn='Войти', route='login')

@app.route('/logout')
def logout():
    session.pop('uid', None)
    flash('Вы вышли.', 'success')
    return redirect(url_for('index'))

# ===================== ROUTES: TESTS & TAKING =====================

def _build_variant_for_attempt(attempt: Attempt, test: Test):
    # Список вопросов
    qids = [q.id for q in test.questions]
    random.shuffle(qids)
    if test.variant_size and 1 <= test.variant_size <= len(qids):
        qids = qids[:test.variant_size]
    # Перемешивание вариантов для single-вопросов
    option_map = {}
    for qid in qids:
        q = Question.query.get(qid)
        if q.qtype == 'single':
            base_opts = get_base_options(q)
            idxs = list(range(1, len(base_opts)+1))
            random.shuffle(idxs)  # displayed position -> original index (1-based)
            option_map[str(qid)] = idxs
    attempt.variant_qids_json = json.dumps(qids, ensure_ascii=False)
    attempt.option_map_json = json.dumps(option_map, ensure_ascii=False)
    attempt.total = len(qids)

@app.route('/tests')
@login_required
def tests():
    ts = Test.query.order_by(Test.id.desc()).all()
    return render_template('tests.html', tests=ts)

@app.route('/tests/<int:test_id>')
@login_required
def test_overview(test_id):
    t = Test.query.get_or_404(test_id)
    return render_template('test_overview.html', test=t)

@app.route('/tests/<int:test_id>/start')
@login_required
def start_test(test_id):
    u = current_user()
    t = Test.query.get_or_404(test_id)
    if len(t.questions) == 0:
        flash('В тесте нет вопросов', 'warning')
        return redirect(url_for('test_overview', test_id=test_id))
    a = Attempt(user_id=u.id, test_id=test_id)
    db.session.add(a)
    db.session.flush()
    _build_variant_for_attempt(a, t)
    db.session.commit()
    return redirect(url_for('question', attempt_id=a.id))

@app.route('/attempts/<int:attempt_id>/question', methods=['GET','POST'])
@login_required
def question(attempt_id):
    a = Attempt.query.get_or_404(attempt_id)
    if a.user_id != current_user().id and current_user().role != 'admin':
        abort(403)

    variant_qids = json.loads(a.variant_qids_json or '[]')
    answered_qids = [ans.question_id for ans in a.answers]
    next_qid = None
    for qid in variant_qids:
        if qid not in answered_qids:
            next_qid = qid
            break
    if not next_qid:
        return redirect(url_for('finish_attempt', attempt_id=a.id))

    q = Question.query.get_or_404(next_qid)

    # POST: сохранить ответ
    if request.method == 'POST':
        if q.qtype == 'single':
            try:
                chosen_display = int(request.form.get('answer','0'))
            except Exception:
                chosen_display = 0
            option_map = json.loads(a.option_map_json or '{}').get(str(q.id))
            if option_map and 1 <= chosen_display <= len(option_map):
                chosen_original = option_map[chosen_display-1]  # 1-based
            else:
                chosen_original = chosen_display

            # Определяем корректность: сначала таблица Choice, затем fallback на correct_index
            ch_list = get_choices_for_question(q)
            if ch_list and 1 <= chosen_original <= len(ch_list):
                is_corr = bool(ch_list[chosen_original-1].is_correct)
            else:
                is_corr = (chosen_original == (q.correct_index or 0))

            ans = Answer(attempt_id=a.id, question_id=q.id, chosen_index=chosen_original, is_correct=is_corr)
            db.session.add(ans)
            db.session.flush()

            # Запишем AnswerChoice (если есть нормализованные варианты)
            if ch_list and 1 <= chosen_original <= len(ch_list):
                db.session.add(AnswerChoice(answer_id=ans.id, choice_id=ch_list[chosen_original-1].id))

        else:  # open
            text_answer = request.form.get('text_answer','').strip()
            ans = Answer(attempt_id=a.id, question_id=q.id, text_answer=text_answer, is_correct=None)
            db.session.add(ans)

        db.session.commit()
        return redirect(url_for('question', attempt_id=a.id))

    # GET: показать вопрос
    total = len(variant_qids)
    idx = len(answered_qids)

    if q.qtype == 'single':
        base_opts = get_base_options(q)
        option_map = json.loads(a.option_map_json or '{}').get(str(q.id))
        if option_map:
            display_options = [base_opts[i-1] for i in option_map]
        else:
            display_options = base_opts
    else:
        display_options = None

    return render_template('question.html', attempt=a, q=q, options=display_options, total=total, idx=idx, enumerate=enumerate)

@app.route('/attempts/<int:attempt_id>/skip/<int:qid>')
@login_required
def skip_question(attempt_id, qid):
    a = Attempt.query.get_or_404(attempt_id)
    if a.user_id != current_user().id and current_user().role != 'admin':
        abort(403)
    q = Question.query.get_or_404(qid)
    if q.qtype == 'single':
        ans = Answer(attempt_id=a.id, question_id=qid, chosen_index=0, is_correct=False)
    else:
        ans = Answer(attempt_id=a.id, question_id=qid, text_answer='', is_correct=None)
    db.session.add(ans)
    db.session.commit()
    return redirect(url_for('question', attempt_id=a.id))

@app.route('/attempts/<int:attempt_id>/finish')
@login_required
def finish_attempt(attempt_id):
    a = Attempt.query.get_or_404(attempt_id)
    if a.user_id != current_user().id and current_user().role != 'admin':
        abort(403)
    # compute: учитываем только автоматически проверяемые + уже проверенные open
    correct = Answer.query.filter_by(attempt_id=a.id, is_correct=True).count()
    total = len(json.loads(a.variant_qids_json or '[]'))
    a.score = correct
    a.total = total
    a.percentage = percent(a.score, a.total)
    t = Test.query.get(a.test_id)
    a.passed = a.percentage >= (t.pass_threshold or 60)
    a.finished_at = dt.datetime.utcnow()
    db.session.commit()
    return redirect(url_for('attempt_result', attempt_id=a.id))

@app.route('/attempts/<int:attempt_id>')
@login_required
def attempt_result(attempt_id):
    a = Attempt.query.get_or_404(attempt_id)
    if a.user_id != current_user().id and current_user().role != 'admin':
        abort(403)
    # Подсчёт незавершённых (ожидающих проверки) ответов
    pending = Answer.query.join(Question, Answer.question_id==Question.id).filter(
        Answer.attempt_id==a.id, Question.qtype=='open', Answer.is_correct.is_(None)
    ).count()
    return render_template('result.html', attempt=a, grade=grade, pending=pending)

@app.route('/results/my')
@login_required
def my_results():
    u = current_user()
    attempts = Attempt.query.filter_by(user_id=u.id).order_by(Attempt.id.desc()).limit(30).all()
    return render_template('my_results.html', attempts=attempts)

# ===================== ROUTES: ANALYTICS =====================
@app.route('/analytics/test/<int:test_id>')
@login_required
def test_report(test_id):
    t = Test.query.get_or_404(test_id)
    rows = Attempt.query.filter(Attempt.test_id==test_id, Attempt.finished_at.isnot(None)).all()
    total_attempts = len(rows)
    avg_pct = round(sum(a.percentage for a in rows)/total_attempts, 2) if total_attempts else 0
    pass_rate = round(100.0 * sum(1 for a in rows if a.passed)/total_attempts, 2) if total_attempts else 0
    # histogram buckets 0-100 step 10
    buckets = [f"{i}-{i+9}" for i in range(0,100,10)]
    counts = [0]*10
    for a in rows:
        idx = min(int(a.percentage//10), 9)
        counts[idx] += 1
    # hardest questions: most wrong answers (outer join)
    wrong_sum = func.sum(case((Answer.is_correct == False, 1), else_=0))
    total_ans = func.count(Answer.id)
    hardest = db.session.query(
        Question.id, Question.text,
        wrong_sum.label('wrongs'),
        total_ans.label('total_ans')
    ).outerjoin(Answer, Answer.question_id==Question.id
    ).filter(Question.test_id==test_id
    ).group_by(Question.id
    ).order_by(wrong_sum.desc().nullslast()
    ).limit(5).all()

    hard_list = [
        {'id': qid, 'text': text, 'wrongs': int(wrongs or 0), 'total_ans': int(tot or 0)}
        for (qid, text, wrongs, tot) in hardest
    ]
    return render_template('test_report.html',
                           test=t,
                           total_attempts=total_attempts,
                           avg_pct=avg_pct,
                           pass_rate=pass_rate,
                           hardest=hard_list,
                           hist={'labels': buckets, 'counts': counts})

# ===================== ROUTES: TEACHER =====================
@app.route('/teacher/tests')
@login_required
@role_required('teacher','admin')
def teacher_tests():
    u = current_user()
    tests = Test.query.filter(
        (Test.owner_id==u.id) | (u.role=='admin')
    ).order_by(Test.id.desc()).all()
    # Кол-во попыток, ожидающих проверки по каждому тесту
    pending_map = {}
    for t in tests:
        pending = db.session.query(Attempt.id).join(Answer, Answer.attempt_id==Attempt.id
            ).join(Question, Answer.question_id==Question.id
            ).filter(
                Attempt.test_id==t.id,
                Question.qtype=='open',
                Answer.is_correct.is_(None)
            ).distinct().count()
        pending_map[t.id] = pending
    return render_template('teacher_tests.html', tests=tests, pending_map=pending_map)

@app.route('/teacher/tests/create', methods=['POST'])
@login_required
@role_required('teacher','admin')
def create_test():
    u = current_user()
    title = request.form.get('title','').strip()
    desc = request.form.get('description','').strip()
    try:
        tlim = int(request.form.get('time_limit_min','15'))
        thr = int(request.form.get('pass_threshold','60'))
        vsize = request.form.get('variant_size')
        vsize = int(vsize) if vsize else None
    except Exception:
        tlim, thr, vsize = 15, 60, None
    if not title:
        flash('Заголовок обязателен', 'error')
        return redirect(url_for('teacher_tests'))
    if Test.query.filter_by(title=title).first():
        flash('Тест с таким названием уже существует', 'error')
        return redirect(url_for('teacher_tests'))
    t = Test(title=title, description=desc, time_limit_min=tlim, pass_threshold=thr, owner_id=u.id, variant_size=vsize)
    db.session.add(t)
    db.session.commit()
    flash('Тест создан', 'success')
    return redirect(url_for('add_question', test_id=t.id))

@app.route('/teacher/tests/<int:test_id>/add', methods=['GET','POST'])
@login_required
@role_required('teacher','admin')
def add_question(test_id):
    u = current_user()
    t = Test.query.get_or_404(test_id)
    if u.role != 'admin' and t.owner_id != u.id:
        abort(403)
    if request.method == 'POST':
        text = request.form.get('text','').strip()
        qtype = request.form.get('qtype','single')
        if qtype == 'single':
            opts = [request.form.get(f'opt{i}','').strip() for i in range(1,5)]
            try:
                corr = int(request.form.get('correct','1'))
            except Exception:
                corr = 1
            if not text or any(not o for o in opts) or corr not in (1,2,3,4):
                flash('Заполните все поля корректно', 'error')
                return redirect(url_for('add_question', test_id=test_id))
            q = Question(test_id=test_id, text=text,
                         options_json=json.dumps(opts, ensure_ascii=False),
                         correct_index=corr, qtype='single')
            db.session.add(q)
            db.session.flush()
            # Создаём нормализованные Choice (для аналитики и answer_choice)
            for i, opt_text in enumerate(opts, start=1):
                db.session.add(Choice(
                    question_id=q.id,
                    text=opt_text,
                    is_correct=(i == corr),
                    order_index=i
                ))
            db.session.commit()
            flash('Вопрос добавлен', 'success')
            return redirect(url_for('add_question', test_id=test_id))
        else:
            if not text:
                flash('Текст вопроса обязателен', 'error')
                return redirect(url_for('add_question', test_id=test_id))
            q = Question(test_id=test_id, text=text, qtype='open', correct_index=None, options_json=None)
            db.session.add(q)
            db.session.commit()
            flash('Вопрос добавлен', 'success')
            return redirect(url_for('add_question', test_id=test_id))
    return render_template('add_q.html', test=t, range=range)

# -------- Manual Review (open questions) --------
@app.route('/teacher/review')
@login_required
@role_required('teacher','admin')
def review_queue():
    u = current_user()
    # список попыток, где есть непросмотренные open
    query = db.session.query(Attempt).join(Test, Attempt.test_id==Test.id
            ).join(Answer, Answer.attempt_id==Attempt.id
            ).join(Question, Answer.question_id==Question.id)
    if u.role != 'admin':
        query = query.filter(Test.owner_id==u.id)
    attempts = query.filter(Question.qtype=='open', Answer.is_correct.is_(None)
                ).distinct().order_by(Attempt.id.desc()).all()
    return render_template('review_queue.html', attempts=attempts)

@app.route('/teacher/review/<int:attempt_id>', methods=['GET','POST'])
@login_required
@role_required('teacher','admin')
def review_attempt(attempt_id):
    a = Attempt.query.get_or_404(attempt_id)
    u = current_user()
    if u.role != 'admin' and a.test.owner_id != u.id:
        abort(403)
    # получить все open-ответы этой попытки
    open_answers = Answer.query.join(Question, Answer.question_id==Question.id
                    ).filter(Answer.attempt_id==a.id, Question.qtype=='open').all()
    if request.method == 'POST':
        for ans in open_answers:
            decision = request.form.get(f'ans_{ans.id}')  # 'correct' | 'wrong' | None
            comment = request.form.get(f'comment_{ans.id}','').strip()
            if decision == 'correct':
                ans.is_correct = True
            elif decision == 'wrong':
                ans.is_correct = False
            if comment:
                ans.review_comment = comment
            # лог ревью
            if decision in ('correct','wrong'):
                db.session.add(Review(
                    answer_id=ans.id,
                    reviewer_id=u.id,
                    decision=decision,
                    comment=comment or None
                ))
        # пересчёт попытки
        correct = Answer.query.filter_by(attempt_id=a.id, is_correct=True).count()
        total = len(json.loads(a.variant_qids_json or '[]'))
        a.score = correct
        a.total = total
        a.percentage = percent(a.score, a.total)
        t = a.test
        a.passed = a.percentage >= (t.pass_threshold or 60)
        db.session.commit()
        flash('Оценивание сохранено', 'success')
        return redirect(url_for('attempt_result', attempt_id=a.id))
    return render_template('review_attempt.html', attempt=a, open_answers=open_answers)

# ===================== ROUTES: ADMIN =====================
@app.route('/admin/users')
@login_required
@role_required('admin')
def admin_users():
    users = db.session.query(User, func.count(Attempt.id)
            ).outerjoin(Attempt, Attempt.user_id==User.id
            ).group_by(User.id
            ).order_by(User.id.desc()).all()
    return render_template('admin_users.html', users=users)

@app.route('/admin/users/<int:user_id>')
@login_required
@role_required('admin')
def admin_user_attempts(user_id):
    u = User.query.get_or_404(user_id)
    attempts = Attempt.query.filter_by(user_id=u.id).order_by(Attempt.id.desc()).all()
    return render_template('admin_user_attempts.html', user=u, attempts=attempts)

# ===================== ROUTES: GROUPS & ASSIGNMENTS =====================
@app.route('/groups', methods=['GET','POST'])
@login_required
@role_required('teacher','admin')
def groups():
    if request.method == 'POST':
        name = request.form.get('name','').strip()
        if not name:
            flash('Название обязательно', 'error')
            return redirect(url_for('groups'))
        if Group.query.filter_by(name=name).first():
            flash('Группа с таким названием уже существует', 'error')
            return redirect(url_for('groups'))
        g = Group(name=name)
        db.session.add(g)
        db.session.commit()
        flash('Группа создана', 'success')
        return redirect(url_for('group_detail', gid=g.id))
    groups = Group.query.order_by(Group.name.asc()).all()
    return render_template('groups.html', groups=groups)

@app.route('/groups/<int:gid>', methods=['GET','POST'])
@login_required
@role_required('teacher','admin')
def group_detail(gid):
    g = Group.query.get_or_404(gid)
    # участники
    members = [ug.user for ug in g.user_groups]
    # назначения
    assignments = Assignment.query.filter_by(group_id=g.id).order_by(Assignment.id.desc()).all()
    # возможные тесты — свои (учитель) или все (админ)
    u = current_user()
    tests = Test.query.order_by(Test.title.asc()).all() if u.role=='admin' else Test.query.filter_by(owner_id=u.id).order_by(Test.title.asc()).all()

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add_member':
            email = request.form.get('email','').strip().lower()
            usr = User.query.filter_by(email=email).first()
            if not usr:
                flash('Пользователь не найден', 'error')
                return redirect(url_for('group_detail', gid=g.id))
            if UserGroup.query.filter_by(user_id=usr.id, group_id=g.id).first():
                flash('Пользователь уже в группе', 'warning')
                return redirect(url_for('group_detail', gid=g.id))
            db.session.add(UserGroup(user_id=usr.id, group_id=g.id))
            db.session.commit()
            flash('Пользователь добавлен', 'success')
            return redirect(url_for('group_detail', gid=g.id))

        if action == 'assign_test':
            try:
                test_id = int(request.form.get('test_id'))
            except Exception:
                flash('Некорректный тест', 'error')
                return redirect(url_for('group_detail', gid=g.id))
            start_at = request.form.get('start_at') or None
            end_at   = request.form.get('end_at') or None
            max_attempts = request.form.get('max_attempts') or None
            start_dt = dt.datetime.fromisoformat(start_at) if start_at else None
            end_dt   = dt.datetime.fromisoformat(end_at) if end_at else None
            max_at   = int(max_attempts) if max_attempts else None
            a = Assignment(test_id=test_id, group_id=g.id, start_at=start_dt, end_at=end_dt, max_attempts=max_at)
            db.session.add(a)
            db.session.commit()
            flash('Тест назначен группе', 'success')
            return redirect(url_for('group_detail', gid=g.id))

    return render_template('group_detail.html', group=g, members=members, assignments=assignments, tests=tests)

@app.route('/groups/<int:gid>/remove/<int:uid>')
@login_required
@role_required('teacher','admin')
def group_remove_member(gid, uid):
    ug = UserGroup.query.filter_by(group_id=gid, user_id=uid).first_or_404()
    db.session.delete(ug)
    db.session.commit()
    flash('Пользователь удалён из группы', 'success')
    return redirect(url_for('group_detail', gid=gid))

@app.route('/assigned')
@login_required
@role_required('student')
def assigned_tests():
    u = current_user()
    now = dt.datetime.utcnow()

    # группы пользователя
    group_ids = [ug.group_id for ug in u.user_groups]

    q = Assignment.query.filter(
            or_(
                Assignment.user_id==u.id,
                Assignment.group_id.in_(group_ids) if group_ids else False
            )
        ).order_by(Assignment.id.desc()).all()

    items = []
    for a in q:
        # окно времени
        within_start = (a.start_at is None) or (a.start_at <= now)
        within_end   = (a.end_at is None) or (now <= a.end_at)
        can_time = within_start and within_end

        # лимит попыток (считаем все попытки этого теста у пользователя)
        attempts_done = Attempt.query.filter_by(user_id=u.id, test_id=a.test_id).count()
        left = None if not a.max_attempts else max(a.max_attempts - attempts_done, 0)
        can_attempt = (a.max_attempts is None) or (left > 0)

        can_start = can_time and can_attempt
        window_text = f"Доступ: {a.start_at or '—'} — {a.end_at or '—'}"
        left_str = "∞" if a.max_attempts is None else str(left)

        items.append(dict(
            test=a.test,
            can_start=can_start,
            window_text=window_text,
            left_str=left_str
        ))
    return render_template('assigned.html', items=items)

# ===================== EXPORTS =====================
@app.route('/export/attempt/<int:attempt_id>.csv')
@login_required
def export_attempt_csv(attempt_id):
    a = Attempt.query.get_or_404(attempt_id)
    if a.user_id != current_user().id and current_user().role != 'admin':
        abort(403)
    output = io.StringIO()
    w = csv.writer(output)
    w.writerow(['attempt_id','user','test','started_at','finished_at','score','total','percentage','passed'])
    w.writerow([a.id, a.user.email, a.test.title, a.started_at, a.finished_at, a.score, a.total, a.percentage, int(a.passed)])
    w.writerow([])
    w.writerow(['question','type','options_displayed','correct_index_original','chosen_index_original','chosen_choice_text','is_correct','text_answer','review_comment'])
    option_map_all = json.loads(a.option_map_json or '{}')
    for ans in a.answers:
        q = ans.question
        ch_list = get_choices_for_question(q)
        if ch_list:
            base_opts = [c.text for c in ch_list]
        else:
            base_opts = json.loads(q.options_json or '[]') if q.qtype=='single' else None

        disp = None
        if q.qtype=='single' and base_opts:
            om = option_map_all.get(str(q.id))
            disp = [base_opts[i-1] for i in om] if om else base_opts

        chosen_choice_text = ''
        if q.qtype=='single' and base_opts and ans.chosen_index and 1 <= ans.chosen_index <= len(base_opts):
            chosen_choice_text = base_opts[ans.chosen_index-1]

        w.writerow([q.text, q.qtype, disp, q.correct_index, ans.chosen_index,
                    chosen_choice_text, ans.is_correct, ans.text_answer or '', ans.review_comment or ''])
    mem = io.BytesIO(output.getvalue().encode('utf-8'))
    mem.seek(0)
    return send_file(mem, mimetype='text/csv', as_attachment=True, download_name=f'attempt_{a.id}.csv')

@app.route('/export/test/<int:test_id>.csv')
@login_required
def export_test_csv(test_id):
    t = Test.query.get_or_404(test_id)
    u = current_user()
    if u.role != 'admin' and t.owner_id != u.id:
        abort(403)
    output = io.StringIO()
    w = csv.writer(output)
    w.writerow(['attempt_id','user','started_at','finished_at','score','total','percentage','passed'])
    for a in Attempt.query.filter_by(test_id=test_id).order_by(Attempt.id.asc()).all():
        w.writerow([a.id, a.user.email, a.started_at, a.finished_at, a.score, a.total, a.percentage, int(a.passed)])
    mem = io.BytesIO(output.getvalue().encode('utf-8'))
    mem.seek(0)
    return send_file(mem, mimetype='text/csv', as_attachment=True, download_name=f'test_{test_id}_attempts.csv')

@app.route('/export/all.csv')
@login_required
@role_required('admin')
def export_all_csv():
    output = io.StringIO()
    w = csv.writer(output)
    w.writerow(['attempt_id','user_email','user_role','test_title','started_at','finished_at','score','total','percentage','passed'])
    q = db.session.query(Attempt, User, Test
        ).join(User, Attempt.user_id==User.id
        ).join(Test, Attempt.test_id==Test.id
        ).order_by(Attempt.id.asc()).all()
    for a, u, t in q:
        w.writerow([a.id, u.email, u.role, t.title, a.started_at, a.finished_at, a.score, a.total, a.percentage, int(a.passed)])
    mem = io.BytesIO(output.getvalue().encode('utf-8'))
    mem.seek(0)
    return send_file(mem, mimetype='text/csv', as_attachment=True, download_name='all_attempts.csv')

# ===================== SEED DATA =====================
def init_and_seed():
    db.create_all()
    # пользователи
    if User.query.count() == 0:
        admin = User(name='Admin', email='admin@example.com', role='admin')
        teacher = User(name='Teacher', email='teacher@example.com', role='teacher')
        student = User(name='Student', email='student@example.com', role='student')
        db.session.add_all([admin, teacher, student])
        db.session.commit()
    # тесты и вопросы
    if Test.query.count() == 0:
        teacher = User.query.filter_by(role='teacher').first()
        t1 = Test(title='Основы Python', description='Проверьте базовые знания Python.', time_limit_min=10, pass_threshold=60, owner_id=teacher.id)
        t2 = Test(title='Базы данных', description='SQL основы и термины реляционных БД.', time_limit_min=12, pass_threshold=70, owner_id=teacher.id)
        t3 = Test(title='Микс: Алгоритмы + Открытые', description='Комбинация множественного выбора и открытых вопросов.', time_limit_min=15, pass_threshold=65, owner_id=teacher.id)
        db.session.add_all([t1, t2, t3]); db.session.commit()
        # t1
        q1 = [
            ('Какой тип у литерала 3?', ['int','float','str','bool'], 1),
            ('Как получить длину списка lst?', ['len(lst)','lst.len()','size(lst)','count(lst)'], 1),
            ('Что делает оператор // ?', ['Деление с остатком','Целочисленное деление','Степень','Побитовое И'], 2),
            ('Как создать словарь?', ['{}','[]','()','set()'], 1),
        ]
        for text, opts, corr in q1:
            q = Question(test_id=t1.id, text=text, options_json=json.dumps(opts, ensure_ascii=False), correct_index=corr, qtype='single')
            db.session.add(q); db.session.flush()
            for i, opt in enumerate(opts, start=1):
                db.session.add(Choice(question_id=q.id, text=opt, is_correct=(i==corr), order_index=i))
        # t2
        q2 = [
            ('Какой язык используется для работы с реляционными БД?', ['HTML','CSS','SQL','NoSQL'], 3),
            ('Какой ключевой оператор выбирает данные?', ['SELECT','INSERT','UPDATE','DELETE'], 1),
            ('Как называется уникальный идентификатор строки?', ['Foreign Key','Unique Key','Primary Key','Index'], 3),
            ('Как объединить таблицы по ключу?', ['GROUP BY','JOIN','ORDER BY','ROLLUP'], 2),
        ]
        for text, opts, corr in q2:
            q = Question(test_id=t2.id, text=text, options_json=json.dumps(opts, ensure_ascii=False), correct_index=corr, qtype='single')
            db.session.add(q); db.session.flush()
            for i, opt in enumerate(opts, start=1):
                db.session.add(Choice(question_id=q.id, text=opt, is_correct=(i==corr), order_index=i))
        # t3
        q = Question(test_id=t3.id, text='Какова сложность бинарного поиска?', options_json=json.dumps(['O(n)','O(log n)','O(n log n)','O(1)'], ensure_ascii=False), correct_index=2, qtype='single')
        db.session.add(q); db.session.flush()
        for i, opt in enumerate(['O(n)','O(log n)','O(n log n)','O(1)'], start=1):
            db.session.add(Choice(question_id=q.id, text=opt, is_correct=(i==2), order_index=i))
        db.session.add(Question(test_id=t3.id, text='Кратко опишите, что такое хеш-таблица и где она применяется', qtype='open'))
        db.session.commit()
    # группы пример
    if Group.query.count() == 0:
        g = Group(name='Группа A')
        db.session.add(g); db.session.commit()
        student = User.query.filter_by(role='student').first()
        if student:
            db.session.add(UserGroup(user_id=student.id, group_id=g.id)); db.session.commit()
        # назначим тест группе
        t1 = Test.query.filter_by(title='Основы Python').first()
        if t1:
            db.session.add(Assignment(test_id=t1.id, group_id=g.id, start_at=dt.datetime.utcnow() - dt.timedelta(days=1),
                                      end_at=dt.datetime.utcnow() + dt.timedelta(days=30), max_attempts=3))
            db.session.commit()

# Eager init for Flask 3.x
with app.app_context():
    init_and_seed()

# ===================== MISC =====================
@app.errorhandler(403)
def forbidden(_):
    return render_template_string('<div class="container py-5"><div class="alert alert-danger">Доступ запрещен</div></div>'), 403

# For local run
if __name__ == '__main__':
    with app.app_context():
        init_and_seed()
    app.run(debug=True, host='0.0.0.0', port=5000)
