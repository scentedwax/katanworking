#!/usr/bin/env python3
"""Собирает prototype/index.html: лендинг из site/index.html + вкладки демо-чата и заявок из template.html.

    python prototype/build.py

Нужен только чтобы прототип совпадал с настоящим лендингом: правите site/index.html, пересобираете.
Готовая страница публикуется как прототип по ссылке (там отвечает Claude и заявки лежат в базе страницы).
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = HERE.parent / "site" / "index.html"


def landing_markup() -> str:
    html = SITE.read_text(encoding="utf-8")
    start = html.index('<main id="main">') + len('<main id="main">')
    body = html[start:html.index("</main>")]
    replacements = [
        ('href="/demo/"', 'href="#chat"'),  # демо-чат — вкладка внутри прототипа
        ('<a href="/privacy.html" target="_blank" rel="noopener">политики</a>', '<span class="fakelink">политики</span>'),
        ('<a data-email href="#"></a>', "hello@example.com"),
    ]
    for old, new in replacements:
        if old not in body:
            raise SystemExit(f"в site/index.html не найдено: {old}")
        body = body.replace(old, new)
    return body.strip("\n")


def main() -> None:
    template = (HERE / "template.html").read_text(encoding="utf-8")
    out = template.replace("<!--LANDING-->", landing_markup())
    (HERE / "index.html").write_text(out, encoding="utf-8")
    print(f"prototype/index.html собран, {len(out):,} байт")


if __name__ == "__main__":
    main()
