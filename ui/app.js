/* ═══════════════════════════════════════════════════════════════
   ФА Студент — клиентская часть
   ═══════════════════════════════════════════════════════════════ */
"use strict";

const API = location.origin;

/* ── Хранилище ─────────────────────────────────────────────── */

const Store = {
  get(key, fallback = null) {
    try {
      const raw = localStorage.getItem("fa:" + key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem("fa:" + key, JSON.stringify(value)); }
    catch { /* приватный режим браузера */ }
  },
  remove(key) { try { localStorage.removeItem("fa:" + key); } catch {} },
};

/* ── Авторизация ───────────────────────────────────────────── */

const Auth = {
  get access()  { return Store.get("access", ""); },
  get refresh() { return Store.get("refresh", ""); },
  get user()    { return Store.get("user", null); },
  get isIn()    { return Boolean(this.access && this.user); },

  get level() {
    const map = { guest:5, student:10, editor:20, teacher:30,
                  dept_admin:40, faculty_admin:50, superadmin:100 };
    return map[(this.user || {}).role] || 0;
  },

  save(data) {
    Store.set("access", data.access_token || "");
    Store.set("refresh", data.refresh_token || "");
    if (data.user) Store.set("user", data.user);
  },

  /*
    "target" — не мелочь: это выбранное расписание, и на общем
    устройстве (или после входа другим человеком в том же браузере)
    прежнее значение могло случайно совпасть с одной из целей нового
    аккаунта и подставиться вместо его собственного основного
    расписания. "theme" — настройка устройства, а не аккаунта,
    её не трогаем.
  */
  clear() {
    ["access", "refresh", "user", "target", "pendingInvite", "demo"]
      .forEach(Store.remove);
  },

  headers(extra) {
    const h = Object.assign({}, extra || {});
    if (this.access) h["Authorization"] = "Bearer " + this.access;
    return h;
  },

  _renewing: null,

  /** Обновляет токены. Параллельные вызовы разделяют один запрос. */
  renew() {
    if (this._renewing) return this._renewing;
    if (!this.refresh) return Promise.resolve(false);

    this._renewing = fetch(API + "/api/v2/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: this.refresh }),
    })
      .then(r => r.ok ? r.json() : null)
      .then(data => { if (!data) { this.clear(); return false; }
                      this.save(data); return true; })
      .catch(() => false)
      .finally(() => { this._renewing = null; });

    return this._renewing;
  },
};


/* ═══════════════════════════════════════════════════════════════
   ДЕМОНСТРАЦИОННЫЙ РЕЖИМ

   Позволяет открыть интерфейс без сервера: файл index.html
   достаточно открыть двойным щелчком. Данные вымышленные,
   изменения хранятся только в памяти вкладки.

   Вход: demo / demo
   ═══════════════════════════════════════════════════════════════ */

const DEMO_LOGIN = "demo";
const DEMO_PASSWORD = "demo";

const Demo = {
  active: false,

  /** Открыт ли файл напрямую, без веб-сервера. */
  get isOffline() {
    return location.protocol === "file:";
  },

  matches(login, password) {
    return login.trim().toLowerCase() === DEMO_LOGIN && password === DEMO_PASSWORD;
  },

  _shift(days) {
    const d = new Date();
    d.setDate(d.getDate() + days);
    return d.toISOString().slice(0, 10);
  },

  user() {
    return {
      id: 1,
      display_name: "Смирнова Анна",
      role: "editor",
      role_title: "Староста",
      group_id: 1,
      group_name: "БАиА25-1",
      faculty_name: "Факультет налогов, аудита и бизнес-анализа",
      course: 1,
    };
  },

  tasks() {
    return [
      { id: 1, title: "Задачи 3.4–3.12", subject_name: "Математический анализ",
        due_date: this._shift(5), group_name: "БАиА25-1",
        description: "Решить письменно, страницы 40–52 методички.\nОформить в тетради.",
        author_name: "Смирнова Анна", comments_count: 2, completions_count: 7,
        is_completed_by_me: false,
        attachments: [{ id: 1, original_name: "Методичка.pdf", size_bytes: 248000 }] },
      { id: 2, title: "Кейс по финансовой отчётности", subject_name: "Бизнес-анализ",
        due_date: this._shift(1), group_name: "БАиА25-1",
        description: "Разобрать пример из раздела 4, оформить таблицей.",
        author_name: "Смирнова Анна", comments_count: 0, completions_count: 3,
        is_completed_by_me: false, attachments: [] },
      { id: 3, title: "Эссе по теме 4", subject_name: "Экономическая теория",
        due_date: this._shift(0), group_name: "БАиА25-1",
        description: "Объём не менее трёх страниц.",
        author_name: "Петров И.", comments_count: 1, completions_count: 12,
        is_completed_by_me: false, attachments: [] },
      { id: 4, title: "Реферат по истории экономических учений",
        subject_name: "Экономическая теория", due_date: this._shift(-2),
        group_name: "БАиА25-1", description: "Тема на выбор из списка.",
        author_name: "Петров И.", comments_count: 0, completions_count: 18,
        is_completed_by_me: true, attachments: [] },
      { id: 5, title: "Практикум 7", subject_name: "Математический анализ",
        due_date: this._shift(12), group_name: "БАиА25-1", description: "",
        author_name: "Смирнова Анна", comments_count: 0, completions_count: 0,
        is_completed_by_me: false, attachments: [] },
      { id: 6, title: "Подготовка к контрольной", subject_name: "Бизнес-анализ",
        due_date: this._shift(3), group_name: "БАиА25-1",
        description: "Повторить темы 1–5.",
        author_name: "Смирнова Анна", comments_count: 0, completions_count: 4,
        is_completed_by_me: true, attachments: [] },
    ];
  },

  materials() {
    return [
      { id: 1, title: "Конспект к зачёту", material_type: "Зачёт",
        subject_name: "Экономическая теория",
        description: "Полный конспект лекций за семестр.",
        attachments: [{ id: 10, original_name: "Конспект.pdf", size_bytes: 1450000 }] },
      { id: 2, title: "Разбор типовых задач", material_type: "Практика",
        subject_name: "Математический анализ",
        description: "Решения задач с прошлогодней контрольной.",
        attachments: [{ id: 11, original_name: "Задачи.docx", size_bytes: 320000 }] },
      { id: 3, title: "Вопросы к экзамену", material_type: "Экзамен",
        subject_name: "Бизнес-анализ", description: "Список из 40 вопросов.",
        attachments: [] },
    ];
  },

  comments() {
    return [
      { id: 1, author_name: "Козлов Дмитрий", text: "Какие именно страницы методички?",
        created_at: new Date(Date.now() - 7200000).toISOString(), is_mine: false },
      { id: 2, author_name: "Смирнова Анна", text: "40–52, раздел про производные.",
        created_at: new Date(Date.now() - 3600000).toISOString(), is_mine: true },
    ];
  },

  watches() {
    return [
      { id: 1, kind: "group", ruz_id: "111", title: "БАиА25-1",
        subtitle: "Факультет налогов, аудита и бизнес-анализа",
        position: 0, is_primary: true, notify: true },
      { id: 2, kind: "group", ruz_id: "222", title: "БАиА26-3",
        subtitle: "Факультет налогов, аудита и бизнес-анализа",
        position: 1, is_primary: false, notify: false },
    ];
  },

  /**
   * Неделя в том же виде, в каком её собирает сервер.
   *
   * Даты собираются в местном времени. toISOString() здесь не годится:
   * он переводит в UTC, и в Москве понедельник 00:00 превращается
   * в воскресенье 21:00 — вся неделя съезжает на день назад.
   */
  week(startIso) {
    const local = date => {
      const copy = new Date(date);
      copy.setMinutes(copy.getMinutes() - copy.getTimezoneOffset());
      return copy.toISOString().slice(0, 10);
    };
    const monday = startIso ? new Date(startIso + "T00:00:00") : new Date();
    monday.setDate(monday.getDate() - ((monday.getDay() + 6) % 7));

    const shape = [
      [], // понедельник заполняется ниже
      [], [], [], [], [], [],
    ];
    const make = (start, end, subject, kind, icon, places, number) =>
      ({ start, end, subject, kind, number, icon, is_exam: false, note: "",
         places: places.map(p => ({ auditorium: p[0], building: "ВМ",
                                    teacher: p[1], group: "БАиА25-1",
                                    stream: "", room: "ВМ · " + p[0] })) });

    shape[0] = [
      make("10:10", "11:40", "Иностранный язык", "Практика", "language",
           [["345", "Емельянова Э.Л."], ["333", "Логина М.В."], ["448", "Фролова Ю.И."]], 2),
      // Между второй и четвёртой парой окно — в демонстрации оно
      // нужно, чтобы было видно, как оно показывается
      make("14:00", "15:30", "Финансы", "Практика", "money",
           [["553", "Сангинова Л.Д."]], 4),
      make("15:40", "17:10", "Теория организации и управление изменениями",
           "Лекция", "chart", [["431", "Сапожникова Е.С."]], 5),
    ];
    shape[1] = [
      make("08:30", "10:00", "Цифровая математика на языке R и Excel", "Практика", "math",
           [["205-1(кк)", "Пачковская С.В."]], 1),
      make("10:10", "11:40", "Физическая культура и спорт", "Практика", "sport",
           [["Спортивный зал", "Именхоев А.В."]], 2),
    ];
    shape[3] = [
      make("14:00", "15:30", "Математика", "Практика", "math",
           [["157", "Пачковская С.В."]], 4),
      make("15:40", "17:10", "Алгоритмы и структуры данных в языке Python", "Практика", "code",
           [["206-1(кк)", "Слободенюк Н.В."]], 5),
    ];

    const names = ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"];
    const full = ["Понедельник","Вторник","Среда","Четверг","Пятница","Суббота","Воскресенье"];
    const days = shape.map((lessons, index) => {
      const d = new Date(monday); d.setDate(d.getDate() + index);
      const gaps = [];
      for (let i = 0; i + 1 < lessons.length; i++) {
        const [h1, m1] = lessons[i].end.split(":").map(Number);
        const [h2, m2] = lessons[i + 1].start.split(":").map(Number);
        const minutes = (h2 * 60 + m2) - (h1 * 60 + m1);
        if (minutes >= 60) gaps.push({ after_number: lessons[i].number,
          after_end: lessons[i].end, next_start: lessons[i + 1].start,
          minutes, title: Math.floor(minutes / 60) + " ч "
            + (minutes % 60 ? (minutes % 60) + " мин" : "") });
      }
      return { date: local(d), weekday: full[index],
               weekday_short: names[index], day: d.getDate(),
               lessons: lessons.map(l => Object.assign({ date: local(d) }, l)),
               gaps };
    });

    // Чётность считается по номеру недели ISO — тем же правилом,
    // что и на сервере, иначе демонстрация расходилась бы с боевым
    const probe = new Date(monday);
    probe.setDate(probe.getDate() + 3);          // четверг этой недели
    const yearStart = new Date(probe.getFullYear(), 0, 4);
    yearStart.setDate(yearStart.getDate() - ((yearStart.getDay() + 6) % 7));
    const week = Math.round((probe - yearStart) / (7 * 86400000)) + 1;
    return {
      target: {}, start: days[0].date, end: days[6].date,
      month: ["Январь","Февраль","Март","Апрель","Май","Июнь","Июль","Август",
              "Сентябрь","Октябрь","Ноябрь","Декабрь"][monday.getMonth()],
      parity: week % 2 ? "odd" : "even",
      parity_title: week % 2 ? "Нечётная" : "Чётная",
      range_title: `${days[0].day} – ${days[6].day} ${
        ["января","февраля","марта","апреля","мая","июня","июля","августа",
         "сентября","октября","ноября","декабря"][days[6].date.slice(5,7) - 1]}`,
      days, total: days.reduce((sum, d) => sum + d.lessons.length, 0),
    };
  },

  /** Подменяет ответы сервера. Изменения живут до перезагрузки страницы. */
  handle(path, options = {}) {
    const method = (options.method || "GET").toUpperCase();

    if (path.startsWith("/api/v2/homeworks")) {
      const complete = path.match(/\/homeworks\/(\d+)\/complete/);
      if (complete && method === "POST") {
        const task = State.tasks.find(t => t.id === Number(complete[1]));
        if (task) task.is_completed_by_me = !task.is_completed_by_me;
        return { ok: true, completed: Boolean(task && task.is_completed_by_me),
                 detail: task && task.is_completed_by_me
                   ? "Отмечено как выполненное" : "Отметка снята" };
      }
      if (path.includes("/comments")) {
        if (method === "POST") {
          const body = JSON.parse(options.body || "{}");
          return { id: Date.now(), author_name: "Смирнова Анна", text: body.text,
                   created_at: new Date().toISOString(), is_mine: true };
        }
        return this.comments();
      }
      if (method === "POST") {
        return { id: Date.now(), title: "Новое задание", attachments: [] };
      }
      if (method === "DELETE") return { ok: true };
      return this.tasks();
    }

    if (path.startsWith("/api/v2/materials")) return this.materials();

    if (path.startsWith("/api/v2/schedule/watches")) {
      if (method === "DELETE") return null;
      if (method === "POST") {
        const body = JSON.parse(options.body || "{}");
        return { id: Date.now(), position: 2, is_primary: false,
                 notify: true, subtitle: "", ...body };
      }
      return { items: this.watches(), limit: 8 };
    }
    if (path.startsWith("/api/v2/schedule/week")) {
      const start = (path.match(/start=([\d-]+)/) || [])[1];
      return this.week(start);
    }
    if (path.startsWith("/api/v2/schedule/exams")) {
      return { items: [], horizon_days: 75 };
    }
    if (path.startsWith("/api/v2/schedule/search")) {
      const term = decodeURIComponent((path.split("q=")[1] || "").split("&")[0]);
      return { query: term, items: [
        { kind: "group", ruz_id: "333", title: "БАиА25-2",
          subtitle: "Факультет налогов, аудита и бизнес-анализа",
          target: "group:333" },
        { kind: "teacher", ruz_id: "444", title: "Иванова Ю.В.",
          subtitle: "Департамент математики", target: "teacher:444" },
      ] };
    }
    if (path.startsWith("/api/v2/schedule")) {
      return { start: "", end: "", lessons: [] };
    }
    if (path === "/api/v2/auth/me") return this.user();
    if (path.startsWith("/api/v2/auth/logout")) return { ok: true };

    return {};
  },
};

