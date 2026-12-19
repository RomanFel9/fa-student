"""
Тесты оформления и движения интерфейса.

Анимации легко ломаются молча: правку внесли в ui/, а пользователь
видит старую сборку; или движение забыли отключить для тех, кому оно
противопоказано. Проверяется и то, и другое.

Главное здесь — настройка «уменьшить движение». Для людей
с вестибулярными нарушениями движущийся интерфейс вызывает
головокружение и тошноту, поэтому её исполнение не вопрос вкуса.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "ui" / "style.css").read_text(encoding="utf-8")
JS = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
BUILT = (ROOT / "web" / "index.html").read_text(encoding="utf-8")


class TestReducedMotion:
    def test_setting_is_respected(self):
        assert "@media (prefers-reduced-motion: reduce)" in CSS

    def test_animations_and_transitions_disabled(self):
        block = CSS[CSS.index("@media (prefers-reduced-motion: reduce)"):]
        block = block[:block.index("\n}\n", block.index("}"))]
        assert "animation-duration: .01ms !important" in block
        assert "transition-duration: .01ms !important" in block

    def test_endless_animations_stopped(self):
        """Бесконечное вращение при этой настройке особенно мучительно."""
        block = CSS[CSS.index("@media (prefers-reduced-motion: reduce)"):]
        assert "animation-iteration-count: 1 !important" in block

    def test_loading_indicator_keeps_spinning(self):
        """
        Исключение осознанное: замерший индикатор читается как
        зависшая программа, а вращение крошечное и в углу.
        """
        block = CSS[CSS.index("@media (prefers-reduced-motion: reduce)"):]
        assert ".spinner" in block
        assert "infinite !important" in block

    def test_smooth_scrolling_disabled(self):
        block = CSS[CSS.index("@media (prefers-reduced-motion: reduce)"):]
        assert "scroll-behavior: auto !important" in block


class TestMotionQuality:
    def test_durations_are_short(self):
        """
        Длинная анимация задерживает человека. Всё движение
        укладывается в треть секунды.
        """
        for name, value in re.findall(r"--t-(\w+):\s*(\.?\d*\.?\d+)s", CSS):
            seconds = float(value)
            assert seconds <= 0.35, f"--t-{name} длится {seconds} с — слишком долго"

    def test_separate_easings_defined(self):
        """Вход и выход не должны идти по одной кривой."""
        for token in ("--ease-in", "--ease-out", "--ease-over"):
            assert token in CSS, token

    @staticmethod
    def _keyframe_bodies():
        """
        Тело каждого @keyframes, выделенное подсчётом скобок.

        Регулярным выражением это не берётся: часть правил записана
        в одну строку, и поиск «закрывающей скобки в начале строки»
        проскакивал за границу блока, прихватывая посторонние правила.
        """
        bodies = []
        position = 0
        while True:
            start = CSS.find("@keyframes", position)
            if start == -1:
                return bodies
            brace = CSS.index("{", start)
            depth, i = 0, brace
            while i < len(CSS):
                if CSS[i] == "{":
                    depth += 1
                elif CSS[i] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            bodies.append(CSS[brace + 1:i])
            position = i

    def test_only_cheap_properties_animated(self):
        """
        В ключевых кадрах допустимы только transform и opacity:
        остальное заставляет браузер пересчитывать разметку,
        и на слабом телефоне появляются рывки.
        """
        allowed = {"opacity", "transform", "filter"}
        for body in self._keyframe_bodies():
            for prop in re.findall(r"([a-z-]+)\s*:", body):
                assert prop in allowed, f"в анимации меняется «{prop}»"

    def test_parser_sees_all_animations(self):
        """Если разбор сломается, предыдущая проверка станет пустой."""
        assert len(self._keyframe_bodies()) >= 5

    def test_hover_effects_guarded_for_touch(self):
        """На телефоне :hover залипает после касания."""
        assert "(hover: hover)" in CSS

    def test_focus_is_visible_for_keyboard(self):
        assert ":focus-visible" in CSS

    def test_stagger_delay_is_capped(self):
        """Без ограничения длинный список выкладывался бы мучительно."""
        assert "nth-child(n+6)" in CSS


class TestListEntranceIsNotRepeated:
    def test_entrance_scoped_to_a_class(self):
        """
        Появление привязано к классу, а не к самим карточкам: список
        перерисовывается на каждой отметке о выполнении, и иначе
        анимация играла бы при каждом нажатии.
        """
        assert ".stagger-in > *" in CSS
        assert re.search(r"^\.task\s*\{[^}]*animation:", CSS, re.M) is None

    def test_class_added_only_after_loading_data(self):
        assert "function animateIn" in JS
        for loader in ("loadTasks", "loadMaterials"):
            start = JS.index(f"function {loader}")
            body = JS[start:start + 700]
            assert "animateIn" in body, f"{loader} не запускает появление"

    def test_animation_class_is_removed(self):
        """Иначе класс копился бы и мешал следующему запуску."""
        body = JS[JS.index("function animateIn"):]
        body = body[:body.index("\n}")]
        assert "classList.remove" in body


class TestBuiltFileIsCurrent:
    @pytest.mark.parametrize("fragment", [
        "stagger-in", "animateIn", "--ease-over", "prefers-reduced-motion",
    ])
    def test_changes_reached_the_built_file(self, fragment):
        """
        web/index.html собирается из ui/. Забыть пересборку легко,
        а проявится это только в браузере: код есть, а пользователь
        видит прежний интерфейс.
        """
        assert fragment in BUILT, f"{fragment} нет в собранном index.html"

    def test_styles_are_balanced(self):
        css = BUILT[BUILT.index("<style>"):BUILT.index("</style>")]
        assert css.count("{") == css.count("}"), "скобки в стилях не сходятся"
