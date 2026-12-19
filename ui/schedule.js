/* ═══════════════════════════════════════════════════════════════
   ФА Студент — экран расписания

   Расписание отделено от остального приложения, потому что живёт
   по своим правилам: у него несколько источников (своя группа,
   чужая группа, преподаватель), собственная навигация по неделям
   и собственный кэш. Держать это в общем файле значило бы мешать
   две разные модели данных в одном состоянии.

   Всё, что можно посчитать на сервере, считается на сервере:
   отсюда уходят запросы и приходит готовая неделя с номерами пар,
   чётностью, окнами и подписями. Клиент занят показом.
   ═══════════════════════════════════════════════════════════════ */
"use strict";

/*
  Список групп из ruz.fa.ru записан не всегда полными именами.
  Пара общая на «БАиА25-1, 2, 3, 4» — с указанным полностью только
  первое, остальные — просто номера, тот же общий буквенный код
  подразумевается по умолчанию. Без развёртки эти голые номера ушли
  бы в форму задания как отдельные «группы» и не нашлись бы ни под
  каким именем — ровно то, что показывал баг: «БАиА25-1,2,3,4» после
  запятой распадалось на несуществующие группы «2», «3», «4».
*/
function expandGroupNames(text) {
  const tokens = (text || "").split(",").map(t => t.trim()).filter(Boolean);
  const result = [];
  let prefix = "";
  for (const token of tokens) {
    if (/^\d+$/.test(token)) {
      if (prefix) result.push(prefix + token);
      continue;
    }
    const match = token.match(/^(.*?)(\d+)$/);
    if (match) prefix = match[1];
    result.push(token);
  }
  return [...new Set(result)];
}