/* ── Запросы к серверу ─────────────────────────────────────── */

async function api(path, options = {}, retried = false) {
  // В демонстрационном режиме ответы формируются на месте
  if (Demo.active) {
    await new Promise(r => setTimeout(r, 120));   // имитация задержки сети
    return Demo.handle(path, options);
  }

  const config = Object.assign({}, options);
  config.headers = Auth.headers(config.headers);
  if (!config.signal) config.signal = AbortSignal.timeout(25000);

  let response;
  try {
    response = await fetch(API + path, config);
  } catch (e) {
    throw new Error(e.name === "TimeoutError"
      ? "Сервер не отвечает. Проверьте подключение к сети."
      : "Не удалось связаться с сервером");
  }

  // Срок действия токена истёк — обновляем и повторяем один раз
  if (response.status === 401 && !retried && Auth.refresh) {
    if (await Auth.renew()) return api(path, options, true);
    Auth.clear();
    showAuth();
    throw new Error("Сессия завершена. Войдите заново.");
  }
  if (response.status === 429) throw new Error("Слишком много запросов. Подождите минуту.");

  if (!response.ok) {
    // Сначала спрашиваем сам ответ: сервер объясняет, что случилось,
    // куда точнее, чем догадка по коду. Прежде код 503 всегда
    // подписывался как сбой расписания — даже при входе в систему,
    // где расписание вообще ни при чём
    let message = "";
    try {
      const body = await response.json();
      const detail = body.detail;
      message = typeof detail === "string" ? detail
              : detail?.detail || detail?.errors?.[0]?.message || "";
    } catch { /* сервер мог ответить не json — например, страницей туннеля */ }

    if (!message) {
      message = {
        404: "Такого раздела нет. Похоже, приложение новее сервера — "
           + "перезапустите программу.",
        500: "Сервер не смог обработать запрос.",
        502: "Сервер не отвечает. Программа запущена?",
        503: "Сервер сейчас недоступен. Проверьте, что программа "
           + "запущена, и повторите.",
        504: "Сервер не ответил вовремя.",
      }[response.status] || "Не удалось выполнить запрос";
      // Код нужен, чтобы разбираться было с чем: без него
      // все неполадки выглядят одинаково
      message += ` (код ${response.status})`;
    }
    throw new Error(message);
  }

  if (response.status === 204) return null;
  const type = response.headers.get("content-type") || "";
  return type.includes("json") ? response.json() : response.text();
}

/* ── Вспомогательное ───────────────────────────────────────── */

const MONTHS = ["января","февраля","марта","апреля","мая","июня",
                "июля","августа","сентября","октября","ноября","декабря"];
const WEEKDAYS = ["вс","пн","вт","ср","чт","пт","сб"];

