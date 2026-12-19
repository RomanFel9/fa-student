"""
Проверка доступности интерфейса по WCAG 2.1 AA.

Контраст считается формулой, а не оценивается на глаз: разница между
4.4:1 и 4.6:1 незаметна разработчику с хорошим зрением и решающая
для человека со слабым. Приложением пользуются на телефоне, в том
числе на ярком свету в коридоре, где реальный контраст ещё ниже
расчётного.

Проверяются оба состояния темы. Тёмная тема задана в CSS дважды —
в медиазапросе и в блоке ручного переключателя, — и однажды они уже
разъехались: правка попала только в один блок.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "ui" / "style.css").read_text(encoding="utf-8")
BODY = (ROOT / "ui" / "body.html").read_text(encoding="utf-8")


# ── Разбор палитры ────────────────────────────────────────────────

def variables(block: str) -> dict[str, str]:
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9A-Fa-f]{3,8})", block))


def light_palette() -> dict[str, str]:
    return variables(CSS[:CSS.index("prefers-color-scheme: dark")])


def media_dark_block() -> str:
    start = CSS.index("prefers-color-scheme: dark")
    return CSS[start:CSS.index(':root[data-theme="dark"]')]


def manual_dark_block() -> str:
    start = CSS.index(':root[data-theme="dark"]')
    return CSS[start:CSS.index("}", CSS.index("--shadow-lg", start))]


def dark_palette() -> dict[str, str]:
    palette = light_palette()
    palette.update(variables(manual_dark_block()))
    return palette


# ── Контраст по формуле WCAG ──────────────────────────────────────

def luminance(colour: str) -> float:
    value = colour.lstrip("#")
    if len(value) == 3:
        value = "".join(c * 2 for c in value)
    channels = [int(value[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
              for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(foreground: str, background: str) -> float:
    first, second = luminance(foreground), luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


# (описание, цвет, фон, требуемое отношение)
TEXT_PAIRS = [
    ("основной текст",        "ink",         "surface",   4.5),
    ("основной текст на фоне", "ink",        "bg",        4.5),
    ("второстепенный текст",  "ink-2",       "surface",   4.5),
    ("приглушённый текст",    "ink-3",       "surface",   4.5),
    ("текст на панели",       "ink",         "surface-2", 4.5),
    ("ссылки и активный пункт", "accent-text", "surface", 4.5),
    ("метка «выполнено»",     "ok",          "ok-bg",     4.5),
    ("метка «скоро»",         "warn",        "warn-bg",   4.5),
    ("метка «просрочено»",    "danger",      "danger-bg", 4.5),
]

# Контур элемента управления — норма ниже (WCAG 1.4.11)
COMPONENT_PAIRS = [
    ("граница поля ввода", "border-strong", "surface", 3.0),
]


class TestContrastLight:
    @pytest.mark.parametrize("name,fg,bg,need", TEXT_PAIRS)
    def test_text(self, name, fg, bg, need):
        palette = light_palette()
        ratio = contrast(palette[fg], palette[bg])
        assert ratio >= need, f"{name}: {ratio:.2f}:1 при норме {need}:1"

    @pytest.mark.parametrize("name,fg,bg,need", COMPONENT_PAIRS)
    def test_component_boundary(self, name, fg, bg, need):
        palette = light_palette()
        ratio = contrast(palette[fg], palette[bg])
        assert ratio >= need, f"{name}: {ratio:.2f}:1 при норме {need}:1"


class TestContrastDark:
    @pytest.mark.parametrize("name,fg,bg,need", TEXT_PAIRS)
    def test_text(self, name, fg, bg, need):
        palette = dark_palette()
        ratio = contrast(palette[fg], palette[bg])
        assert ratio >= need, f"{name}: {ratio:.2f}:1 при норме {need}:1"

    @pytest.mark.parametrize("name,fg,bg,need", COMPONENT_PAIRS)
    def test_component_boundary(self, name, fg, bg, need):
        palette = dark_palette()
        ratio = contrast(palette[fg], palette[bg])
        assert ratio >= need, f"{name}: {ratio:.2f}:1 при норме {need}:1"


class TestThemesStayInSync:
    def test_both_dark_definitions_declare_the_same_variables(self):
        """
        Тёмная тема описана дважды: в медиазапросе и в блоке ручного
        переключателя. Они уже расходились однажды — правка приглушённого
        цвета попала только в один блок, и половина пользователей
        осталась с нечитаемым текстом.
        """
        in_media = set(variables(media_dark_block()))
        in_manual = set(variables(manual_dark_block()))
        assert in_media == in_manual, (
            f"только в медиазапросе: {sorted(in_media - in_manual)}; "
            f"только в переключателе: {sorted(in_manual - in_media)}"
        )

    def test_values_match(self):
        media = variables(media_dark_block())
        manual = variables(manual_dark_block())
        differing = {k: (media[k], manual[k]) for k in media
                     if k in manual and media[k].upper() != manual[k].upper()}
        assert not differing, f"значения разошлись: {differing}"


class TestTouchTargets:
    def test_minimum_size_declared(self):
        """
        WCAG 2.5.5 — не меньше 44×44. Промах по мелкой кнопке мешает
        всем, кто нажимает на ходу, и особенно тем, у кого дрожат руки.
        """
        assert "min-width: 44px" in CSS
        assert "min-height: 44px" in CSS

    def test_completion_button_has_enlarged_area(self):
        """
        Отметка о выполнении — главное действие студента, а сама
        галочка всего 26 пикселей.
        """
        assert ".task__check::after" in CSS

    def test_navigation_items_tall_enough(self):
        block = CSS[CSS.index(".nav__item { min-height"):][:80]
        assert "44px" in block


class TestKeyboardAndScreenReader:
    def test_focus_visible_present(self):
        """Без видимого фокуса клавиатурой пользоваться невозможно."""
        assert ":focus-visible" in CSS
        assert "outline:" in CSS

    def test_icon_buttons_have_labels(self):
        """
        Кнопка с одной иконкой и без подписи читается экранной читалкой
        как «кнопка» — без указания, что она делает.

        Кнопка с видимым текстом рядом с иконкой в подписи не нуждается:
        текст и есть её имя. Первая версия этой проверки считала любую
        кнопку с <svg> безымянной и ругалась на исправные.
        """
        unlabelled = []
        for match in re.finditer(r"<button[^>]*>(.*?)</button>", BODY, re.S):
            opening = match.group(0).split(">", 1)[0]
            inner = match.group(1)
            visible_text = re.sub(r"<[^>]+>", "", inner).strip()
            if "<svg" in inner and not visible_text and "aria-label" not in opening:
                unlabelled.append(" ".join(opening.split())[:70])
        assert not unlabelled, f"кнопки без имени: {unlabelled}"

    def test_inputs_have_labels(self):
        """WCAG 3.3.2 — у каждого поля должна быть подпись."""
        for match in re.finditer(r'<input[^>]*id="(\w+)"[^>]*>', BODY):
            name, tag = match.group(1), match.group(0)
            before = BODY[:match.start()]
            # Поле, обёрнутое в <label>, подписано неявно — WCAG это засчитывает
            wrapped = before.rfind("<label") > before.rfind("</label>")
            has_label = (f'for="{name}"' in BODY
                         or "aria-label" in tag
                         or "placeholder" in tag
                         or wrapped)
            assert has_label, f"поле {name} без подписи"


class TestNoDeadControls:
    def test_no_control_the_server_ignores(self):
        """
        Галочка «войти с правами старосты» отправлялась на сервер,
        а сервер её игнорировал: права определяет введённый пароль.
        Элемент, который ничего не делает, вводит в заблуждение —
        и выглядит как способ получить чужие права.
        """
        app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        assert "loginAsEditor" not in BODY
        assert "as_editor" not in app_js


class TestBuiltFileIsCurrent:
    @pytest.mark.parametrize("fragment", [
        "--accent-text", "--border-strong", "min-height: 44px",
    ])
    def test_palette_reached_the_build(self, fragment):
        built = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        assert fragment in built, f"{fragment} нет в собранном index.html"
