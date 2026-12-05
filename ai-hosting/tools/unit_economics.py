#!/usr/bin/env python3
"""Калькулятор юнит-экономики inference: окупается ли железо/аренда при вашей цене.

Аренда GPU:   python tools/unit_economics.py --tps 250 --rent-per-hour 90  --price-per-1m 150
Своё железо:  python tools/unit_economics.py --tps 40  --capex 120000 --amort-months 24 --watts 250 --kwh-price 6 --price-per-1m 150
Фикс-подписка: добавьте --flat-fee 15000 --client-tokens 3000000

Все числа в примерах — условные. Подставляйте свои: --tps из tools/benchmark.py,
цену аренды/железа и электричества — реальные, цену для клиента — из разговоров с клиентами.

Упрощение: цена за 1 млн токенов считается как средняя по prompt+completion; на практике prompt
обрабатывается быстрее, чем генерируется ответ, так что расчёт слегка консервативный.
"""
from __future__ import annotations

import argparse
import math
import sys


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--tps", type=float, required=True, help="агрегатный ток/с сервера (из benchmark.py)")
    p.add_argument("--hours", type=float, default=730, help="часов работы сервера в месяц (730 = 24/7)")
    rent = p.add_argument_group("затраты: аренда GPU")
    rent.add_argument("--rent-per-hour", type=float, help="₽ за час аренды (платите только за --hours)")
    own = p.add_argument_group("затраты: своё железо")
    own.add_argument("--capex", type=float, help="₽ стоимость оборудования")
    own.add_argument("--amort-months", type=float, default=24, help="за сколько месяцев окупать оборудование")
    own.add_argument("--watts", type=float, default=0, help="потребление под нагрузкой, Вт")
    own.add_argument("--kwh-price", type=float, default=6.0, help="₽ за кВт·ч")
    p.add_argument("--other-monthly", type=float, default=0, help="прочее в месяц: VPS, интернет, домен, ₽")
    pricing = p.add_argument_group("выручка")
    pricing.add_argument("--price-per-1m", type=float, help="₽ за 1 млн токенов (prompt+completion)")
    pricing.add_argument("--flat-fee", type=float, help="₽ в месяц за клиента (фикс-подписка)")
    pricing.add_argument("--client-tokens", type=float, default=2_000_000, help="токенов в месяц на одного клиента")
    return p


def monthly_cost(a: argparse.Namespace) -> float:
    if a.rent_per_hour is None and a.capex is None:
        raise SystemExit("Укажите затраты: --rent-per-hour (аренда) или --capex (своё железо)")
    cost = a.other_monthly
    if a.rent_per_hour is not None:
        cost += a.rent_per_hour * a.hours
    if a.capex is not None:
        cost += a.capex / a.amort_months + a.watts / 1000 * a.hours * a.kwh_price
    return cost


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    cost = monthly_cost(a)
    capacity_m = a.tps * a.hours * 3600 / 1e6  # млн токенов в месяц при 100% загрузке

    print(f"Мощность:  {a.tps:g} ток/с × {a.hours:g} ч = {capacity_m:,.1f} млн токенов/мес при 100% загрузке")
    print(f"Затраты:   {cost:,.0f} ₽/мес\n")

    if a.price_per_1m:
        print(f"Цена {a.price_per_1m:,.0f} ₽ за 1 млн токенов:")
        print(f"{'загрузка':>9} {'млн ток/мес':>12} {'себестоим. 1М, ₽':>17} {'выручка, ₽':>12} {'прибыль, ₽':>12}")
        for util in (0.05, 0.10, 0.25, 0.50, 0.75, 1.00):
            tokens_m = capacity_m * util
            revenue = tokens_m * a.price_per_1m
            print(f"{util:>9.0%} {tokens_m:>12,.1f} {cost / tokens_m:>17,.1f} {revenue:>12,.0f} {revenue - cost:>12,.0f}")
        breakeven = cost / (capacity_m * a.price_per_1m)
        if breakeven > 1:
            print(f"\n✗ Не окупается: даже при 100% загрузке выручка меньше затрат. "
                  f"Нужна цена ≥ {cost / capacity_m:,.0f} ₽ за 1 млн или дешевле/быстрее железо.")
        else:
            print(f"\nБезубыточность: {breakeven:.0%} загрузки = {breakeven * capacity_m:,.1f} млн токенов/мес. "
                  "Реальная загрузка у нового сервиса часто в разы ниже — сверяйте с числом реальных клиентов.")

    if a.flat_fee:
        clients_needed = math.ceil(cost / a.flat_fee)
        need_m = clients_needed * a.client_tokens / 1e6
        print(f"\nФикс-подписка {a.flat_fee:,.0f} ₽/мес, ~{a.client_tokens / 1e6:g} млн токенов в месяц на клиента:")
        print(f"  клиентов для безубыточности: {clients_needed}  (потребуют {need_m:,.1f} млн ток/мес = "
              f"{need_m / capacity_m:.0%} мощности)")
        if need_m > capacity_m:
            print("  ✗ Мощности не хватит для этого числа клиентов: нужен сервер быстрее.")
        else:
            print(f"  максимум клиентов на этом сервере: ~{int(capacity_m * 1e6 // a.client_tokens)}")
    if not a.price_per_1m and not a.flat_fee:
        print("Добавьте --price-per-1m и/или --flat-fee, чтобы увидеть прибыль.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