const esc = s => String(s ?? "").replace(/[&<>"']/g,
  c => ({ "&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;" }[c]));

const plural = (n, one, few, many) => {
  const a = Math.abs(n) % 100;
  if (a >= 11 && a <= 19) return many;
  const b = a % 10;
  return b === 1 ? one : (b >= 2 && b <= 4 ? few : many);
};

const parseDate = s => {
  if (!s) return null;
  const d = new Date(s.length <= 10 ? s + "T00:00:00" : s);
  return isNaN(d) ? null : d;
};

const formatDate = d => d ? `${d.getDate()} ${MONTHS[d.getMonth()]}` : "";
/*
  Дата в местном часовом поясе, не в UTC.

  d.toISOString() переводит время в UTC перед тем, как отрезать дату —
  а Москва на три часа впереди. С полуночи до трёх часов ночи это
  давало ВЧЕРАШНЮЮ дату: «сегодня в расписании» на главном экране
  переставало находить сегодняшний день недели (day.date считает
  сервер в местном времени) и показывало «занятий нет», хотя
  вкладка «Расписание» тот же день видела верно — там дата уже
  считалась с поправкой на пояс. Поправка та же, что в schedule.js.
*/
const isoDate = d => {
  const copy = new Date(d);
  copy.setMinutes(copy.getMinutes() - copy.getTimezoneOffset());
  return copy.toISOString().slice(0, 10);
};
const daysUntil = d => {
  if (!d) return null;
  const today = new Date(); today.setHours(0,0,0,0);
  const target = new Date(d); target.setHours(0,0,0,0);
  return Math.round((target - today) / 86400000);
};

function deadlineInfo(days, done) {
  if (done) return { cls: "done", label: "выполнено", chip: "" };
  if (days === null) return { cls: "", label: "", chip: "" };
  if (days < 0)  return { cls: "late",  label: `просрочено на ${-days} ${plural(-days,"день","дня","дней")}`, chip: "chip--danger" };
  if (days === 0) return { cls: "today", label: "сдать сегодня", chip: "chip--danger" };
  if (days === 1) return { cls: "soon",  label: "завтра", chip: "chip--warn" };
  if (days <= 3)  return { cls: "soon",  label: `через ${days} ${plural(days,"день","дня","дней")}`, chip: "chip--warn" };
  return { cls: "ok", label: `через ${days} ${plural(days,"день","дня","дней")}`, chip: "" };
}

const el = id => document.getElementById(id);
const on = (target, event, handler) => target && target.addEventListener(event, handler);

/* ── Уведомления ───────────────────────────────────────────── */

const ICON_OK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><polyline points="20 6 9 17 4 12"/></svg>';
const ICON_ERR = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>';

function toast(message, kind = "") {
  const box = el("toasts");
  const node = document.createElement("div");
  node.className = "toast" + (kind ? ` toast--${kind}` : "");
  node.innerHTML = (kind === "ok" ? ICON_OK : kind === "danger" ? ICON_ERR : "")
                 + `<span>${esc(message)}</span>`;
  box.appendChild(node);
  setTimeout(() => {
    node.style.transition = "opacity .25s";
    node.style.opacity = "0";
    setTimeout(() => node.remove(), 260);
  }, 3200);
}

/* ── Движение ──────────────────────────────────────────────── */

/*
  Появление списка проигрывается только когда пришли новые данные.
  Список перерисовывается и при отметке о выполнении — самом частом
  действии, — и без этого ограничения он переигрывал бы появление
  на каждое нажатие. Движение, которое повторяется слишком часто,
  раздражает быстрее, чем его отсутствие.
*/
function animateIn(node) {
  if (!node) return;
  node.classList.remove("stagger-in");
  // Перезапуск анимации требует принудительной перерисовки: без
  // чтения offsetWidth браузер объединит снятие и установку класса
  void node.offsetWidth;
  node.classList.add("stagger-in");
  const done = () => node.classList.remove("stagger-in");
  setTimeout(done, 600);
}

/* ── Панель ────────────────────────────────────────────────── */

const Sheet = {
  open(title, bodyHtml, footHtml) {
    el("sheetTitle").textContent = title;
    el("sheetBody").innerHTML = bodyHtml;
    const foot = el("sheetFoot");
    if (footHtml) { foot.innerHTML = footHtml; foot.classList.remove("hidden"); }
    else foot.classList.add("hidden");
    el("sheet").classList.add("is-open");
    document.body.style.overflow = "hidden";
  },
  close() {
    el("sheet").classList.remove("is-open");
    document.body.style.overflow = "";
    if (typeof TG !== "undefined" && TG.active) TG.syncBackButton(State.screen);
  },
  isOpen() { return el("sheet").classList.contains("is-open"); },
};

/* ── Состояние ─────────────────────────────────────────────── */

const State = {
  tasks: [],
  materials: [],
  notifications: [],
  filter: "active",
  screen: "home",
  todayDay: null,   // день расписания, показанный превью на главной
};

/* ── Отрисовка: пустые состояния ───────────────────────────── */

function emptyState(icon, title, text, compact = false) {
  return `<div class="empty${compact ? " empty--compact" : ""}">
    <div class="empty__icon">${icon}</div>
    <div class="empty__title">${esc(title)}</div>
    <div class="empty__text">${esc(text)}</div>
  </div>`;
}

const EMPTY_ICONS = {
  tasks: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M9 11l3 3 8-8"/><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9"/></svg>',
  calendar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>',
  book: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>',
};

const skeleton = n => Array(n).fill('<div class="skeleton skeleton--task"></div>').join("");

/* ── Отрисовка: задания ────────────────────────────────────── */

const CHECK_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><polyline points="20 6 9 17 4 12"/></svg>';

function taskCard(task) {
  const due = parseDate(task.due_date);
  const days = daysUntil(due);
  const done = Boolean(task.is_completed_by_me);
  const info = deadlineInfo(days, done);

  const marks = [];
  if (info.label) marks.push(`<span class="chip ${info.chip}">${esc(info.label)}</span>`);
  marks.push(`<span>${esc(formatDate(due))}</span>`);
  if (task.attachments?.length)
    marks.push(`<span class="chip">📎 ${task.attachments.length}</span>`);
  if (task.comments_count)
    marks.push(`<span class="chip">💬 ${task.comments_count}</span>`);

  return `<article class="task task--${info.cls}${done ? " task--done" : ""}" data-task="${task.id}">
    <div class="task__body">
      <div class="task__subject">${esc(task.subject_name || "Без предмета")}</div>
      <div class="task__title">${esc(task.title)}</div>
      <div class="task__meta">${marks.join("")}</div>
    </div>
    <button class="task__check${done ? " is-done" : ""}" data-toggle="${task.id}"
            aria-label="Отметить выполненным">${CHECK_ICON}</button>
  </article>`;
}

function filterTasks(list, mode) {
  return list.filter(t => {
    const days = daysUntil(parseDate(t.due_date));
    const done = Boolean(t.is_completed_by_me);
    if (mode === "active") return !done && days !== null && days >= 0;
    if (mode === "soon")   return !done && days !== null && days >= 0 && days <= 3;
    if (mode === "done")   return done;
    return true;
  });
}

function renderTasks() {
  const list = filterTasks(State.tasks, State.filter);
  const box = el("taskList");
  if (!list.length) {
    const texts = {
      active: ["Актуальных заданий нет", "Задания появятся, когда их добавит староста или преподаватель."],
      soon:   ["Срочных заданий нет", "Здесь появятся задания со сроком в ближайшие три дня."],
      done:   ["Пока ничего не отмечено", "Отмечайте выполненные задания, чтобы не потерять их из виду."],
      all:    ["Заданий нет", "Как только появятся задания, они отобразятся здесь."],
    }[State.filter];
    box.innerHTML = emptyState(EMPTY_ICONS.tasks, texts[0], texts[1]);
    return;
  }
  box.innerHTML = list.map(taskCard).join("");
}

function renderHome() {
  const active = State.tasks.filter(t => {
    const d = daysUntil(parseDate(t.due_date));
    return !t.is_completed_by_me && d !== null && d >= 0;
  });
  const soon = active.filter(t => daysUntil(parseDate(t.due_date)) <= 3);
  const done = State.tasks.filter(t => t.is_completed_by_me);

  el("statSoon").textContent = soon.length;
  el("statActive").textContent = active.length;
  el("statDone").textContent = done.length;

  const badge = el("tasksBadge");
  if (soon.length) { badge.textContent = soon.length; badge.classList.remove("hidden"); }
  else badge.classList.add("hidden");

  const urgent = active.slice(0, 4);
  el("urgentTasks").innerHTML = urgent.length
    ? urgent.map(taskCard).join("")
    : emptyState(EMPTY_ICONS.tasks, "Ближайших сроков нет",
                 "Все задания выполнены или сроки ещё далеко.", true);
}

/* ── Отрисовка: расписание ─────────────────────────────────── */

/*
  Сам экран расписания живёт в schedule.js: у него несколько
  источников, своя навигация по неделям и свой кэш. Здесь остаётся
  только выжимка для главной — три ближайшие пары сегодня.
*/
function renderTodayLessons() {
  const box = el("todayLessons");
  if (!box) return;

  const week = (typeof Schedule !== "undefined") ? Schedule.week : null;
  const today = week && week.days.find(d => d.date === isoDate(new Date()));
  const list = today ? today.lessons.slice(0, 3) : [];
  // Клик по карточке открывает ту же панель, что и на вкладке
  // «Расписание» (см. делегированный обработчик click в bind()) —
  // ей нужен именно день, а не только пара, поэтому запоминаем его
  State.todayDay = today || null;

  if (!list.length) {
    box.innerHTML = emptyState(EMPTY_ICONS.calendar,
      week ? "Сегодня занятий нет" : "Расписание загружается", "", true);
    return;
  }

  box.innerHTML = list.map((lesson, index) => {
    const place = (lesson.places || [])[0] || {};
    const meta = [lesson.kind, place.room, place.teacher].filter(Boolean);
    return `<div class="lesson" data-lesson="${index}" role="button" tabindex="0">
      <div class="lesson__time">
        <div class="lesson__start">${esc(lesson.start)}</div>
        <div class="lesson__end">${esc(lesson.end)}</div>
      </div>
      <div class="lesson__body">
        <div class="lesson__name">${esc(lesson.subject)}</div>
        ${meta.length ? `<div class="lesson__meta">${
          meta.map(m => `<span>${esc(m)}</span>`).join("")}</div>` : ""}
      </div>
    </div>`;
  }).join("");
}

/* ── Отрисовка: материалы ──────────────────────────────────── */

function renderMaterials() {
  const box = el("materialList");
  if (!State.materials.length) {
    box.innerHTML = emptyState(EMPTY_ICONS.book, "Материалов пока нет",
      "Здесь появятся конспекты, методички и файлы к зачётам.");
    return;
  }
  box.innerHTML = State.materials.map(m => {
    const tags = [];
    if (m.material_type) tags.push(`<span class="chip chip--accent">${esc(m.material_type)}</span>`);
    if (m.subject_name) tags.push(`<span class="chip">${esc(m.subject_name)}</span>`);
    const files = (m.attachments || []).map(a =>
      `<a class="chip" href="${API}/api/v2/files/${a.id}" data-file="${a.id}">
         📎 ${esc(a.original_name || "файл")}</a>`).join(" ");
    return `<article class="task" style="cursor:default">
      <div class="task__body">
        <div class="task__title" style="margin-bottom:6px">${esc(m.title)}</div>
        ${m.description ? `<div class="small muted" style="margin-bottom:8px">${esc(m.description)}</div>` : ""}
        <div class="task__meta">${tags.join("")}${files}</div>
      </div>
    </article>`;
  }).join("");
}

/* ── Отрисовка: профиль ────────────────────────────────────── */

function showChangePassword() {
  Sheet.open("Смена пароля", `
    <div class="field">
      <label class="field__label">Текущий пароль</label>
      <input class="input" id="pwdCurrent" type="password" autocomplete="current-password">
    </div>
    <div class="field">
      <label class="field__label">Новый пароль</label>
      <input class="input" id="pwdNew" type="password" autocomplete="new-password">
      <div class="field__hint">Не короче 12 символов</div>
      <div class="field__error hidden" id="pwdError"></div>
    </div>
    <button class="btn" id="pwdSubmit">Сохранить</button>
  `);

  el("pwdSubmit").onclick = async () => {
    const current = el("pwdCurrent").value;
    const fresh = el("pwdNew").value;
    const error = el("pwdError");
    error.classList.add("hidden");

    if (fresh.length < 12) {
      error.textContent = "Новый пароль короче 12 символов";
      error.classList.remove("hidden");
      return;
    }
    try {
      await api("/api/v2/auth/change-password", {
        method: "POST",
        body: JSON.stringify({ current_password: current, new_password: fresh }),
      });
    } catch (e) {
      error.textContent = e.message;
      error.classList.remove("hidden");
      return;
    }
    // Смена пароля завершает остальные сессии, но текущая остаётся;
    // обновляем сведения о себе, чтобы подсказка исчезла
    Sheet.close();
    toast("Пароль изменён", "success");
    try {
      Auth.user = await api("/api/v2/auth/me");
      renderProfile();
    } catch { /* профиль обновится при следующей загрузке */ }
  };
}


function renderPasswordNotice(user) {
  /*
    Подсказка сменить выданный пароль.

    Пароль преподавателя генерируется системой, попадает в таблицу
    выгрузки и уходит через кафедру перепиской — то есть побывал
    в нескольких чужих руках. Это именно подсказка, а не принуждение:
    заставлять менять пароль на входе означало бы упереться в неё
    у людей, которым просто нужно посмотреть расписание.
  */
  const box = el("passwordNotice");
  if (!box) return;
  const temporary = !!user.password_is_temporary;
  box.classList.toggle("hidden", !temporary);
  if (temporary) {
    box.innerHTML =
      `<div class="notice__title">Пароль выдан системой</div>
       <div class="notice__text">Его знает тот, кто передавал вам доступ.
       Стоит задать свой — это займёт минуту.</div>
       <button class="btn btn--sm" id="btnChangePassword">Сменить пароль</button>`;
    const button = el("btnChangePassword");
    if (button) button.onclick = () => showChangePassword();
  }
}


function renderProfile() {
  const user = Auth.user || {};
  el("profileName").textContent = user.display_name || "Пользователь";
  el("profileRole").textContent = user.role_title || "";
  el("avatar").textContent = (user.display_name || "?").trim().charAt(0).toUpperCase();

  // Преподавателю показываем закреплённые за ним группы: именно они
  // определяют, где он может выдавать задания и выкладывать материалы.
  // Без этого списка он не знает границ своих прав.
  const assigned = (user.teacher_groups || []).map(g => g.name);

  const rows = [
    ["Группа", user.group_name],
    [assigned.length === 1 ? "Моя группа" : "Мои группы",
     assigned.length ? assigned.join(", ") : null],
    ["Факультет", user.faculty_name],
    ["Курс", user.course],
    // Номер нужен для разбора обращений: по нему человека находят
    // в журнале и в боте. Показан здесь, чтобы не выспрашивать
    ["Номер в системе", user.id],
    ["Номер в Telegram", user.telegram_id],
  ].filter(([, v]) => v);

  renderPasswordNotice(user);

  el("profileAcademic").innerHTML = rows.length
    ? rows.map(([label, value]) => `<div class="list__item">
        <span class="list__text">
          <span class="list__value">${esc(label)}</span>
          <span class="list__label">${esc(value)}</span>
        </span></div>`).join("")
    : `<div class="list__item"><span class="list__text">
         <span class="list__value">Сведения об обучении не заполнены</span>
       </span></div>`;

  el("adminSection").style.display = Auth.level >= 40 ? "" : "none";
  el("fabAdd").classList.toggle("hidden", Auth.level < 20);
  // Пароль вообще есть только у старосты (общий на группу) и у
  // сотрудников (личный) — у обучающегося входа по паролю нет
  el("btnChangePasswordProfile").classList.toggle("hidden", Auth.level < 20);

  // Разбирают вопросы те же, кто отвечает за задания
  const moderator = Auth.level >= 20;
  el("moderationSection").style.display = moderator ? "" : "none";
  if (moderator) {
    el("questionNotifyState").textContent =
      user.comment_notify === false ? "Отключены" : "Включены";
    loadPendingCount();
  }
}

/*
  Сколько вопросов ждёт проверки.

  Число в строке профиля — единственное, что напоминает о них тому,
  кто отключил уведомления в боте.
*/
async function loadPendingCount() {
  try {
    const list = await api("/api/v2/comments/pending");
    State.pending = list;
    el("questionsHint").textContent = list.length
      ? `${list.length} ${plural(list.length, "вопрос ждёт", "вопроса ждут", "вопросов ждут")} проверки`
      : "Непроверенных вопросов нет";
  } catch { /* профиль не должен ломаться из-за этого */ }
}

function openPendingQuestions() {
  const list = State.pending || [];
  if (!list.length) {
    Sheet.open("Вопросы на проверке", emptyState(EMPTY_ICONS.tasks,
      "Непроверенных вопросов нет",
      "Новые появятся здесь, как только их зададут."));
    return;
  }

  Sheet.open("Вопросы на проверке", list.map(item => `
    <div class="card" style="padding:13px;margin-bottom:9px">
      <div class="small muted">${esc(item.homework_title || "Задание")}${
        item.group_name ? " · " + esc(item.group_name) : ""}</div>
      <div style="font-size:14px;margin-top:6px">
        <b>${esc(item.author_name || "Обучающийся")}:</b> ${esc(item.text)}
      </div>
      <div class="btn-row" style="margin-top:10px">
        <button class="btn btn--sm" data-approve="${item.id}">Опубликовать</button>
        <button class="btn btn--ghost btn--sm" data-reject="${item.id}">Отклонить</button>
      </div>
    </div>`).join(""));
}

async function toggleQuestionNotify() {
  const user = Auth.user || {};
  const next = user.comment_notify === false;
  try {
    const me = await api("/api/v2/auth/comment-notify", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: next }),
    });
    Store.set("user", Object.assign({}, user, { comment_notify: me.comment_notify }));
    renderProfile();
    toast(me.comment_notify ? "Уведомления включены" : "Уведомления отключены", "ok");
  } catch (e) { toast(e.message, "danger"); }
}