const Schedule = {

  /* ── Состояние ───────────────────────────────────────────── */

  targets: [],          // избранные расписания
  active: null,         // текущая цель: "group:12345"
  weekStart: null,      // понедельник открытой недели, Date
  selectedDay: null,    // "2026-09-07"
  week: null,           // ответ сервера по открытой неделе
  exams: [],
  limit: 8,

  // Недели складываются в память по ключу «цель + понедельник».
  // Листание вперёд-назад — самое частое действие на этом экране,
  // и ходить за уже показанной неделей второй раз незачем
  cache: new Map(),

  _searchSeq: 0,        // номер запроса поиска: ответы приходят вразнобой
  _tickTimer: null,

  /* ── Служебное ───────────────────────────────────────────── */

  key(target, monday) { return target + "@" + iso(monday); },

  mondayOf(anchor) {
    const d = new Date(anchor);
    d.setHours(0, 0, 0, 0);
    d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
    return d;
  },

  shiftWeek(days) {
    const d = new Date(this.weekStart);
    d.setDate(d.getDate() + days);
    return d;
  },

  /* ── Запуск ──────────────────────────────────────────────── */

  async init() {
    // Обработчики вешаются один раз: экран перезагружается при
    // смене группы, а второй набор слушателей на тех же кнопках
    // означал бы два запроса на каждое нажатие
    if (!this._bound) { this.bind(); this._bound = true; }
    await this.loadTargets();
    if (!this.active) { this.renderEmpty(); return; }
    await this.open(new Date());
  },

  bind() {
    on(el("targetAdd"), "click", () => this.openFinder());

    on(el("targetStrip"), "click", event => {
      const drop = event.target.closest("[data-drop]");
      if (drop) { event.stopPropagation(); this.drop(Number(drop.dataset.drop)); return; }
      const chip = event.target.closest("[data-target]");
      if (chip) this.select(chip.dataset.target);
    });

    on(el("weekPrev"), "click", () => this.open(this.shiftWeek(-7)));
    on(el("weekNext"), "click", () => this.open(this.shiftWeek(7)));
    on(el("weekToday"), "click", () => this.open(new Date()));
    on(el("examsAll"), "click", () => this.openExams());

    on(el("daysStrip"), "click", event => {
      const day = event.target.closest("[data-day]");
      if (!day) return;
      this.selectedDay = day.dataset.day;
      this.renderDays();
      this.renderLessons();
    });

    on(el("lessonList"), "click", event => {
      const card = event.target.closest("[data-slot]");
      if (card) this.openLesson(Number(card.dataset.slot));
    });

    on(el("btnOverlap"), "click", () => this.openOverlap());
    on(el("btnDayIcs"), "click", () => this.exportDay());

    // Вкладки «Неделя» и «Сессия». Прокрутка пальцем остаётся,
    // но состояние всегда видно подписью, а не точкой
    const track = el("deckTrack");
    document.querySelectorAll(".deck__tab").forEach(tab =>
      on(tab, "click", () => {
        if (!track) return;
        track.scrollTo({ left: track.clientWidth * Number(tab.dataset.slide),
                         behavior: "smooth" });
        this.markTab(Number(tab.dataset.slide));
      }));

    if (track) {
      let raf = 0;
      track.addEventListener("scroll", () => {
        cancelAnimationFrame(raf);
        raf = requestAnimationFrame(() =>
          this.markTab(Math.round(track.scrollLeft / (track.clientWidth || 1))));
      }, { passive: true });
    }

    this.bindSwipe();
  },

  /*
    Листание недель пальцем по ленте занятий.

    Горизонтальное движение перехватывается только когда оно
    отчётливо горизонтальное: иначе прокрутка списка вниз
    случайно переключала бы неделю.
  */
  bindSwipe() {
    const area = el("scr-schedule");
    if (!area) return;
    let x0 = 0, y0 = 0, tracking = false;

    area.addEventListener("touchstart", e => {
      if (e.touches.length !== 1 || e.target.closest(".deck, .targets")) return;
      x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; tracking = true;
    }, { passive: true });

    area.addEventListener("touchend", e => {
      if (!tracking) return;
      tracking = false;
      const touch = e.changedTouches[0];
      const dx = touch.clientX - x0, dy = touch.clientY - y0;
      if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.8) return;
      this.open(this.shiftWeek(dx < 0 ? 7 : -7));
    }, { passive: true });
  },

  markTab(index) {
    document.querySelectorAll(".deck__tab").forEach((tab, position) => {
      const active = position === index;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
  },

  /* ── Цели ────────────────────────────────────────────────── */

  async loadTargets() {
    try {
      const data = await api("/api/v2/schedule/watches");
      this.targets = data.items || [];
      this.limit = data.limit || 8;
    } catch {
      this.targets = [];
    }
    const primary = this.targets.find(t => t.is_primary) || this.targets[0];
    const saved = Store.get("target", "");
    const known = this.targets.some(t => this.id(t) === saved);
    this.active = known ? saved : (primary ? this.id(primary) : null);
    this.renderTargets();
  },

  id(watch) { return `${watch.kind}:${watch.ruz_id}`; },

  renderTargets() {
    const box = el("targetStrip");
    if (!box) return;
    box.innerHTML = this.targets.map(watch => {
      const target = this.id(watch);
      const active = target === this.active;
      return `<button class="tchip${active ? " is-active" : ""}" data-target="${esc(target)}">
        ${watch.kind === "teacher" ? ICONS.person : ICONS.people}
        <span>${esc(watch.title)}</span>
        <span class="tchip__drop" data-drop="${watch.id}" role="button"
              aria-label="Убрать ${esc(watch.title)}">${ICONS.cross}</span>
      </button>`;
    }).join("");
    el("targetAdd").classList.toggle("hidden", this.targets.length >= this.limit);
    // Сравнивать есть что только при двух и более расписаниях
    el("btnOverlap").classList.toggle("hidden", this.targets.length < 2);
  },

  async select(target) {
    if (target === this.active) return;
    this.active = target;
    Store.set("target", target);
    this.renderTargets();
    await this.open(this.weekStart || new Date());
    this.makePrimary(target);
  },

  /*
    Выбранное расписание становится основным — и заодно отвечает
    на вопрос, в какой группе человек учится. Пароль группы
    обучающемуся больше не выдают, и это единственный способ
    показать ему задания именно его группы.

    Запрос уходит после отрисовки, а не до: переключение чипса
    должно быть мгновенным, а привязка группы — дело фоновое.
  */
  async makePrimary(target) {
    const watch = this.targets.find(t => this.id(t) === target);
    if (!watch || watch.is_primary) return;
    try {
      await api(`/api/v2/schedule/watches/${watch.id}/primary`, { method: "POST" });
    } catch { return; }

    this.targets.forEach(t => { t.is_primary = (t.id === watch.id); });
    if (watch.kind === "group") await this.refreshIdentity();
  },

  /*
    Перечитывает карточку пользователя после смены основной группы.

    Сервер мог связать учётную запись с нашей группой — тогда у
    человека появились задания и материалы, которых минуту назад
    не было. Заметить это может только он сам, поэтому список
    заданий перезагружается сразу, а не до следующего запуска.
  */
  async refreshIdentity() {
    let me;
    try { me = await api("/api/v2/auth/me"); } catch { return; }

    const changed = (Auth.user || {}).group_id !== me.group_id;
    Store.set("user", me);
    if (!changed) return;

    renderProfile();
    if (!me.group_id) return;
    if (typeof applyNoGroupMode === "function") applyNoGroupMode();
    if (typeof loadTasks === "function") {
      await loadTasks();
      this.renderLessons();
    }
    if (typeof loadMaterials === "function") loadMaterials();
  },

  async add(item) {
    try {
      const watch = await api("/api/v2/schedule/watches", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          kind: item.kind, ruz_id: item.ruz_id,
          title: item.title, subtitle: item.subtitle || "",
        }),
      });
      if (!this.targets.some(t => t.id === watch.id)) this.targets.push(watch);
      Sheet.close();
      await this.select(this.id(watch));
      // Первая добавленная цель уже основная — сервер сделал её
      // такой сам, и select не станет ничего переключать. Но
      // группа при этом определилась, и это надо подхватить
      if (watch.is_primary) await this.refreshIdentity();
      toast(`${watch.title} — расписание добавлено`, "ok");
    } catch (e) { toast(e.message, "danger"); }
  },

  async drop(watchId) {
    const watch = this.targets.find(t => t.id === watchId);
    if (!watch) return;
    if (!confirm(`Убрать расписание «${watch.title}» из списка?`)) return;
    try {
      await api(`/api/v2/schedule/watches/${watchId}`, { method: "DELETE" });
    } catch (e) { toast(e.message, "danger"); return; }

    this.targets = this.targets.filter(t => t.id !== watchId);
    if (this.active === this.id(watch)) {
      this.active = this.targets.length ? this.id(this.targets[0]) : null;
      Store.set("target", this.active || "");
    }
    this.renderTargets();
    if (this.active) await this.open(this.weekStart || new Date());
    else this.renderEmpty();
  },

  /* ── Поиск ───────────────────────────────────────────────── */

  openFinder() {
    Sheet.open("Добавить расписание", `
      <div class="finder__row">
        <input class="input" id="finderInput" placeholder="Например, БАиА25-1 или Иванов"
               autocomplete="off" autocapitalize="off" spellcheck="false">
      </div>
      <div class="finder__hint" id="finderHint">
        Введите минимум три символа — название группы или фамилию преподавателя.
      </div>
      <div id="finderResults"></div>`);

    const input = el("finderInput");
    setTimeout(() => input && input.focus(), 120);

    let timer = 0;
    on(input, "input", () => {
      clearTimeout(timer);
      const term = input.value.trim();
      if (term.length < 3) {
        el("finderHint").textContent =
          "Введите минимум три символа — название группы или фамилию преподавателя.";
        el("finderResults").innerHTML = "";
        return;
      }
      el("finderHint").textContent = "Ищу подходящие варианты…";
      // Пауза перед запросом: без неё каждая набранная буква
      // уходила бы в университетскую систему отдельным обращением
      timer = setTimeout(() => this.search(term), 250);
    });

    on(el("finderResults"), "click", event => {
      const row = event.target.closest("[data-add]");
      if (row) this.add(JSON.parse(row.dataset.add));
    });
  },

  async search(term) {
    const seq = ++this._searchSeq;
    let items = [];
    try {
      const data = await api(`/api/v2/schedule/search?q=${encodeURIComponent(term)}`);
      items = data.items || [];
    } catch (e) {
      if (seq !== this._searchSeq) return;
      el("finderHint").textContent = e.message;
      el("finderResults").innerHTML = "";
      return;
    }
    // Ответ на устаревший запрос приходит позже свежего и затирает
    // его результат — самая заметная ошибка живого поиска
    if (seq !== this._searchSeq) return;

    if (!items.length) {
      el("finderHint").textContent = "Совпадений пока нет.";
      el("finderResults").innerHTML = "";
      return;
    }
    el("finderHint").textContent = `Найдено: ${items.length}`;
    const added = new Set(this.targets.map(t => this.id(t)));
    el("finderResults").innerHTML = items.map(item => {
      const already = added.has(item.target);
      const payload = esc(JSON.stringify({
        kind: item.kind, ruz_id: item.ruz_id,
        title: item.title, subtitle: item.subtitle,
      }));
      return `<button class="found${already ? " is-added" : ""}" data-add="${payload}">
        <span class="found__icon">${item.kind === "teacher" ? ICONS.person : ICONS.people}</span>
        <span class="found__text">
          <span class="found__title">${esc(item.title)}</span>
          <span class="found__sub">${esc(item.subtitle
            || (item.kind === "teacher" ? "Преподаватель" : "Учебная группа"))}</span>
        </span>
        ${already ? '<span class="chip">уже в списке</span>' : ""}
      </button>`;
    }).join("");
  },

  /* ── Неделя ──────────────────────────────────────────────── */

  async open(anchor) {
    if (!this.active) { this.renderEmpty(); return; }

    const monday = this.mondayOf(anchor);
    this.weekStart = monday;

    const sunday = new Date(monday); sunday.setDate(sunday.getDate() + 6);
    const today = new Date();
    const inside = today >= monday && today <= sunday;
    this.selectedDay = inside ? iso(today) : iso(monday);

    const cached = this.cache.get(this.key(this.active, monday));
    if (cached) {
      this.week = cached;
      this.renderAll();
    } else {
      this.renderDeck();
      el("lessonList").innerHTML = skeleton(3).replace(/skeleton--task/g, "skeleton--slot");
      el("daysStrip").innerHTML = "";
      await this.fetchWeek(monday, true);
    }

    this.loadExams();
    this.prefetch();
  },

  async fetchWeek(monday, show) {
    const target = this.active;
    try {
      const data = await api(
        `/api/v2/schedule/week?target=${encodeURIComponent(target)}&start=${iso(monday)}`);
      this.cache.set(this.key(target, monday), data);
      // Пока шёл запрос, человек мог переключить цель или неделю
      if (!show || target !== this.active || iso(monday) !== iso(this.weekStart)) return;
      this.week = data;
      this.renderAll();
    } catch (e) {
      if (!show) return;
      this.week = null;
      this.renderDeck();
      el("daysStrip").innerHTML = "";
      el("lessonList").innerHTML = emptyState(EMPTY_ICONS.calendar,
        "Расписание недоступно", e.message);
    }
  },

  /*
    Соседние недели подгружаются заранее, пока человек смотрит
    текущую: листание должно быть мгновенным, а не начинаться
    с пустого экрана и ожидания.
  */
  prefetch() {
    [-7, 7].forEach(shift => {
      const monday = this.shiftWeek(shift);
      if (this.cache.has(this.key(this.active, monday))) return;
      setTimeout(() => this.fetchWeek(monday, false), 300);
    });
  },

  async loadExams() {
    const target = this.active;
    try {
      const data = await api(`/api/v2/schedule/exams?target=${encodeURIComponent(target)}`);
      if (target !== this.active) return;
      this.exams = data.items || [];
    } catch { this.exams = []; }
    this.renderExams();
  },

  /* ── Отрисовка ───────────────────────────────────────────── */

  renderAll() {
    this.renderDeck();
    this.renderDays();
    this.renderLessons();
    this.renderNow();
  },

  renderEmpty() {
    el("targetStrip").innerHTML = "";
    el("daysStrip").innerHTML = "";
    el("nowBar").classList.add("hidden");
    el("weekMonth").textContent = "Расписание";
    el("weekLabel").textContent = "Ничего не выбрано";
    // Кнопка «+» стоит отдельно над лентой и не закреплена — при
    // небольшой прокрутке вниз (обычное дело на телефоне) она уходит
    // за край экрана, а подсказка «нажмите +» без самой кнопки в поле
    // зрения выглядит так, будто кнопки вовсе нет. Продублировал
    // действие прямо в пустом экране, чтобы найти расписание можно
    // было, не прокручивая обратно наверх
    el("lessonList").innerHTML = emptyState(EMPTY_ICONS.calendar,
      "Расписание не выбрано",
      "Найдите свою группу или преподавателя — расписание появится здесь.")
      + `<div style="text-align:center;margin-top:14px">
           <button class="btn" id="emptyFindTarget">+ Найти расписание</button>
         </div>`;
    on(el("emptyFindTarget"), "click", () => this.openFinder());
  },

  renderDeck() {
    const week = this.week;
    el("weekMonth").textContent = week ? week.month : "—";
    el("weekLabel").textContent = week
      ? `${week.parity_title} · ${week.range_title}`
      : "Загружаю…";

    // Возврат к текущей неделе показывается, только когда от него
    // есть польза, и стоит в ряду действий под лентой дней —
    // поверх карточки он налезал на подпись
    const current = iso(this.mondayOf(new Date()));
    el("weekToday").classList.toggle("hidden",
      !this.weekStart || iso(this.weekStart) === current);
  },

  renderExams() {
    const box = el("examSummary");
    if (!box) return;
    const next = this.exams[0];

    // Счётчик на вкладке: пустую сессию открывать незачем,
    // а непустую человек должен заметить не листая
    const tab = document.querySelectorAll(".deck__tab")[1];
    if (tab) tab.textContent = this.exams.length
      ? `Сессия · ${this.exams.length}` : "Сессия";

    if (!next) {
      box.innerHTML = `
        <span class="deck__exam-icon">${ICONS.cap}</span>
        <span class="deck__exam-text">
          <span class="deck__exam-title">Ближайших экзаменов нет</span>
          <span class="deck__exam-sub">Сессия появится здесь после публикации</span>
        </span>`;
      el("examsAll").classList.add("hidden");
      return;
    }
    el("examsAll").classList.remove("hidden");
    const left = next.days_left <= 0 ? "сегодня"
      : `через ${next.days_left} ${plural(next.days_left, "день", "дня", "дней")}`;
    box.innerHTML = `
      <span class="deck__exam-icon">${ICONS.cap}</span>
      <span class="deck__exam-text">
        <span class="deck__exam-title">${esc(next.subject)}</span>
        <span class="deck__exam-sub">${esc(next.kind)} · ${esc(next.date_title)},
          ${esc(next.start)} · ${left}</span>
      </span>`;
  },

  renderDays() {
    const week = this.week;
    if (!week) { el("daysStrip").innerHTML = ""; return; }
    const today = iso(new Date());

    el("daysStrip").innerHTML = week.days.map(day => `
      <button class="day${day.date === this.selectedDay ? " is-active" : ""}${
        day.date === today ? " is-today" : ""}" data-day="${day.date}">
        <div class="day__name">${esc(day.weekday_short)}</div>
        <div class="day__num">${day.day}</div>
        ${day.lessons.length ? '<div class="day__dot"></div>' : ""}
      </button>`).join("");
  },

  currentDay() {
    if (!this.week) return null;
    return this.week.days.find(d => d.date === this.selectedDay) || null;
  },

  renderLessons() {
    const day = this.currentDay();
    const box = el("lessonList");
    if (!day) { box.innerHTML = ""; return; }

    if (!day.lessons.length) {
      box.innerHTML = emptyState(EMPTY_ICONS.calendar, "На выбранный день нет пар.",
        day.weekday === "Воскресенье"
          ? "Выходной."
          : "Проверьте другой день недели или другую неделю.");
      return;
    }

    const isToday = day.date === iso(new Date());
    const now = new Date().toTimeString().slice(0, 5);
    const gaps = new Map(day.gaps.map(g => [g.after_end, g]));

    const parts = [];
    day.lessons.forEach((lesson, index) => {
      parts.push(this.slotCard(lesson, index, isToday, now));
      const gap = gaps.get(lesson.end);
      if (gap) parts.push(
        `<div class="gap"><span class="gap__text">Окно ${esc(gap.title)}</span></div>`);
    });
    box.innerHTML = parts.join("");
    animateIn(box);
  },

  slotCard(lesson, index, isToday, now) {
    const running = isToday && lesson.start <= now && now <= lesson.end;
    const past = isToday && lesson.end && lesson.end < now;

    const places = lesson.places.map(place => `
      <span class="slot__place">
        <span class="slot__pin">${ICONS.pin}</span>
        <span>
          ${place.room ? `<span class="slot__room">${esc(place.room)}</span>` : ""}
          ${place.teacher ? `<span class="slot__who"> · ${esc(place.teacher)}</span>` : ""}
        </span>
      </span>`).join("");

    // Задание к этому предмету — то, чего нет ни в одном расписании
    // университета: связь пары с тем, что к ней нужно сделать
    const task = this.taskFor(lesson);

    return `<article class="slot${running ? " slot--now" : ""}${past ? " slot--past" : ""}${
      lesson.is_exam ? " slot--exam" : ""}" data-slot="${index}">
      <span class="slot__icon">${ICONS.subject[lesson.icon] || ICONS.subject.book}</span>
      <div class="slot__body">
        <div class="slot__title">${esc(lesson.subject)}</div>
        <div class="slot__time"><b>${esc(lesson.start)} — ${esc(lesson.end)}</b>${
          lesson.kind ? " · " + esc(lesson.kind) : ""}</div>
        ${places ? `<div class="slot__places">${places}</div>` : ""}
        ${task ? `<span class="slot__tag">${ICONS.clock} ${esc(task.label)}</span>` : ""}
      </div>
      ${lesson.number ? `<span class="slot__num">${lesson.number}</span>` : ""}
    </article>`;
  },

  /*
    Сопоставление пары с домашним заданием.

    Точного справочника дисциплин нет: задание заводит староста
    и называет предмет так, как его называют в группе. Поэтому
    сравниваются первые слова названия — этого хватает, чтобы
    «Математический анализ» нашёл «Матанализ. Задачи 3.4–3.12»,
    и не хватает, чтобы связать два разных предмета.
  */
  taskFor(lesson) {
    if (typeof State === "undefined" || !State.tasks || !State.tasks.length) return null;
    const subject = (lesson.subject || "").toLowerCase();
    if (subject.length < 4) return null;

    const stem = subject.split(/[\s,.(]/).filter(w => w.length > 3)[0];
    if (!stem) return null;

    const match = State.tasks.find(task => {
      if (task.is_completed_by_me) return null;
      const name = (task.subject_name || "").toLowerCase();
      const days = daysUntil(parseDate(task.due_date));
      return name.includes(stem) && days !== null && days >= 0 && days <= 7;
    });
    if (!match) return null;

    const days = daysUntil(parseDate(match.due_date));
    const label = days === 0 ? "Задание на сегодня"
                : days === 1 ? "Задание на завтра"
                : `Задание через ${days} ${plural(days, "день", "дня", "дней")}`;
    return { task: match, label };
  },

  /*
    Полоса «сейчас».

    Обновляется раз в минуту, а не по таймеру в секундах: точность
    до минуты здесь достаточна, а частый пересчёт на телефоне
    в кармане расходует заряд впустую.
  */
  renderNow() {
    clearInterval(this._tickTimer);
    const bar = el("nowBar");
    const week = this.week;
    if (!bar || !week) return;

    const today = week.days.find(d => d.date === iso(new Date()));
    if (!today || !today.lessons.length) { bar.classList.add("hidden"); return; }

    const paint = () => {
      const now = new Date().toTimeString().slice(0, 5);
      const current = today.lessons.find(l => l.start <= now && now <= l.end);
      const next = today.lessons.find(l => l.start > now);

      if (current) {
        const left = minutesBetween(now, current.end);
        const total = minutesBetween(current.start, current.end) || 1;
        bar.innerHTML = `
          <div class="nowbar__head">
            <span>Идёт: ${esc(current.subject)}</span>
            <span class="nowbar__left">осталось ${humanMinutes(left)}</span>
          </div>
          <div class="nowbar__sub">${esc(placeLine(current))}</div>
          <div class="nowbar__track">
            <div class="nowbar__fill" style="width:${
              Math.min(100, Math.round((total - left) * 100 / total))}%"></div>
          </div>`;
        bar.classList.remove("hidden");
      } else if (next) {
        bar.innerHTML = `
          <div class="nowbar__head">
            <span>Следующая: ${esc(next.subject)}</span>
            <span class="nowbar__left">через ${humanMinutes(minutesBetween(now, next.start))}</span>
          </div>
          <div class="nowbar__sub">${esc(next.start)} · ${esc(placeLine(next))}</div>`;
        bar.classList.remove("hidden");
      } else {
        bar.innerHTML = `<div class="nowbar__head"><span>На сегодня пары закончились</span></div>`;
        bar.classList.remove("hidden");
      }
    };

    paint();
    this._tickTimer = setInterval(paint, 60000);
  },

  /* ── Панели ──────────────────────────────────────────────── */

  openLesson(index) {
    const day = this.currentDay();
    const lesson = day && day.lessons[index];
    if (!lesson) return;
    this.openLessonSheet(day, lesson);
  },

  /*
    Карточка пары по самой паре, а не по её номеру в текущем дне.

    Раньше это было частью openLesson(index) и работало только
    для списка на вкладке «Расписание» — тот всегда смотрит
    на this.currentDay(). Превью на главном экране (app.js,
    renderTodayLessons) держит свои три пары отдельно, и они не
    обязаны совпадать с открытым в Schedule днём: например, если
    человек до этого листал расписание на другую неделю. Поэтому
    там нужна версия, принимающая день и пару напрямую.
  */
  openLessonSheet(day, lesson) {
    const places = lesson.places.map(place => `
      <div class="list__item"><span class="list__text">
        <span class="list__label">${esc(place.room || "Аудитория не указана")}</span>
        <span class="list__value">${esc(place.teacher || "Преподаватель не указан")}${
          place.group ? " · " + esc(place.group) : ""}</span>
      </span></div>`).join("");

    const task = this.taskFor(lesson);
    // Заводить задания может староста и выше — тот же порог,
    // что у кнопки «+» на вкладке «Задания» (см. app.js, fabAdd)
    const canAddTask = typeof Auth !== "undefined" && Auth.level >= 20;

    Sheet.open(lesson.subject, `
      <div class="stack">
        <div>
          <span class="chip chip--accent">${esc(lesson.kind || "Занятие")}</span>
          ${lesson.number ? `<span class="chip">${lesson.number}-я пара</span>` : ""}
          ${lesson.is_exam ? '<span class="chip chip--warn">сессия</span>' : ""}
        </div>
        <div class="list">
          <div class="list__item"><span class="list__text">
            <span class="list__value">Время</span>
            <span class="list__label">${esc(lesson.start)} — ${esc(lesson.end)}</span>
          </span></div>
          ${places}
        </div>
        ${lesson.note ? `<div class="card" style="padding:14px">${esc(lesson.note)}</div>` : ""}
        ${task ? `<div class="card" style="padding:14px">
           <div class="section__title" style="margin-bottom:6px">${esc(task.label)}</div>
           <div class="small">${esc(task.task.title)}</div></div>` : ""}
      </div>`,
      `${canAddTask ? '<button class="btn" id="lessonAddTask">Добавить ДЗ к этой паре</button>' : ""}
       <button class="btn btn--ghost" id="lessonIcs">Добавить в календарь телефона</button>`);

    on(el("lessonIcs"), "click", () => downloadLessonIcs(lesson));
    if (canAddTask) on(el("lessonAddTask"), "click", () => this.addTaskForLesson(day, lesson));
  },

  /*
    «Добавить ДЗ к этой паре» — открывает общую форму задания
    (app.js, openAddTask), но с предзаполнением по данным пары:

      • предмет — название из расписания;
      • срок — тот же день недели через неделю, а не общее «+7 дней»
        от сегодня: для еженедельного занятия это и есть дата
        следующего такого же семинара;
      • группы — своя группа у старосты; у преподавателя, если пара
        общая на несколько групп, собираются все из lesson.places.

    Привязка обратно (от задания к паре) остаётся приблизительной —
    по совпадению начала названия предмета, см. taskFor. Точной
    связи в базе нет и после этого не появляется: задание остаётся
    отдельной записью, просто разумно предзаполненной.
  */
  addTaskForLesson(day, lesson) {
    const due = new Date(day.date + "T00:00:00");
    due.setDate(due.getDate() + 7);

    /*
      place.group — не название учебной группы, а внутренний код
      потока/подгруппы в ruz.fa.ru (вроде «006116_2 Иностранный
      язык (КАЯиПК)-2») — под таким именем группы в базе никогда
      не будет, форма отказывала с «Группа не найдена». Настоящие
      названия групп, когда пара общая на несколько (частый случай
      для иностранного языка — поток собран из разных направлений),
      лежат в lesson.note: то же самое поле уже показано человеку
      отдельной карточкой в этом же экране (openLessonSheet), так
      что расхождение было бы заметно сразу.
    */
    const expanded = expandGroupNames(lesson.note);
    const groupName = expanded.length ? expanded.join(", ")
      : ((Auth.user || {}).group_name || "");

    if (typeof openAddTask === "function") {
      openAddTask({ subject: lesson.subject, dueDate: iso(due), groupName });
    }
  },

  /*
    Совмещённый день.

    Появляется, только когда целей больше одной: сравнивать группу
    саму с собой незачем, а кнопка, которая ничего не делает, хуже
    отсутствующей. Нужно старосте, который ищет общее окно двух
    групп, и преподавателю, сверяющему свои пары с занятиями курса.
  */
  async openOverlap() {
    const targets = this.targets.slice(0, 3).map(t => this.id(t));
    if (targets.length < 2) return;

    Sheet.open("Совмещённый день", '<div class="skeleton skeleton--slot"></div>');
    let data;
    try {
      data = await api(`/api/v2/schedule/overlap?targets=${
        encodeURIComponent(targets.join(","))}&day=${this.selectedDay}`);
    } catch (e) {
      el("sheetBody").innerHTML = emptyState(EMPTY_ICONS.calendar,
        "Не удалось сравнить", e.message);
      return;
    }

    const names = new Map(this.targets.map(t => [this.id(t), t.title]));
    const columns = data.columns.map(column => `
      <div class="overlap__col">
        <div class="overlap__head">${esc(names.get(column.target) || column.target)}</div>
        ${column.lessons.length ? column.lessons.map(lesson => `
          <div class="overlap__row">
            <b>${esc(lesson.start)}</b> ${esc(lesson.subject)}<br>
            <span>${esc(placeLine(lesson))}</span>
          </div>`).join("") : '<div class="overlap__row"><span>Пар нет</span></div>'}
      </div>`).join("");

    const free = data.free_slots.length
      ? `<div class="card" style="padding:12px;margin-top:12px">
           <div class="section__title" style="margin-bottom:4px">Свободны у всех</div>
           <div class="small muted">${data.free_slots.map(n => n + "-я").join(", ")} пара</div>
         </div>`
      : `<div class="card" style="padding:12px;margin-top:12px">
           <div class="small muted">Общего свободного времени в этот день нет.</div>
         </div>`;

    el("sheetBody").innerHTML = `<div class="overlap">${columns}</div>${free}`;
  },

  /*
    Весь выбранный день одним файлом календаря.

    Пара за парой добавлять в календарь никто не станет — а день
    целиком переносится одним нажатием и дальше живёт в телефоне
    вместе с остальными делами.
  */
  exportDay() {
    const day = this.currentDay();
    if (!day || !day.lessons.length) {
      toast("В этот день нет пар", "danger");
      return;
    }
    downloadIcs(day.lessons, `schedule-${day.date}.ics`);
    toast("Файл календаря готов", "ok");
  },

  openExams() {
    if (!this.exams.length) return;
    const rows = this.exams.map(item => `
      <div class="list__item"><span class="list__text">
        <span class="list__label">${esc(item.subject)}</span>
        <span class="list__value">${esc(item.kind)} · ${esc(item.date_title)},
          ${esc(item.start)}${item.places[0] && item.places[0].room
            ? " · " + esc(item.places[0].room) : ""}</span>
      </span>
      <span class="chip${item.days_left <= 3 ? " chip--danger"
                        : item.days_left <= 10 ? " chip--warn" : ""}">${
        item.days_left <= 0 ? "сегодня" : item.days_left + " дн."}</span>
      </div>`).join("");

    Sheet.open("Сессия", `<div class="list">${rows}</div>`);
  },
};

