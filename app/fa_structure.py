"""
fa_structure.py — Справочник структуры Финансового университета
================================================================
Источник: официальный сайт fa.ru (раздел «Организационная структура»)
Актуально на: 2026 год

Содержит:
  • FACULTIES        — 8 факультетов Москвы с кафедрами
  • BRANCHES         — 17 филиалов
  • COLLEGES         — 12 колледжей (СПО)
  • EDUCATION_LEVELS — уровни образования
  • EDUCATION_FORMS  — формы обучения
  • parse_group_name() — разбор кода группы на компоненты
"""

import re

# ══════════════════════════════════════════════════════════════════
#  ОБЩИЕ СВЕДЕНИЯ
# ══════════════════════════════════════════════════════════════════

UNIVERSITY = {
    "full_name":  "Федеральное государственное образовательное бюджетное учреждение "
                  "высшего образования «Финансовый университет при Правительстве "
                  "Российской Федерации»",
    "short_name": "Финансовый университет",
    "alt_name":   "Финуниверситет",
    "founded":    1919,
    "address":    "125167, г. Москва, Ленинградский проспект, д. 49/2",
    "phone":      "+7 (495) 249-52-49",
    "email":      "academy@fa.ru",
    "admission_email": "priemka@fa.ru",
    "press_email":     "pressa@fa.ru",
    "website":    "https://www.fa.ru",
    "schedule":   "https://ruz.fa.ru",
    "lk":         "https://org.fa.ru",
    "library":    "http://www.library.fa.ru",
    "privacy_policy": "https://www.fa.ru/privacy-policy/",
    "telegram":   "https://t.me/s/finuniverchan",
    "vk":         "https://vk.com/finuniversity",
    "max":        "https://max.ru/finuniversity",
}

# ══════════════════════════════════════════════════════════════════
#  УРОВНИ ОБРАЗОВАНИЯ
# ══════════════════════════════════════════════════════════════════

EDUCATION_LEVELS = [
    {"code": "spo",        "name": "Среднее профессиональное образование", "short": "СПО",           "years": 3},
    {"code": "bachelor",   "name": "Бакалавриат",                          "short": "Бакалавриат",   "years": 4},
    {"code": "specialist", "name": "Специалитет",                          "short": "Специалитет",   "years": 5},
    {"code": "master",     "name": "Магистратура",                         "short": "Магистратура",  "years": 2},
    {"code": "postgrad",   "name": "Аспирантура",                          "short": "Аспирантура",   "years": 4},
    {"code": "doctoral",   "name": "Докторантура",                         "short": "Докторантура",  "years": 3},
    {"code": "dpo",        "name": "Дополнительное профессиональное образование", "short": "ДПО",    "years": 0},
]

# ══════════════════════════════════════════════════════════════════
#  ФОРМЫ ОБУЧЕНИЯ
# ══════════════════════════════════════════════════════════════════

EDUCATION_FORMS = [
    {"code": "full_time",     "name": "Очная",           "short": "Очно",     "marker": ""},
    {"code": "part_time",     "name": "Очно-заочная",    "short": "Очно-заочно", "marker": "ВВ"},
    {"code": "correspondence","name": "Заочная",         "short": "Заочно",   "marker": "З"},
    {"code": "distance",      "name": "Дистанционная",   "short": "Дистанционно", "marker": "Д"},
]

# ══════════════════════════════════════════════════════════════════
#  ФАКУЛЬТЕТЫ МОСКВЫ (8) С КАФЕДРАМИ
# ══════════════════════════════════════════════════════════════════