/* ── Загрузка данных ───────────────────────────────────────── */

async function loadTasks() {
  el("taskList").innerHTML = skeleton(3);
  try {
    State.tasks = await api("/api/v2/homeworks?only_active=false&limit=300");
  } catch (e) {
    State.tasks = [];
    toast(e.message, "danger");
  }
  renderTasks();
  renderHome();
  animateIn(el("taskList"));
}

async function loadMaterials() {
  try { State.materials = await api("/api/v2/materials?limit=200"); }
  catch { State.materials = []; }
  renderMaterials();
  animateIn(el("materialList"));
}

async function loadSchedule() {
  await Schedule.init();
  renderTodayLessons();
}

async function loadAll() {
  renderProfile();
  // Нужно уже сейчас: у преподавателя группы нет никогда (своё
  // расписание — по ruz_teacher_id, через избранные цели), и решать
  // «расписание настроено?» по одному group_id для него было бы
  // неверно — он увидел бы «группа не выбрана», хотя расписание уже
  // подтянулось само
  await Schedule.loadTargets();
  if (applyNoGroupMode()) {       // ни группы, ни расписания — подбирать нечего
    await loadSchedule();
    return;
  }
  // Счётчик уведомлений — сразу: он висит в шапке на всех экранах,
  // и пустой колокольчик при накопившихся вопросах вводит в заблуждение
  loadNotifications();

  // Задания грузятся первыми: расписание опирается на них, когда
  // подписывает пару значком «есть задание к сроку»
  await loadTasks();
  await Promise.allSettled([loadMaterials(), loadSchedule()]);
}