/* ── Мелочи, нужные экрану ─────────────────────────────────── */

const iso = d => {
  const copy = new Date(d);
  copy.setMinutes(copy.getMinutes() - copy.getTimezoneOffset());
  return copy.toISOString().slice(0, 10);
};

const minutesBetween = (from, to) => {
  const [h1, m1] = from.split(":").map(Number);
  const [h2, m2] = to.split(":").map(Number);
  return (h2 * 60 + m2) - (h1 * 60 + m1);
};

function humanMinutes(total) {
  const hours = Math.floor(Math.max(0, total) / 60);
  const rest = Math.max(0, total) % 60;
  if (hours && rest) return `${hours} ч ${rest} мин`;
  if (hours) return `${hours} ч`;
  return `${rest} мин`;
}

function placeLine(lesson) {
  const first = (lesson.places || [])[0] || {};
  return [first.room, first.teacher].filter(Boolean).join(" · ") || "Место не указано";
}

/*
  Выгрузка занятий в календарь телефона.

  Файл собирается на месте, а не запрашивается у сервера: занятия
  уже целиком на руках, и лишний поход по сети ради двадцати строк
  текста ничего не даёт.

  Перевод строки в файле календаря — CRLF, и это не придирка:
  часть почтовых клиентов и календарей отказывается разбирать файл
  с одиночным \n.
*/
function downloadIcs(lessons, filename) {
  const stamp = (date, time) =>
    date.replace(/-/g, "") + "T" + time.replace(":", "") + "00";
  // Точка с запятой, запятая и обратный слэш в тексте события
  // экранируются — иначе календарь примет их за разделители полей
  const safe = text => String(text || "").replace(/([,;\\])/g, "\\$1");

  const events = lessons.flatMap(lesson => [
    "BEGIN:VEVENT",
    `UID:${lesson.date}-${lesson.start}-fa@ruz.fa.ru`,
    `DTSTART;TZID=Europe/Moscow:${stamp(lesson.date, lesson.start)}`,
    `DTEND;TZID=Europe/Moscow:${stamp(lesson.date, lesson.end || lesson.start)}`,
    `SUMMARY:${safe(lesson.subject)}`,
    `LOCATION:${safe(placeLine(lesson))}`,
    `DESCRIPTION:${safe(lesson.kind || "Занятие")}`,
    "END:VEVENT",
  ]);

  const body = [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ФА Студент//RU",
    ...events, "END:VCALENDAR",
  ].join("\r\n");

  const blob = new Blob([body], { type: "text/calendar;charset=utf-8" });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename || "schedule.ics";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

const downloadLessonIcs = lesson => downloadIcs([lesson], "lesson.ics");

/* ── Иконки ────────────────────────────────────────────────── */

const S = 'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"';

const ICONS = {
  person: `<svg class="tchip__kind" viewBox="0 0 24 24" ${S}><circle cx="12" cy="8" r="4"/><path d="M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1"/></svg>`,
  people: `<svg class="tchip__kind" viewBox="0 0 24 24" ${S}><circle cx="9" cy="8" r="3.5"/><path d="M2 20v-1a5 5 0 0 1 5-5h4a5 5 0 0 1 5 5v1"/><path d="M17 5.2a3.5 3.5 0 0 1 0 6.6M18 14h1a4 4 0 0 1 4 4v2"/></svg>`,
  cross:  `<svg viewBox="0 0 24 24" ${S} stroke-width="3"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`,
  pin:    `<svg viewBox="0 0 24 24" ${S}><path d="M12 21s7-6.2 7-11a7 7 0 1 0-14 0c0 4.8 7 11 7 11z"/><circle cx="12" cy="10" r="2.5"/></svg>`,
  clock:  `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="9"/><polyline points="12 7 12 12 15 14"/></svg>`,
  cap:    `<svg viewBox="0 0 24 24" ${S}><path d="M22 9 12 4 2 9l10 5 10-5z"/><path d="M6 11.5V16c0 1.7 2.7 3 6 3s6-1.3 6-3v-4.5"/></svg>`,

  // Иконку выбирает сервер по названию предмета: правило одно
  // и на боты, и на приложение
  subject: {
    military: `<svg viewBox="0 0 24 24" ${S}><path d="M12 3 4 6v5c0 5 3.4 8.6 8 10 4.6-1.4 8-5 8-10V6z"/><path d="M9 12l2 2 4-4"/></svg>`,
    sport:    `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="9"/><path d="M12 3c2.5 3 2.5 15 0 18M3.5 9h17M3.5 15h17"/></svg>`,
    language: `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.7 2.5 15.3 0 18-2.5-2.7-2.5-15.3 0-18z"/></svg>`,
    code:     `<svg viewBox="0 0 24 24" ${S}><polyline points="9 8 5 12 9 16"/><polyline points="15 8 19 12 15 16"/></svg>`,
    math:     `<svg viewBox="0 0 24 24" ${S}><path d="M5 6h6M8 3v6M4 16h6M14 5.5h6M14 15h6M14 19h6"/><path d="M15 8.5l4 4M19 8.5l-4 4"/></svg>`,
    money:    `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="9"/><path d="M14.5 9a3 3 0 0 0-5 2.2c0 2.6 5 1.6 5 4.1A3 3 0 0 1 9.4 17"/><path d="M12 6.5v11"/></svg>`,
    law:      `<svg viewBox="0 0 24 24" ${S}><path d="M12 3v18M5 7h14M7 7l-3 6h6zM17 7l-3 6h6zM8 21h8"/></svg>`,
    chart:    `<svg viewBox="0 0 24 24" ${S}><path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/></svg>`,
    globe:    `<svg viewBox="0 0 24 24" ${S}><circle cx="12" cy="12" r="9"/><path d="M3.5 9h17M3.5 15h17M12 3c-3 3.6-3 14.4 0 18 3-3.6 3-14.4 0-18z"/></svg>`,
    flask:    `<svg viewBox="0 0 24 24" ${S}><path d="M10 3h4M11 3v6.5L5.5 18A2 2 0 0 0 7.2 21h9.6a2 2 0 0 0 1.7-3L13 9.5V3"/><path d="M8 15h8"/></svg>`,
    book:     `<svg viewBox="0 0 24 24" ${S}><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>`,
  },
};