FACULTIES: list[dict] = [
    {
        "code": "ff",
        "name": "Финансовый факультет",
        "short": "ФФ",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/ff/",
        "email": "fef@fa.ru",
        "address": "г. Москва, Малый Златоустинский пер., 7, стр. 1",
        "phone": "8-495-249-53-00 доб. 5193",
        "departments": [
            {"name": "Кафедра банковского дела и монетарного регулирования", "short": "БДиМР", "email": "depfrb@fa.ru"},
            {"name": "Кафедра общественных финансов", "short": "ОФ", "email": "finance@fa.ru"},
            {"name": "Кафедра финансовых рынков и финансового инжиниринга", "short": "ФРиФИ", "email": "dfrfi@fa.ru"},
            {"name": "Кафедра «Финансовый контроль и казначейское дело»", "short": "ФКиКД", "email": "eafedchenko@fa.ru"},
            {"name": "Кафедра страхования и экономики социальной сферы", "short": "СиЭСС", "email": "sdel@fa.ru"},
            {"name": "Кафедра «Финансовые технологии»", "short": "ФТ", "email": "nfaltuhova@fa.ru"},
            {"name": "Базовая кафедра «ВТБ: современная практика и технологии банковского бизнеса»", "short": "ВТБ", "email": "vtbkafedra@fa.ru", "base": True},
            {"name": "Базовая кафедра «Ипотечное жилищное кредитование и финансовые инструменты рынка недвижимости»", "short": "ИЖКиФИ", "email": "yvgryizenkova@fa.ru", "base": True},
            {"name": "Базовая кафедра «Счетная палата РФ. Государственный аудит»", "short": "СПРФ", "email": "bksp@fa.ru", "base": True},
        ],
    },
    {
        "code": "itabd",
        "name": "Факультет информационных технологий и анализа больших данных",
        "short": "ФИТиАБД",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/itabd/",
        "departments": [
            {"name": "Кафедра бизнес-информатики", "short": "БИ"},
            {"name": "Кафедра информационной безопасности", "short": "ИБ"},
            {"name": "Кафедра информационных технологий", "short": "ИТ"},
            {"name": "Кафедра искусственного интеллекта", "short": "ИИ"},
            {"name": "Кафедра математики и анализа данных", "short": "МиАД"},
            {"name": "Кафедра моделирования и системного анализа", "short": "МиСА"},
            {"name": "Базовая кафедра «Банковская автоматизация и информационные технологии»", "short": "БАиИТ", "base": True},
            {"name": "Базовая кафедра «Технологии 1С»", "short": "1С", "base": True},
            {"name": "Базовая кафедра Альфа-Банка", "short": "Альфа-Банк", "base": True},
        ],
    },
    {
        "code": "vsu",
        "name": "Факультет «Высшая школа управления»",
        "short": "ВШУ",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/vsu/",
        "departments": [
            {"name": "Кафедра «Государственное и муниципальное управление»", "short": "ГМУ"},
            {"name": "Кафедра маркетинга", "short": "Маркетинг"},
            {"name": "Кафедра общего и проектного менеджмента", "short": "ОиПМ"},
            {"name": "Кафедра операционного и отраслевого менеджмента", "short": "ОиОМ"},
            {"name": "Кафедра стратегического и инновационного развития", "short": "СиИР"},
            {"name": "Кафедра финансового и инвестиционного менеджмента", "short": "ФиИМ"},
            {"name": "Базовая кафедра «Государственно-частное партнерство»", "short": "ГЧП", "base": True},
            {"name": "Базовая кафедра «ПСБ»", "short": "ПСБ", "base": True},
            {"name": "Базовая кафедра Минтруда России «Современная социальная политика»", "short": "ССП", "base": True},
        ],
    },
    {
        "code": "meo",
        "name": "Факультет международных экономических отношений",
        "short": "ФМЭО",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/meo/",
        "departments": [
            {"name": "Кафедра иностранных языков и межкультурной коммуникации", "short": "ИЯиМК"},
            {"name": "Кафедра международного бизнеса", "short": "МБ"},
            {"name": "Кафедра мировой экономики и мировых финансов", "short": "МЭиМФ"},
            {"name": "Кафедра экономической теории", "short": "ЭТ"},
        ],
    },
    {
        "code": "naba",
        "name": "Факультет налогов, аудита и бизнес-анализа",
        "short": "ФНАиБА",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/naba/",
        "departments": [
            {"name": "Кафедра аудита и корпоративной отчетности", "short": "АиКО"},
            {"name": "Кафедра бизнес-аналитики", "short": "БА"},
            {"name": "Кафедра налогов и налогового администрирования", "short": "НиНА"},
            {"name": "Базовая кафедра «Группа компаний Б1»", "short": "Б1", "base": True},
            {"name": "Базовая кафедра «Кэпт»", "short": "Кэпт", "base": True},
            {"name": "Базовая кафедра «ФНС России»", "short": "ФНС", "base": True},
            {"name": "Базовая кафедра компании «Технологии Доверия»", "short": "ТД", "base": True},
        ],
    },
    {
        "code": "eib",
        "name": "Факультет экономики и бизнеса",
        "short": "ФЭиБ",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/eib/",
        "departments": [
            {"name": "Кафедра корпоративных финансов и корпоративного управления", "short": "КФиКУ"},
            {"name": "Кафедра логистики", "short": "Логистика"},
            {"name": "Кафедра отраслевых рынков", "short": "ОР"},
            {"name": "Кафедра туризма и гостиничного бизнеса", "short": "ТиГБ"},
            {"name": "Кафедра экономической безопасности и управления рисками", "short": "ЭБиУР"},
            {"name": "Базовая кафедра Минстроя России", "short": "Минстрой", "base": True},
            {"name": "Базовая кафедра Роспатента «Управление интеллектуальной собственностью»", "short": "УИС", "base": True},
        ],
    },
    {
        "code": "snmk",
        "name": "Факультет социальных наук и массовых коммуникаций",
        "short": "ФСНиМК",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/snmk/",
        "departments": [
            {"name": "Кафедра гуманитарных наук", "short": "ГН"},
            {"name": "Кафедра массовых коммуникаций и медиабизнеса", "short": "МКиМБ"},
            {"name": "Кафедра политологии", "short": "Политология"},
            {"name": "Кафедра психологии и развития человеческого капитала", "short": "ПиРЧК"},
            {"name": "Кафедра социологии", "short": "Социология"},
        ],
    },
    {
        "code": "ui",
        "name": "Юридический факультет",
        "short": "ЮФ",
        "url": "https://www.fa.ru/university/structure/scientific-educational-departments/ui/",
        "departments": [
            {"name": "Кафедра международного и публичного права", "short": "МиПП"},
            {"name": "Кафедра правового регулирования экономической деятельности", "short": "ПРЭД"},
            {"name": "Базовая кафедра «Федеральная антимонопольная служба»", "short": "ФАС", "base": True},
        ],
    },
]