/*
  Группа ещё не выбрана.

  Пароль обучающемуся больше не нужен, но задания принадлежат
  конкретной группе, и пока человек не добавил её расписание,
  подбирать нечего. Вместо пустого списка — что сделать и где.
*/
function applyNoGroupMode() {
  const known = Boolean((Auth.user || {}).group_id) || Schedule.targets.length > 0;
  document.documentElement.classList.toggle("is-nogroup", !known);
  if (known) return false;

  const notice = (what) => emptyState(EMPTY_ICONS.tasks,
    `${what} появятся после выбора группы`,
    "Откройте «Расписание», нажмите «+» и найдите свою группу — "
    + "задания и материалы подтянутся сами.");

  el("taskList").innerHTML = notice("Задания");
  el("materialList").innerHTML = notice("Материалы");
  el("urgentTasks").innerHTML = emptyState(EMPTY_ICONS.tasks,
    "Группа не выбрана", "Добавьте её расписание — задания появятся здесь.", true);

  ["statSoon", "statActive", "statDone"].forEach(id => el(id).textContent = "—");
  el("fabAdd").classList.add("hidden");
  return true;
}

/* ── Карточка задания ──────────────────────────────────────── */

async function openTask(id) {
  const task = State.tasks.find(t => t.id === Number(id));
  if (!task) return;

  const due = parseDate(task.due_date);
  const days = daysUntil(due);
  const info = deadlineInfo(days, task.is_completed_by_me);

  const files = (task.attachments || []).map(a =>
    `<a class="list__item" href="${API}/api/v2/files/${a.id}" data-file="${a.id}">
       <span class="list__icon">📎</span>
       <span class="list__text">
         <span class="list__label">${esc(a.original_name || "Файл")}</span>
         <span class="list__value">${a.size_bytes ? Math.round(a.size_bytes/1024) + " КБ" : ""}</span>
       </span></a>`).join("");

  const canEdit = Auth.level >= 20;

  Sheet.open(task.title, `
    <div class="stack">
      <div>
        <span class="chip chip--accent">${esc(task.subject_name || "Без предмета")}</span>
        ${info.label ? `<span class="chip ${info.chip}">${esc(info.label)}</span>` : ""}
      </div>
      <div class="list">
        <div class="list__item"><span class="list__text">
          <span class="list__value">Срок сдачи</span>
          <span class="list__label">${esc(formatDate(due))}</span></span></div>
        ${task.group_name ? `<div class="list__item"><span class="list__text">
          <span class="list__value">Группа</span>
          <span class="list__label">${esc(task.group_name)}</span></span></div>` : ""}
        ${task.author_name ? `<div class="list__item"><span class="list__text">
          <span class="list__value">Добавил</span>
          <span class="list__label">${esc(task.author_name)}</span></span></div>` : ""}
      </div>
      ${task.description ? `<div class="card" style="padding:14px;white-space:pre-wrap">${esc(task.description)}</div>` : ""}
      ${files ? `<div><div class="section__title" style="margin-bottom:8px">Файлы</div>
                 <div class="list">${files}</div></div>` : ""}
      <div>
        <div class="section__title" style="margin-bottom:8px">Обсуждение</div>
        <div id="comments"><div class="skeleton" style="height:60px"></div></div>
        <div style="display:flex;gap:8px;margin-top:10px">
          <input class="input" id="commentText" placeholder="Задать вопрос по заданию">
          <button class="btn btn--accent btn--sm" id="commentSend">Отправить</button>
        </div>
      </div>
    </div>`,
    `<div class="btn-row">
       <button class="btn ${task.is_completed_by_me ? "btn--ghost" : ""}" data-toggle="${task.id}">
         ${task.is_completed_by_me ? "Снять отметку" : "Выполнено"}
       </button>
       ${canEdit ? `<button class="btn btn--danger" data-delete="${task.id}">Удалить</button>` : ""}
     </div>`);

  loadComments(task.id);
}

/*
  Обсуждение задания.

  Вопрос попадает в ленту не сразу: его сначала смотрит тот, кто
  за задание отвечает. Автору своё сообщение видно всегда — с
  пометкой, что оно на проверке или отклонено. Комментарий,
  исчезнувший без объяснения, человек напишет второй раз.
*/
const COMMENT_STATE = {
  pending:  { label: "на проверке", chip: "chip--warn" },
  rejected: { label: "не опубликован", chip: "chip--danger" },
};

async function loadComments(taskId) {
  const box = el("comments");
  if (!box) return;
  try {
    const list = await api(`/api/v2/homeworks/${taskId}/comments`);
    box.innerHTML = list.length ? list.map(commentCard).join("")
      : '<p class="small muted center" style="padding:12px">Вопросов пока нет</p>';
  } catch { box.innerHTML = '<p class="small muted">Не удалось загрузить</p>'; }
}

function commentCard(c) {
  const state = COMMENT_STATE[c.status];
  const when = new Date(c.created_at).toLocaleString("ru",
    { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });

  // Кнопки проверки — только у того, кто отвечает за группу,
  // и только под тем, что ещё не разобрано
  const actions = (c.can_moderate && c.status === "pending")
    ? `<div class="btn-row" style="margin-top:9px">
         <button class="btn btn--sm" data-approve="${c.id}">Опубликовать</button>
         <button class="btn btn--ghost btn--sm" data-reject="${c.id}">Отклонить</button>
       </div>`
    : "";

  return `<div class="card" style="padding:11px 13px;margin-bottom:7px">
    <div class="small muted" style="margin-bottom:3px">
      <b>${esc(c.author_name || "Пользователь")}</b> · ${when}
      ${state ? `<span class="chip ${state.chip}">${state.label}</span>` : ""}
    </div>
    <div style="font-size:14px">${esc(c.text)}</div>
    ${c.reject_reason ? `<div class="small muted" style="margin-top:5px">
       Причина: ${esc(c.reject_reason)}</div>` : ""}
    ${actions}
  </div>`;
}

async function decideComment(commentId, approve, taskId) {
  let reason = "";
  if (!approve) {
    reason = (prompt("Причина — её увидит автор. Можно оставить пустой:") || "").trim();
  }
  try {
    await api(`/api/v2/comments/${commentId}/decide`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approve, reason }),
    });
    toast(approve ? "Вопрос опубликован" : "Вопрос отклонён", approve ? "ok" : "");
    if (taskId) loadComments(taskId);
  } catch (e) { toast(e.message, "danger"); }
}

async function toggleTask(id) {
  try {
    const result = await api(`/api/v2/homeworks/${id}/complete`, { method: "POST" });
    const task = State.tasks.find(t => t.id === Number(id));
    if (task) task.is_completed_by_me = result.completed;
    renderTasks(); renderHome();
    toast(result.detail, result.completed ? "ok" : "");
    return result.completed;
  } catch (e) { toast(e.message, "danger"); }
}

