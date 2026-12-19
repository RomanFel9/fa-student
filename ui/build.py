#!/usr/bin/env python3
"""
build.py — сборка интерфейса в один файл.

Шрифты, логотип, стили и сценарии встраиваются внутрь index.html,
поэтому приложение открывается без единого внешнего запроса
и работает в самолёте и в аудитории без сети.
"""
import hashlib
from pathlib import Path

HERE = Path(__file__).resolve().parent

fonts = (HERE / "fonts.css").read_text(encoding="utf-8")
css   = (HERE / "style.css").read_text(encoding="utf-8")
body  = (HERE / "body.html").read_text(encoding="utf-8")
js    = (HERE / "app.js").read_text(encoding="utf-8")
sched = (HERE / "schedule.js").read_text(encoding="utf-8")
tg    = (HERE / "telegram.js").read_text(encoding="utf-8")
light = (HERE / "logo_light.txt").read_text().strip()
dark  = (HERE / "logo_dark.txt").read_text().strip()

html = f"""<!DOCTYPE html>
<html lang="ru" translate="no">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover,maximum-scale=5">
<meta name="theme-color" content="#07323E" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#041A20" media="(prefers-color-scheme: dark)">
<meta name="description" content="Домашние задания и учебные материалы Финансового университета при Правительстве РФ">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="ФА Студент">
<meta name="format-detection" content="telephone=no">
<meta name="robots" content="noindex,nofollow">
<title>ФА Студент</title>
<link rel="manifest" href="/manifest.json">
<style>
/* ═══ Golos Text — шрифт Финансового университета ═══ */
{fonts}

{css}
</style>
</head>
<body>
{body}
<script>
// Логотип в двух вариантах: светлый для тёмной шапки, тёмный для карточки входа
const LOGO_LIGHT = "{light}";
const LOGO_DARK  = "{dark}";
document.getElementById("topLogo").src = LOGO_LIGHT;

function updateAuthLogo() {{
  const dark = document.documentElement.dataset.theme === "dark"
    || (!document.documentElement.dataset.theme
        && matchMedia("(prefers-color-scheme: dark)").matches);
  const node = document.getElementById("authLogo");
  if (node) node.src = dark ? LOGO_LIGHT : LOGO_DARK;
}}
updateAuthLogo();
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", updateAuthLogo);
</script>
<script>
{tg}
</script>
<script>
{js}
</script>
<script>
{sched}
</script>
</body>
</html>
"""

out = HERE / "index.html"
out.write_text(html, encoding="utf-8")
print(f"index.html собран: {len(html) // 1024} КБ")

# ══════════════════════════════════════════════════════════════════
#  ФОНОВЫЙ СЛУЖЕБНЫЙ СЦЕНАРИЙ
# ══════════════════════════════════════════════════════════════════
#
# Он кэширует приложение, чтобы оно открывалось без сети. Прежняя
# версия отдавала страницу «сначала из кэша», а свежую забирала
# в фоне — то есть человек всегда видел предыдущую сборку, а новую
# только со второго захода. Хуже того, имя хранилища было записано
# в файле вручную и при сборке не менялось, поэтому старое не
# удалялось никогда: правки не доезжали вовсе.
#
# Теперь имя хранилища — отпечаток собранной страницы. Изменилась
# страница — изменилось имя, старое хранилище удаляется само.
# Саму страницу берём «сначала из сети»: она весит полмегабайта,
# зато человек видит то, что собрано, а не то, что осело в кэше.
# Кэш остаётся запасным вариантом на случай отсутствия сети.

version = hashlib.sha256(html.encode("utf-8")).hexdigest()[:12]

sw = f"""// Файл создаётся сборкой (ui/build.py). Править его здесь
// бесполезно: при следующей сборке он будет перезаписан.
const CACHE = 'fa-student-{version}';
const ASSETS = ['/', '/index.html', '/manifest.json'];

self.addEventListener('install', e => {{
  e.waitUntil(
    caches.open(CACHE).then(c => c.addAll(ASSETS)).then(() => self.skipWaiting())
  );
}});

self.addEventListener('activate', e => {{
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
}});

self.addEventListener('fetch', e => {{
  const url = new URL(e.request.url);

  // API и ruz.fa.ru — только сеть, без кэша
  if (url.hostname === 'ruz.fa.ru' || url.pathname.startsWith('/api/')) return;

  const isPage = e.request.mode === 'navigate'
              || url.pathname === '/'
              || url.pathname.endsWith('.html');

  if (isPage) {{
    // Сначала сеть: иначе обновление приложения человек увидит
    // только со второго открытия, а до тех пор будет уверен,
    // что ничего не изменилось
    e.respondWith(
      fetch(e.request).then(r => {{
        if (r.ok) {{
          const clone = r.clone();
          caches.open(CACHE).then(c => c.put(e.request, clone));
        }}
        return r;
      }}).catch(() => caches.match(e.request).then(c => c || caches.match('/index.html')))
    );
    return;
  }}

  // Остальное — из кэша с обновлением в фоне
  e.respondWith(
    caches.match(e.request).then(cached => {{
      const net = fetch(e.request).then(r => {{
        if (r.ok) {{
          const clone = r.clone();
          caches.open(CACHE).then(c => c.put(e.request, clone));
        }}
        return r;
      }});
      return cached || net;
    }})
  );
}});
"""

(HERE / "sw.js").write_text(sw, encoding="utf-8")
print(f"sw.js собран: версия {version}")