# ══════════════════════════════════════════════════════════════════
#  ФИЛИАЛЫ (17)
# ══════════════════════════════════════════════════════════════════

BRANCHES: list[dict] = [
    {"code": "altai",      "name": "Алтайский филиал",           "city": "Барнаул",        "url": "https://altai.fa.ru/"},
    {"code": "vladik",     "name": "Владикавказский филиал",     "city": "Владикавказ",    "url": "https://vladik.fa.ru/"},
    {"code": "vladimir",   "name": "Владимирский филиал",        "city": "Владимир",       "url": "https://vladimir.fa.ru/"},
    {"code": "kaluga",     "name": "Калужский филиал",           "city": "Калуга",         "url": "https://kaluga.fa.ru/"},
    {"code": "krasnodar",  "name": "Краснодарский филиал",       "city": "Краснодар",      "url": "https://krasnodar.fa.ru/"},
    {"code": "kursk",      "name": "Курский филиал",             "city": "Курск",          "url": "https://kursk.fa.ru/"},
    {"code": "lipetsk",    "name": "Липецкий филиал",            "city": "Липецк",         "url": "https://lipetsk.fa.ru/"},
    {"code": "novoross",   "name": "Новороссийский филиал",      "city": "Новороссийск",   "url": "https://novoross.fa.ru/"},
    {"code": "omsk",       "name": "Омский филиал",              "city": "Омск",           "url": "https://omsk.fa.ru/"},
    {"code": "orel",       "name": "Орловский филиал",           "city": "Орёл",           "url": "https://orel.fa.ru/"},
    {"code": "penza",      "name": "Пензенский филиал",          "city": "Пенза",          "url": "https://penza.fa.ru/"},
    {"code": "spb",        "name": "Санкт-Петербургский филиал", "city": "Санкт-Петербург","url": "https://spb.fa.ru/"},
    {"code": "smolensk",   "name": "Смоленский филиал",          "city": "Смоленск",       "url": "https://smolensk.fa.ru/"},
    {"code": "tula",       "name": "Тульский филиал",            "city": "Тула",           "url": "https://tula.fa.ru/"},
    {"code": "chelyabinsk","name": "Уральский филиал",           "city": "Челябинск",      "url": "https://chelyabinsk.fa.ru/"},
    {"code": "ufa",        "name": "Уфимский филиал",            "city": "Уфа",            "url": "https://ufa.fa.ru/"},
    {"code": "yaroslavl",  "name": "Ярославский филиал",         "city": "Ярославль",      "url": "https://yaroslavl.fa.ru/"},
]