/* ── Добавление задания ────────────────────────────────────── */

/*
  prefill — заполнение из карточки пары (Schedule.addTaskForLesson).

  Без пары человек и так помнит предмет и обычно ставит срок через
  неделю — потому это и было единственным умолчанием. С парой всё
  известно точнее: предмет виден в расписании, а «через неделю» —
  не догадка, а дата того же дня недели, когда пара пройдёт снова.
  При этом список заданий всё равно не показывает, к какой паре
  относится задание: угадать это можно только по совпадению
  названия предмета (см. Schedule.taskFor) — привязки по номеру
  пары в базе нет и не появилось.
*/
function openAddTask(prefill = {}) {
  const user = Auth.user || {};
  const fallbackDue = new Date(); fallbackDue.setDate(fallbackDue.getDate() + 7);
  const due = prefill.dueDate || isoDate(fallbackDue);
  const groups = prefill.groupName || user.group_name || "";

  Sheet.open("Новое задание", `
    <form id="addForm">
      <div class="field">
        <label class="field__label" for="addGroup">Группы</label>
        <input class="input" id="addGroup" value="${esc(groups)}"
               placeholder="БАиА25-1, БАиА25-2">
        <div class="field__hint">Несколько групп — через запятую</div>
      </div>
      <div class="field" style="position:relative">
        <label class="field__label" for="addSubject">Предмет</label>
        <input class="input" id="addSubject" autocomplete="off"
               value="${esc(prefill.subject || "")}"
               placeholder="Например: Математический анализ">
        <div class="suggest hidden" id="addSubjectSuggest"
             style="position:absolute; z-index:5; width:100%"></div>
      </div>
      <div class="field">
        <label class="field__label" for="addTitle">Название задания</label>
        <input class="input" id="addTitle" placeholder="Например: Задачи 3.4–3.12">
      </div>
      <div class="field">
        <label class="field__label" for="addDesc">Описание</label>
        <textarea class="textarea" id="addDesc"
                  placeholder="Что сделать, откуда, в каком виде сдавать"></textarea>
      </div>
      <div class="field">
        <label class="field__label" for="addDue">Срок сдачи</label>
        <input class="input" id="addDue" type="date" value="${esc(due)}">
        ${prefill.dueDate ? '<div class="field__hint">Дата следующего занятия '
          + 'по этому предмету — при необходимости поменяйте</div>' : ""}
      </div>
      <div class="field">
        <label class="field__label" for="addFiles">Файлы</label>
        <input class="input" id="addFiles" type="file" multiple>
        <div class="field__hint">До 10 файлов, каждый не больше 20 МБ</div>
      </div>
    </form>`,
    `<button class="btn" id="addSubmit">Добавить задание</button>`);

  bindSubjectSuggest();
}

/*
  Свой список подсказок для поля «Предмет» — не родной <datalist>.

  У него два практических недостатка, оба замечены на реальном
  использовании: список показывается только после того, как начали
  печатать (а весь смысл подсказки — увидеть варианты сразу), и на
  телефоне он попросту не работает как надо (в Safari на iOS
  подсказки <datalist> не показываются вообще, в Chrome на Android —
  через раз, по-другому, чем на столе). Список из своих <div>
  ведёт себя одинаково везде, потому что это просто обычная вёрстка.
*/
function bindSubjectSuggest() {
  const input = el("addSubject");
  const box = el("addSubjectSuggest");
  if (!input || !box) return;

  const subjects = scheduleSubjects();

  const render = () => {
    const query = input.value.trim().toLowerCase();
    const items = query
      ? subjects.filter(s => s.toLowerCase().includes(query))
      : subjects;
    if (!items.length) { box.classList.add("hidden"); return; }
    box.innerHTML = items.map(s =>
      `<div class="suggest__item" data-subject="${esc(s)}">${esc(s)}</div>`).join("");
    box.classList.remove("hidden");
  };

  on(input, "focus", render);
  on(input, "input", render);
  // Клик по подсказке успевает случиться до скрытия по blur
  // только если само скрытие чуть отложено
  on(input, "blur", () => setTimeout(() => box.classList.add("hidden"), 150));

  on(box, "mousedown", event => event.preventDefault()); // не отнимать фокус у поля раньше клика
  on(box, "click", event => {
    const item = event.target.closest("[data-subject]");
    if (!item) return;
    input.value = item.dataset.subject;
    box.classList.add("hidden");
  });
}

/*
  Предметы для подсказки в поле «Предмет».

  Точного справочника дисциплин в системе нет (см. Schedule.taskFor) —
  берём названия прямо из уже загруженной недели расписания. Без
  выбранного расписания или до его загрузки список будет пустым,
  и поле останется обычным полем ввода, без выпадающих вариантов.
*/
function scheduleSubjects() {
  if (typeof Schedule === "undefined" || !Schedule.week) return [];
  const names = new Set();
  Schedule.week.days.forEach(day => day.lessons.forEach(l => {
    if (l.subject) names.add(l.subject);
  }));
  return [...names].sort();
}

async function submitTask() {
  const groups = el("addGroup").value.split(",").map(s => s.trim()).filter(Boolean);
  const subject = el("addSubject").value.trim();
  const title = el("addTitle").value.trim();
  const due = el("addDue").value;

  if (!groups.length) return toast("Укажите хотя бы одну группу", "danger");
  if (!subject) return toast("Укажите предмет", "danger");
  if (!title) return toast("Укажите название задания", "danger");
  if (!due) return toast("Укажите срок сдачи", "danger");

  const button = el("addSubmit");
  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span> Сохраняю…';

  const files = el("addFiles").files;
  let created = 0;
  const failed = [];

  for (const group of groups) {
    const form = new FormData();
    form.append("group_name", group);
    form.append("subject_name", subject);
    form.append("title", title);
    form.append("description", el("addDesc").value.trim());
    form.append("due_date", due);
    for (const file of files) form.append("files", file);

    try {
      await api("/api/v2/homeworks", { method: "POST", body: form,
                                       signal: AbortSignal.timeout(120000) });
      created++;
    } catch (e) { failed.push(`${group}: ${e.message}`); }
  }

  button.disabled = false;
  button.textContent = "Добавить задание";

  if (created) {
    Sheet.close();
    toast(created > 1 ? `Задание добавлено для ${created} групп` : "Задание добавлено", "ok");
    loadTasks();
  }
  if (failed.length) toast(failed[0], "danger");
}

/* ── Навигация ─────────────────────────────────────────────── */

function goto(screen) {
  if (typeof TG !== "undefined" && TG.active) TG.remember(State.screen, screen);
  State.screen = screen;
  document.querySelectorAll(".screen").forEach(s =>
    s.classList.toggle("is-active", s.id === "scr-" + screen));
  document.querySelectorAll(".nav__item").forEach(b =>
    b.classList.toggle("is-active", b.dataset.screen === screen));
  el("fabAdd").classList.toggle("hidden", !(screen === "tasks" && Auth.level >= 20));
  window.scrollTo({ top: 0, behavior: "instant" });
  if (screen === "profile") renderProfile();
}

/* ── Вход и выход ──────────────────────────────────────────── */

function showAuth() {
  el("auth").classList.remove("hidden");
  el("app").classList.add("hidden");
}

/*
  Имя для приветствия.

  У обучающегося display_name — само по себе то, что нужно показать
  («Иван» или «Обучающийся БАиА25-1»), первое слово. У преподавателя
  запись — «Фамилия И.О.» из расписания или «Фамилия Имя Отчество»
  из ручного импорта деканатом: и там, и там первое слово — фамилия,
  а обращаться по фамилии в приветствии звучит казённо. Показываем
  то, что идёт после фамилии, — инициалы или имя-отчество, смотря
  что есть.
*/
function greetingName(user) {
  const name = (user.display_name || "").trim();
  if (!name) return "";
  const parts = name.split(/\s+/);
  if ((user.role_level || 0) >= 30 && parts.length > 1) {
    return parts.slice(1).join(" ");
  }
  return parts[0];
}

function showApp() {
  el("auth").classList.add("hidden");
  el("app").classList.remove("hidden");
  const user = Auth.user || {};
  el("topGroup").textContent = user.group_name || user.role_title || "Финансовый университет";
  const hour = new Date().getHours();
  const name = greetingName(user);
  el("greeting").textContent =
    (hour < 5 ? "Доброй ночи" : hour < 12 ? "Доброе утро"
     : hour < 18 ? "Добрый день" : "Добрый вечер")
    + (name ? ", " + name : "");
  const now = new Date();
  el("today").textContent =
    `${WEEKDAYS[now.getDay()]}, ${now.getDate()} ${MONTHS[now.getMonth()]}`;
  loadAll();
}

