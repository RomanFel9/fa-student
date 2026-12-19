/* ═══════════════════════════════════════════════════════════════
   Мини-приложение Telegram

   Отдельного приложения нет: внутри мессенджера открывается тот же
   сайт. Дублировать интерфейс значило бы чинить каждую ошибку
   дважды и однажды забыть.

   Этот слой делает из сайта приложение:
     — вход без пароля, по подписи Telegram;
     — цвета мессенджера вместо своих;
     — системная кнопка «назад» вместо нижней навигации на подэкранах;
     — отклик при нажатии.

   Вне Telegram модуль ничего не делает и не грузит: обычный
   посетитель сайта не должен платить лишним запросом за то,
   чем не пользуется.
   ═══════════════════════════════════════════════════════════════ */

const TG = {
  api: null,          // window.Telegram.WebApp, когда доступен
  active: false,
  _history: [],

  /** Открыто ли окно внутри Telegram. */
  detect() {
    // Telegram кладёт подписанные данные в хеш адреса. Проверять
    // по нему можно ещё до загрузки их скрипта — иначе пришлось бы
    // тянуть скрипт на каждый заход, чтобы выяснить, что он не нужен
    return location.hash.indexOf("tgWebApp") >= 0
        || Boolean(window.TelegramWebviewProxy)
        || Boolean(window.Telegram && window.Telegram.WebApp
                   && window.Telegram.WebApp.initData);
  },

  /** Подключает скрипт Telegram. Обещание, а не событие: дальше всё по порядку. */
  loadSdk() {
    if (window.Telegram && window.Telegram.WebApp) return Promise.resolve(true);
    return new Promise(resolve => {
      const script = document.createElement("script");
      script.src = "https://telegram.org/js/telegram-web-app.js";
      script.onload = () => resolve(Boolean(window.Telegram && window.Telegram.WebApp));
      // Без сети скрипт не придёт — приложение должно открыться
      // обычным сайтом, а не остаться на пустом экране
      script.onerror = () => resolve(false);
      document.head.appendChild(script);
    });
  },

  /**
   * Готовит приложение к работе внутри Telegram.
   * Возвращает true, если вход выполнен и показывать форму не нужно.
   */
  async init() {
    if (!this.detect()) return false;
    if (!(await this.loadSdk())) return false;

    this.api = window.Telegram.WebApp;
    this.active = true;
    document.documentElement.classList.add("in-telegram");

    try { this.api.ready(); this.api.expand(); } catch {}
    // Свернуть окно случайным движением вниз посреди списка заданий —
    // самая частая претензия к мини-приложениям
    try { this.api.disableVerticalSwipes(); } catch {}
    try { this.api.setHeaderColor("#07323E"); } catch {}

    this.applyTheme();
    try { this.api.onEvent("themeChanged", () => this.applyTheme()); } catch {}

    this.bindBackButton();
    this.bindHaptics();

    return await this.signIn();
  },

  /**
   * Тема мессенджера.
   *
   * У Telegram свои цвета фона, и на тёмной теме белое приложение
   * резало бы глаза. Берётся только светлость: фирменные цвета
   * университета остаются своими.
   */
  applyTheme() {
    const scheme = (this.api && this.api.colorScheme) || "light";
    document.documentElement.dataset.theme = scheme === "dark" ? "dark" : "light";
    const bg = this.api && this.api.themeParams && this.api.themeParams.bg_color;
    if (bg) document.documentElement.style.setProperty("--tg-bg", bg);
  },

  /**
   * Системная кнопка «назад».
   *
   * В мини-приложении своя кнопка возврата выглядит лишней: у окна
   * уже есть штатная, и пользователи жмут именно её.
   */
  bindBackButton() {
    if (!this.api || !this.api.BackButton) return;
    try {
      this.api.BackButton.onClick(() => {
        if (typeof Sheet !== "undefined" && Sheet.isOpen && Sheet.isOpen()) {
          Sheet.close();
          return;
        }
        const previous = this._history.pop() || "home";
        if (typeof goto === "function") goto(previous);
        this.syncBackButton("home");
      });
    } catch {}
  },

  /** Показывает или прячет кнопку возврата в зависимости от экрана. */
  syncBackButton(screen) {
    if (!this.api || !this.api.BackButton) return;
    try {
      if (screen === "home") this.api.BackButton.hide();
      else this.api.BackButton.show();
    } catch {}
  },

  /** Запоминает, откуда пришли, чтобы «назад» вело туда же. */
  remember(from, to) {
    if (from && from !== to) this._history.push(from);
    if (this._history.length > 20) this._history.shift();
    this.syncBackButton(to);
  },

  /** Короткий отклик при нажатии — как в родных приложениях. */
  bindHaptics() {
    if (!this.api || !this.api.HapticFeedback) return;
    document.body.addEventListener("click", event => {
      if (!event.target.closest(
        "button, .nav__item, .task, .filter, a, .slot, .day, .tchip, .found")) return;
      try { this.api.HapticFeedback.impactOccurred("light"); } catch {}
    }, { passive: true });
  },

  notifySuccess() {
    try { this.api.HapticFeedback.notificationOccurred("success"); } catch {}
  },

  notifyError() {
    try { this.api.HapticFeedback.notificationOccurred("error"); } catch {}
  },

  /**
   * Вход по подписи Telegram.
   *
   * Пароль не спрашивается: личность подтверждает мессенджер.
   * Но связь аккаунта с группой создаётся только в боте, поэтому
   * незнакомому пользователю показывается форма входа с пояснением,
   * а не глухая ошибка.
   */
  async signIn() {
    const initData = (this.api && this.api.initData) || "";
    if (!initData) return false;

    // Уже вошли раньше — второй раз незачем
    if (typeof Auth !== "undefined" && Auth.isIn) return true;

    try {
      const response = await fetch(API + "/api/v2/auth/telegram", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ init_data: initData }),
      });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        this.showLinkHint(detail.detail || "");
        return false;
      }
      Auth.save(await response.json());
      return true;
    } catch {
      // Нет сети — обычная форма входа, она работает и в самолёте
      return false;
    }
  },

  /** Подсказка на экране входа, когда аккаунт ещё не связан с группой. */
  showLinkHint(message) {
    const card = document.querySelector(".auth__card");
    if (!card || document.getElementById("tgHint")) return;
    const hint = document.createElement("div");
    hint.id = "tgHint";
    hint.className = "auth__note";
    hint.textContent = message
      || "Откройте бота, отправьте /start и введите пароль группы — "
       + "после этого мини-приложение будет открываться сразу.";
    card.insertBefore(hint, card.firstChild);
  },

  /** Закрыть окно мини-приложения — вместо кнопки «выйти». */
  close() {
    try { this.api.close(); } catch {}
  },
};