# ══════════════════════════════════════════════════════════════════
#  КОЛЛЕДЖИ СПО (12)
# ══════════════════════════════════════════════════════════════════

COLLEGES: list[dict] = [
    {"code": "blagov",     "name": "Благовещенский финансово-экономический колледж", "city": "Благовещенск", "url": "https://blagov.fa.ru/"},
    {"code": "buzuluk",    "name": "Бузулукский финансово-экономический колледж",    "city": "Бузулук",      "url": "https://buzuluk.fa.ru/"},
    {"code": "zvenigorod", "name": "Звенигородский финансово-экономический колледж", "city": "Звенигород",   "url": "https://zvenigorod.fa.ru/"},
    {"code": "kanash",     "name": "Канашский финансово-экономический колледж",      "city": "Канаш",        "url": "https://kanash.fa.ru/"},
    {"code": "krasnoyarsk","name": "Красноярский финансово-экономический колледж",   "city": "Красноярск",   "url": "https://krasnoyarsk.fa.ru/"},
    {"code": "mahachkala", "name": "Махачкалинский финансово-экономический колледж", "city": "Махачкала",    "url": "https://mahachkala.fa.ru/"},
    {"code": "perm",       "name": "Пермский финансово-экономический колледж",       "city": "Пермь",        "url": "https://perm.fa.ru/"},
    {"code": "samara",     "name": "Самарский финансово-экономический колледж",      "city": "Самара",       "url": "https://samara.fa.ru/"},
    {"code": "surgut",     "name": "Сургутский финансово-экономический колледж",     "city": "Сургут",       "url": "https://surgut.fa.ru/"},
    {"code": "shadrinsk",  "name": "Шадринский финансово-экономический колледж",     "city": "Шадринск",     "url": "https://shadrinsk.fa.ru/"},
    {"code": "kip",        "name": "Колледж информатики и программирования",         "city": "Москва",       "url": "https://kip.fa.ru"},
    {"code": "mfc",        "name": "Московский финансовый колледж",                  "city": "Москва",       "url": "https://mfc.fa.ru"},
]

# ══════════════════════════════════════════════════════════════════
#  РАЗБОР КОДА ГРУППЫ
# ══════════════════════════════════════════════════════════════════
# Примеры реальных кодов групп Финуниверситета:
#   БАиА25-1     → Бизнес-аналитика,       набор 2025, поток 1, очно
#   ФР24-3       → Финансовые рынки,       набор 2024, поток 3
#   ЮФ23-5м      → Юриспруденция,          набор 2023, магистратура
#   ЭБ22-2з      → Экономическая безопасн., набор 2022, заочно
#   ПИ25-4вв     → Прикладная информатика, набор 2025, очно-заочно (вечер)

_GROUP_RE = re.compile(
    r"^(?P<prefix>[А-Яа-яЁёA-Za-z]+)"          # буквенный код направления
    r"(?P<year>\d{2})"                          # год набора (2 цифры)
    r"[-—]?"                                    # разделитель
    r"(?P<stream>\d+)?"                         # номер потока/группы
    r"(?P<suffix>[а-яa-z]*)$",                  # суффикс формы/уровня
    re.IGNORECASE,
)

# Суффиксы: уровень образования
_LEVEL_SUFFIX = {
    "м":  "master",      "m":  "master",
    "а":  "postgrad",    "a":  "postgrad",
    "с":  "specialist",  "s":  "specialist",
    "к":  "spo",         "k":  "spo",
}