/* ── Уведомления ───────────────────────────────────────────── */

/*
  Колокольчик в шапке.

  Сообщение в мессенджере можно отключить, пропустить, потерять
  в потоке чатов. Преподаватель, заходящий раз в неделю, читает
  не переписку с ботом, а свой кабинет — поэтому уведомление живёт
  ещё и здесь, со счётчиком, который видно с любого экрана.
*/
const NOTE_ICONS = {
  comment:    '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  moderation: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>',
  homework:   '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M9 11l3 3 8-8"/><path d="M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h9"/></svg>',
  schedule:   '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg>',
};

async function loadNotifications() {
  try {
    const data = await api("/api/v2/notifications?limit=30");
    State.notifications = data.items || [];
    renderBell(data.unread || 0);
    return data;
  } catch { return null; }
}

function renderBell(unread) {
  const badge = el("bellCount");
  if (!badge) return;
  badge.textContent = unread > 99 ? "99+" : String(unread);
  badge.classList.toggle("hidden", !unread);
}

function relativeTime(iso) {
  const when = parseDate(iso);
  if (!when) return "";
  const minutes = Math.round((Date.now() - when.getTime()) / 60000);
  if (minutes < 1) return "только что";
  if (minutes < 60) return `${minutes} ${plural(minutes, "минуту", "минуты", "минут")} назад`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} ${plural(hours, "час", "часа", "часов")} назад`;
  return when.toLocaleDateString("ru", { day: "numeric", month: "long" });
}

async function openNotifications() {
  Sheet.open("Уведомления", '<div class="skeleton skeleton--task"></div>');
  const data = await loadNotifications();

  if (!data || !State.notifications.length) {
    el("sheetBody").innerHTML = emptyState(EMPTY_ICONS.tasks,
      "Уведомлений нет",
      "Здесь появятся вопросы к вашим заданиям и другие события.");
    return;
  }

  el("sheetBody").innerHTML = `<div class="list">${
    State.notifications.map(item => `
      <div class="note${item.is_read ? "" : " note--unread"}"
           ${item.homework_id ? `data-note-task="${item.homework_id}"` : ""}>
        <span class="note__icon">${NOTE_ICONS[item.kind] || NOTE_ICONS.comment}</span>
        <span class="note__body">
          <span class="note__title">${esc(item.title)}</span>
          ${item.body ? `<span class="note__text">${esc(item.body)}</span>` : ""}
          <span class="note__when">${relativeTime(item.created_at)}</span>
        </span>
      </div>`).join("")
  }</div>`;

  // Открыли — значит прочитали. Оставлять счётчик гореть после
  // того, как человек всё просмотрел, — способ приучить его
  // не обращать на счётчик внимания
  try {
    await api("/api/v2/notifications/read", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: [] }),
    });
    renderBell(0);
  } catch {}
}

/*
  Совпадает ли сервер с приложением.

  Страницу сервер отдаёт с диска, а собственный код держит в памяти.
  После обновления это расходится: экран новый, сервер прежний, —
  и человек видит непонятные ошибки на ровном месте. Проверка
  спрашивает у сервера список разделов и смотрит, знает ли он то,
  чем пользуется этот экран.
*/
async function checkServerFreshness() {
  try {
    const schema = await fetch(API + "/openapi.json").then(r => r.json());
    const paths = Object.keys(schema.paths || {});
    if (!paths.includes("/api/v2/auth/login/student")) {
      return "Сервер запущен со старым кодом: перезапустите программу "
           + "(окно ЗАПУСТИТЬ.bat), иначе вход без пароля не сработает.";
    }
  } catch { /* нет сети или сервер занят — молчим, не пугаем зря */ }
  return "";
}

async function doLogin(event) {
  event.preventDefault();
  const button = el("loginBtn");
  const error = el("loginError");
  error.classList.add("hidden");
  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span> Вход…';

  try {
    const group = el("loginGroup").value.trim();
    const password = el("loginPassword").value;

    // Пустой пароль — это не забывчивость, а обычный вход
    // обучающегося: пароль остался только у старосты
    const data = password
      ? await api("/api/v2/auth/login/group", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ group_name: group, password }),
        })
      : await api("/api/v2/auth/login/student", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ group_name: group }),
        });
    Auth.save(data);
    el("loginPassword").value = "";
    showApp();
  } catch (e) {
    let message = Demo.isOffline
      ? "Страница открыта без сервера. Нажмите «Вход для сотрудников» "
        + "и войдите как demo / demo"
      : e.message;

    // Частая причина непонятного отказа — сервер не перезапустили
    // после обновления. Проверяем и говорим прямо
    if (!Demo.isOffline) {
      const stale = await checkServerFreshness();
      if (stale) message = stale;
    }

    error.textContent = message;
    error.classList.remove("hidden");
  } finally {
    button.disabled = false;
    button.textContent = "Войти";
  }
}

async function doStaffLogin(event) {
  event.preventDefault();
  const button = el("staffBtn");
  const error = el("staffError");
  error.classList.add("hidden");

  // Демонстрационная учётная запись работает без сервера
  const login = el("staffLogin").value;
  const password = el("staffPassword").value;
  if (Demo.matches(login, password)) {
    Demo.active = true;
    Store.set("demo", true);
    Auth.save({ access_token: "demo", refresh_token: "demo", user: Demo.user() });
    el("staffPassword").value = "";
    showApp();
    toast("Демонстрационный режим: данные вымышленные", "");
    return;
  }

  if (Demo.isOffline) {
    error.textContent = "Страница открыта без сервера. Для просмотра "
                      + "войдите как demo / demo";
    error.classList.remove("hidden");
    return;
  }

  button.disabled = true;
  button.innerHTML = '<span class="spinner"></span> Вход…';

  try {
    const data = await api("/api/v2/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        login: el("staffLogin").value.trim(),
        password: el("staffPassword").value,
      }),
    });
    Auth.save(data);
    el("staffPassword").value = "";
    showApp();
  } catch (e) {
    error.textContent = e.message;
    error.classList.remove("hidden");
  } finally {
    button.disabled = false;
    button.textContent = "Войти";
  }
}

async function doLogout() {
  if (!confirm("Выйти из системы?")) return;
  if (Demo.active) {
    Demo.active = false;
    Store.remove("demo");
    Auth.clear();
    showAuth();
    return;
  }
  try {
    await api("/api/v2/auth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: Auth.refresh }),
    });
  } catch {}
  Auth.clear();
  showAuth();
}

async function doErase() {
  if (!confirm(
    "Удалить ваши персональные данные?\n\n" +
    "Будут удалены имя, идентификатор и привязка к группе.\n" +
    "Добавленные вами задания сохранятся без вашего имени.\n\n" +
    "Действие необратимо."
  )) return;
  try {
    await api("/api/v2/auth/me", { method: "DELETE" });
    Auth.clear();
    toast("Данные удалены", "ok");
    setTimeout(showAuth, 900);
  } catch (e) { toast(e.message, "danger"); }
}

/* ── Скачивание файла с авторизацией ───────────────────────── */

async function downloadFile(id, link) {
  try {
    const response = await fetch(`${API}/api/v2/files/${id}`, { headers: Auth.headers() });
    if (!response.ok) throw new Error("Файл недоступен");
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = link?.textContent?.trim() || "file";
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) { toast(e.message, "danger"); }
}

/* ── Прочие действия ───────────────────────────────────────── */

async function subscribeCalendar() {
  /*
    Адрес ленты запрашивается у сервера: в нём подпись, которую нельзя
    собрать на клиенте. Прежде адрес складывался из названия группы,
    а названия перебираются — задания читал кто угодно без входа.
  */
  let path;
  try {
    path = (await api("/api/v2/calendar/my")).url;
  } catch (e) {
    return toast(e.message || "Не удалось получить ссылку", "danger");
  }
  if (/iPad|iPhone|Mac/.test(navigator.userAgent)) {
    location.href = `webcal://${location.host}${path}`;
  } else {
    window.open(`https://calendar.google.com/calendar/r?cid=${encodeURIComponent(API + path)}`,
                "_blank");
  }
}

function showPolicy() {
  Sheet.open("Политика конфиденциальности", `
    <div class="stack small" style="line-height:1.6">
      <p><b>Оператор:</b> ФГОБУ ВО «Финансовый университет при Правительстве
      Российской Федерации», 125167, Москва, Ленинградский проспект, 49/2.</p>
      <p><b>Какие данные обрабатываются:</b> имя и идентификатор в мессенджере,
      учебная группа, отметки о выполнении заданий, время входа.</p>
      <p><b>Что не собирается:</b> адрес электронной почты, номер телефона,
      паспортные данные, местоположение, оценки и сведения об успеваемости.</p>
      <p><b>Цели:</b> разграничение доступа, показ заданий и расписания,
      уведомления о сроках сдачи.</p>
      <p><b>Основания:</b> согласие субъекта (ст. 6 № 152-ФЗ) и организация
      учебного процесса (№ 273-ФЗ).</p>
      <p><b>Хранение:</b> серверы на территории Российской Федерации.
      Данные удаляются по требованию немедленно, иначе — в течение года
      после завершения обучения.</p>
      <p><b>Ваши права:</b> получить сведения об обработке, потребовать
      уточнения или удаления, отозвать согласие — кнопка «Удалить мои данные».</p>
      <p><b>Обращения:</b> academy@fa.ru</p>
    </div>`);
}

