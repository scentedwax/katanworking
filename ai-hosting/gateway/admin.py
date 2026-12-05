"""Админ-CLI: ключи клиентов и отчёт по использованию (для выставления счетов).

    python -m gateway.admin create-key --name "ООО Ромашка" --monthly-tokens 2000000 --rpm 60
    python -m gateway.admin list-keys
    python -m gateway.admin usage --month 2026-12
    python -m gateway.admin revoke 3
    python -m gateway.admin leads            # заявки с сайта
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime

from .config import Settings
from .db import Database


def _fmt_ts(ts: int) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m gateway.admin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    create = sub.add_parser("create-key", help="создать ключ клиента (показывается один раз!)")
    create.add_argument("--name", required=True, help="название клиента")
    create.add_argument("--monthly-tokens", type=int, help="лимит токенов в месяц (prompt+completion)")
    create.add_argument("--rpm", type=int, help="лимит запросов в минуту")
    sub.add_parser("list-keys", help="список ключей")
    revoke = sub.add_parser("revoke", help="отозвать ключ")
    revoke.add_argument("key_id", type=int)
    leads = sub.add_parser("leads", help="заявки с лендинга (новые сверху)")
    leads.add_argument("--limit", type=int, default=20)
    usage = sub.add_parser("usage", help="использование по клиентам за месяц")
    usage.add_argument("--month", help="YYYY-MM, по умолчанию текущий (МСК)")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings.from_env()
    db = Database(settings.db_path)
    db.init()

    if args.cmd == "create-key":
        key_id, key = db.create_key(args.name, args.monthly_tokens or settings.default_monthly_tokens,
                                    args.rpm or settings.default_rpm)
        print(f"Ключ #{key_id} для «{args.name}» создан. Сохраните его сейчас — повторно показать нельзя:\n\n  {key}\n")
    elif args.cmd == "list-keys":
        print(f"{'id':>3}  {'name':<28} {'prefix':<8} {'active':<6} {'tokens/mo':>12} {'rpm':>5}  created")
        for k in db.list_keys():
            print(f"{k['id']:>3}  {k['name'][:28]:<28} {k['key_prefix']:<8} {('yes' if k['active'] else 'no'):<6} "
                  f"{k['monthly_token_limit']:>12,} {k['rpm_limit']:>5}  {_fmt_ts(k['created_at'])}")
    elif args.cmd == "revoke":
        if not db.revoke_key(args.key_id):
            print(f"Ключ #{args.key_id} не найден", file=sys.stderr)
            return 1
        print(f"Ключ #{args.key_id} отозван")
    elif args.cmd == "leads":
        rows = db.list_leads(args.limit)
        if not rows:
            print("Заявок пока нет")
        for r in rows:
            when = datetime.fromtimestamp(r["ts"]).strftime("%Y-%m-%d %H:%M")
            print(f"#{r['id']}  {when}  {r['name']}  |  {r['company'] or '—'}  |  {r['contact']}")
            if r["message"]:
                print("     " + r["message"].replace("\n", "\n     "))
    elif args.cmd == "usage":
        label, rows = db.usage_report(args.month)
        print(f"Использование за {label} (МСК)")
        print(f"{'id':>3}  {'name':<28} {'requests':>9} {'prompt':>12} {'completion':>12} {'total':>12} {'of limit':>9}")
        for r in rows:
            total = r["prompt_tokens"] + r["completion_tokens"]
            share = f"{total / r['token_limit']:.0%}" if r["token_limit"] else "-"
            print(f"{r['id']:>3}  {r['name'][:28]:<28} {r['requests']:>9,} {r['prompt_tokens']:>12,} "
                  f"{r['completion_tokens']:>12,} {total:>12,} {share:>9}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