# Суффиксы: форма обучения
_FORM_SUFFIX = {
    "з":  "correspondence", "z":  "correspondence",
    "вв": "part_time",      "vv": "part_time",
    "в":  "part_time",      "v":  "part_time",
    "д":  "distance",       "d":  "distance",
}


def parse_group_name(name: str, today=None) -> dict:
    """
    Разбирает код группы на компоненты.

    >>> parse_group_name("БАиА25-1")
    {'raw': 'БАиА25-1', 'prefix': 'БАиА', 'year': 2025, 'stream': 1,
     'level': 'bachelor', 'form': 'full_time', 'course': 1, 'valid': True}
    """
    from datetime import date

    # Дату можно передать явно. Курс зависит от текущего учебного года,
    # и без этого поведение на границе 1 сентября проверялось бы
    # только раз в году и случайно — один такой тест уже сломался сам
    # собой, когда наступило первое сентября.
    today = today or date.today()

    result = {
        "raw": name, "prefix": None, "year": None, "stream": None,
        "level": "bachelor", "form": "full_time", "course": None, "valid": False,
    }
    if not name:
        return result

    m = _GROUP_RE.match(name.strip())
    if not m:
        return result

    result["valid"]  = True
    result["prefix"] = m.group("prefix")

    yy = int(m.group("year"))
    result["year"] = 2000 + yy if yy < 90 else 1900 + yy

    if m.group("stream"):
        result["stream"] = int(m.group("stream"))

    suffix = (m.group("suffix") or "").lower()
    if suffix:
        # Сначала проверяем двухбуквенные, потом однобуквенные
        for key in sorted(_FORM_SUFFIX, key=len, reverse=True):
            if suffix.startswith(key) or suffix.endswith(key):
                result["form"] = _FORM_SUFFIX[key]
                break
        for key, val in _LEVEL_SUFFIX.items():
            if suffix.startswith(key):
                result["level"] = val
                break

    # Курс = текущий учебный год − год набора (учебный год начинается в сентябре)
    academic_year = today.year if today.month >= 9 else today.year - 1
    course = academic_year - result["year"] + 1
    result["course"] = course if 1 <= course <= 6 else None

    return result


# Номера факультетов в системе расписания.
#
# ruz.fa.ru присылает их в поле description при поиске групп. Поле
# сохранялось, но не использовалось: факультет определялся по коду
# в названии, а список кодов был рукописным — сорок кодов из без
# малого девяноста. У 388 групп из 780 факультет оставался пустым.
#
# Соответствие выведено сверкой шестисот групп: для каждого номера
# смотрели, какие факультеты уже определились по коду. Совпадение
# однозначное, разброса нет:
#
#   1 → ГМУ, МЕН, МК, МИУБ, ФМ, УП, УБ            Высшая школа управления
#   2 → ЛОГ, КФ, Т, ГД, УПТУР, ЭИБ                Экономика и бизнес
#   3 → ФФ, ФМАР, ГМФ, ФИН, ГФК, ФБД, ГФТ         Финансовый
#   4 → МЭ, МБ, МЭиТ, МЭиМБ                       Международные отношения
#   5 → ЮФ, ЮЭП                                   Юридический
#   6 → ПИ, БИ, ИБ, ИТ, ПМ, МОД                   ИТ и большие данные
#   7 → БАиА, НА, АУ                              Налоги, аудит, бизнес-анализ
#   8 → СОЦ, РСО, МПол, PR, ССУ                   Социальные науки
#
# Номер 11 — группы с кодом на «Д» (ДП, ДПИ, ДТУР, ДЭФР…). К какому
# подразделению они относятся, по данным расписания не видно, поэтому
# он намеренно не сопоставлен: пустой факультет честнее выдуманного.
RUZ_FACULTY_IDS = {
    "1": "vsu",
    "2": "eib",
    "3": "ff",
    "4": "meo",
    "5": "ui",
    "6": "itabd",
    "7": "naba",
    "8": "snmk",
}


def faculty_from_ruz(description: str | None) -> str | None:
    """
    Факультет по номеру из системы расписания.

    Это основной способ: источник знает принадлежность группы точно,
    тогда как код в названии приходится угадывать по неполному списку.
    """
    if description is None:
        return None
    return RUZ_FACULTY_IDS.get(str(description).strip())