/* ── Обработчики ───────────────────────────────────────────── */

function bind() {
  on(el("loginGroupForm"), "submit", doLogin);
  on(el("loginStaffForm"), "submit", doStaffLogin);

  // Поле пароля раскрывается по требованию: на виду оно заставляло
  // искать пароль тех, кому он не нужен и не положен
  on(el("editorToggle"), "click", event => {
    event.preventDefault();
    const field = el("editorField");
    const hidden = field.classList.toggle("hidden");
    event.target.textContent = hidden
      ? "Я староста — ввести пароль"
      : "Я обучающийся — без пароля";
    if (!hidden) el("loginPassword").focus();
    else el("loginPassword").value = "";
  });

  on(el("switchAuth"), "click", event => {
    event.preventDefault();
    const staff = el("loginStaffForm").classList.toggle("hidden");
    el("loginGroupForm").classList.toggle("hidden", !staff);
    event.target.textContent = staff ? "Вход для сотрудников" : "Вход по паролю группы";
  });

  document.querySelectorAll(".nav__item").forEach(button =>
    on(button, "click", () => goto(button.dataset.screen)));

  document.querySelectorAll("[data-goto]").forEach(link =>
    on(link, "click", event => { event.preventDefault(); goto(link.dataset.goto); }));

  el("taskFilters").addEventListener("click", event => {
    const button = event.target.closest(".filter");
    if (!button) return;
    State.filter = button.dataset.filter;
    document.querySelectorAll(".filter").forEach(b =>
      b.classList.toggle("is-active", b === button));
    renderTasks();
  });

  // Пары в превью «Сегодня в расписании» на главной — та же карточка,
  // что открывает вкладка «Расписание» (Schedule.openLessonSheet)
  on(el("todayLessons"), "click", event => {
    const card = event.target.closest("[data-lesson]");
    if (!card || !State.todayDay || typeof Schedule === "undefined") return;
    const lesson = State.todayDay.lessons[Number(card.dataset.lesson)];
    if (lesson) Schedule.openLessonSheet(State.todayDay, lesson);
  });
  on(el("todayLessons"), "keydown", event => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const card = event.target.closest("[data-lesson]");
    if (!card) return;
    event.preventDefault();
    card.click();
  });

  // Делегирование: карточки, отметки, файлы
  document.body.addEventListener("click", async event => {
    const toggle = event.target.closest("[data-toggle]");
    if (toggle) {
      event.stopPropagation();
      const done = await toggleTask(toggle.dataset.toggle);
      if (toggle.classList.contains("btn")) Sheet.close();
      else toggle.classList.toggle("is-done", Boolean(done));
      return;
    }

    const remove = event.target.closest("[data-delete]");
    if (remove) {
      if (!confirm("Удалить задание? Действие необратимо.")) return;
      try {
        await api(`/api/v2/homeworks/${remove.dataset.delete}`, { method: "DELETE" });
        Sheet.close();
        toast("Задание удалено", "ok");
        loadTasks();
      } catch (e) { toast(e.message, "danger"); }
      return;
    }

    const file = event.target.closest("[data-file]");
    if (file) { event.preventDefault(); downloadFile(file.dataset.file, file); return; }

    const note = event.target.closest("[data-note-task]");
    if (note) {
      Sheet.close();
      goto("tasks");
      setTimeout(() => openTask(note.dataset.noteTask), 250);
      return;
    }

    const card = event.target.closest("[data-task]");
    if (card) { openTask(card.dataset.task); return; }

    if (event.target.id === "commentSend") {
      const input = el("commentText");
      const text = input.value.trim();
      if (!text) return;
      const taskId = document.querySelector("[data-toggle]")?.dataset.toggle;
      try {
        await api(`/api/v2/homeworks/${taskId}/comments`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text }),
        });
        input.value = "";
        loadComments(taskId);
      } catch (e) { toast(e.message, "danger"); }
      return;
    }

    const approve = event.target.closest("[data-approve]");
    const reject = event.target.closest("[data-reject]");
    if (approve || reject) {
      const node = approve || reject;
      const taskId = document.querySelector("[data-toggle]")?.dataset.toggle;
      decideComment(node.dataset.approve || node.dataset.reject,
                    Boolean(approve), taskId);
      return;
    }

    if (event.target.id === "addSubmit") { submitTask(); return; }
  });

  on(el("sheetClose"), "click", () => Sheet.close());
  on(el("sheet"), "click", event => { if (event.target.id === "sheet") Sheet.close(); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") Sheet.close(); });

  on(el("fabAdd"), "click", openAddTask);
  on(el("btnRefresh"), "click", () => {
    toast("Обновляю…");
    // Кнопку обновления жмут именно тогда, когда показанное
    // расписание кажется устаревшим, — сохранённые недели надо
    // выбросить, иначе она вернёт ровно то же самое
    if (typeof Schedule !== "undefined") Schedule.cache.clear();
    loadAll();
  });
  on(el("btnLogout"), "click", doLogout);
  on(el("btnErase"), "click", doErase);
  on(el("btnPolicy"), "click", showPolicy);
  on(el("btnChangePasswordProfile"), "click", () => showChangePassword());
  on(el("btnBell"), "click", openNotifications);
  on(el("btnQuestions"), "click", openPendingQuestions);
  on(el("btnQuestionNotify"), "click", toggleQuestionNotify);
  on(el("btnCalendar"), "click", subscribeCalendar);

  on(el("btnTheme"), "click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    Store.set("theme", next);
  });
}

/* ── Запуск ────────────────────────────────────────────────── */

async function joinByInvite() {
  const match = location.pathname.match(/^\/join\/([\w-]+)$/);
  if (!match) return;
  const code = match[1];
  try {
    const info = await api(`/api/v2/invite/${code}`);
    if (!Auth.isIn) {
      Store.set("pendingInvite", code);
      toast(`Войдите, чтобы присоединиться к группе ${info.group_name}`);
      return;
    }
    if (confirm(`Присоединиться к группе «${info.group_name}»?`)) {
      await api(`/api/v2/invite/${code}/join`, { method: "POST" });
      toast("Вы присоединились к группе", "ok");
      const me = await api("/api/v2/auth/me");
      Store.set("user", me);
      loadAll();
    }
  } catch (e) { toast(e.message, "danger"); }
  finally { history.replaceState(null, "", "/"); }
}

async function applyPendingInvite() {
  const code = Store.get("pendingInvite", "");
  if (!code || !Auth.isIn) return;
  Store.remove("pendingInvite");
  try {
    await api(`/api/v2/invite/${code}/join`, { method: "POST" });
    const me = await api("/api/v2/auth/me");
    Store.set("user", me);
    toast("Вы присоединились к группе", "ok");
  } catch {}
}

/** Подсказка о демонстрационном входе, когда сервера нет. */
function showDemoHint() {
  if (!Demo.isOffline) return;
  const card = document.querySelector(".auth__card");
  if (!card || document.getElementById("demoHint")) return;

  const hint = document.createElement("div");
  hint.id = "demoHint";
  hint.className = "auth__note";
  hint.style.background = "var(--accent-soft)";
  hint.style.color = "var(--teal)";
  hint.innerHTML =
    "<b>Просмотр без сервера</b><br>"
    + "Логин <b>demo</b>, пароль <b>demo</b> — раздел «Вход для сотрудников». "
    + "Данные вымышленные, изменения не сохраняются.";
  card.insertBefore(hint, card.querySelector(".auth__switch"));
}

function init() {
  const theme = Store.get("theme", "");
  if (theme) document.documentElement.dataset.theme = theme;

  Demo.active = Store.get("demo", false) === true;

  bind();
  showDemoHint();

  // Внутри Telegram вход происходит сам, по подписи мессенджера.
  // Вне его вызов возвращается сразу и ничего не грузит
  const ready = (typeof TG !== "undefined")
    ? TG.init().catch(() => false)          // сбой адаптера не должен
    : Promise.resolve(false);               // оставлять пустой экран
  ready.then(entered => {
    if (entered || Auth.isIn) { showApp(); if (!Demo.active) applyPendingInvite(); }
    else showAuth();
  });

  joinByInvite();

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  }
}

document.addEventListener("DOMContentLoaded", init);