def guess_faculty(group_name: str) -> str | None:
    """
    Пытается определить факультет по префиксу кода группы.

    Запасной способ, когда расписание номера не прислало.
    """
    parsed = parse_group_name(group_name)
    prefix = (parsed.get("prefix") or "").upper()
    if not prefix:
        return None

    # Известные префиксы направлений → код факультета
    prefix_map = {
        # Финансовый факультет
        "ФР": "ff", "БД": "ff", "ОФ": "ff", "ФК": "ff", "СТР": "ff", "ФТ": "ff", "ФИН": "ff",
        # ИТ и большие данные
        "ПИ": "itabd", "БИ": "itabd", "ИБ": "itabd", "ИТ": "itabd", "ИИ": "itabd",
        "ПМ": "itabd", "МОД": "itabd", "АБД": "itabd",
        # Высшая школа управления
        "ГМУ": "vsu", "МН": "vsu", "МАР": "vsu", "МЕН": "vsu", "УП": "vsu",
        # Международные экономические отношения
        "МЭ": "meo", "МБ": "meo", "МЭО": "meo", "ЛИ": "meo",
        # Налоги, аудит и бизнес-анализ
        "БАИА": "naba", "НА": "naba", "АУ": "naba", "НАЛ": "naba", "БА": "naba",
        # Экономика и бизнес
        "ЭБ": "eib", "КФ": "eib", "ЛОГ": "eib", "ТУР": "eib", "ЭК": "eib",
        # Социальные науки
        "СОЦ": "snmk", "ПОЛ": "snmk", "ПСИ": "snmk", "РСО": "snmk", "ЖУР": "snmk",
        # Юридический
        "Ю": "ui", "ЮР": "ui", "ЮФ": "ui", "ПРАВО": "ui",
    }

    # Ищем самое длинное совпадение
    for key in sorted(prefix_map, key=len, reverse=True):
        if prefix.startswith(key):
            return prefix_map[key]
    return None


# ── Быстрые словари для поиска ───────────────────────────────────
FACULTY_BY_CODE  = {f["code"]: f for f in FACULTIES}
BRANCH_BY_CODE   = {b["code"]: b for b in BRANCHES}
COLLEGE_BY_CODE  = {c["code"]: c for c in COLLEGES}
LEVEL_BY_CODE    = {lvl["code"]: lvl for lvl in EDUCATION_LEVELS}
FORM_BY_CODE     = {f["code"]: f for f in EDUCATION_FORMS}


def get_all_departments() -> list[dict]:
    """Плоский список всех кафедр с указанием факультета."""
    out = []
    for fac in FACULTIES:
        for dept in fac["departments"]:
            out.append({**dept, "faculty_code": fac["code"], "faculty_name": fac["name"]})
    return out


def stats() -> dict:
    return {
        "faculties":   len(FACULTIES),
        "departments": len(get_all_departments()),
        "branches":    len(BRANCHES),
        "colleges":    len(COLLEGES),
        "levels":      len(EDUCATION_LEVELS),
        "forms":       len(EDUCATION_FORMS),
    }


if __name__ == "__main__":
    s = stats()
    print("Структура Финансового университета")
    print("=" * 45)
    print(f"  Факультетов:  {s['faculties']}")
    print(f"  Кафедр:       {s['departments']}")
    print(f"  Филиалов:     {s['branches']}")
    print(f"  Колледжей:    {s['colleges']}")
    print(f"  Уровней обр.: {s['levels']}")
    print(f"  Форм обуч.:   {s['forms']}")
    print()
    for test in ["БАиА25-1", "ФР24-3", "ЮФ23-5м", "ЭБ22-2з", "ПИ25-4вв"]:
        p = parse_group_name(test)
        fac = guess_faculty(test)
        fac_name = FACULTY_BY_CODE[fac]["short"] if fac else "?"
        lvl_short = LEVEL_BY_CODE[p["level"]]["short"]
        frm = FORM_BY_CODE[p["form"]]["short"]
        print(f"  {test:12} → {fac_name:8} {lvl_short:12} {frm:12} курс {p['course']}")
