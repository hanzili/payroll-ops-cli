#!/usr/bin/env python3
"""Zero-dependency Payroll & HR Ops CLI.

Computes:
  - FLSA Federal & California Labor Code §510 daily/weekly/7th-day overtime from timesheet CSVs
  - Tiered marginal sales commissions with accelerators & recoverable draws
  - PTO accrual balances, cap forfeitures, and balance-sheet dollar liability
  - Fully-loaded employer FICA / FUTA / SUTA / benefits burden multipliers
"""

from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sys
from typing import Any, Optional, Sequence


def _parse_date(raw: str) -> date:
    text = (raw or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognized work_date format: {raw!r}")


def _week_start(d: date, week_start_weekday: int = 0) -> date:
    """Return start of workweek (0=Monday .. 6=Sunday)."""
    delta = (d.weekday() - week_start_weekday) % 7
    return d - timedelta(days=delta)


def compute_overtime_from_csv(
    csv_path: Path,
    jurisdiction: str = "flsa",
    hourly_rate_override: Optional[float] = None,
    week_start_weekday: int = 0,
) -> dict[str, Any]:
    jur = jurisdiction.lower()
    if jur not in {"flsa", "ca"}:
        raise ValueError("jurisdiction must be 'flsa' or 'ca'")

    # Group by (employee_id, employee_name, week_start)
    grouped: dict[tuple[str, str, date], dict[str, Any]] = {}

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f"Empty CSV: {csv_path}")
        for row in reader:
            emp_id = (row.get("employee_id") or row.get("id") or "EMP").strip()
            emp_name = (row.get("employee_name") or row.get("name") or emp_id).strip()
            wdate = _parse_date(row.get("work_date") or row.get("date") or "")
            hrs = float((row.get("hours") or "0").strip())
            rate = (
                hourly_rate_override
                if hourly_rate_override is not None
                else float((row.get("hourly_rate") or row.get("rate") or "0").strip())
            )
            bonus = float((row.get("bonus") or row.get("non_discretionary_bonus") or "0").strip() or 0)
            wk = _week_start(wdate, week_start_weekday)
            key = (emp_id, emp_name, wk)
            if key not in grouped:
                grouped[key] = {"days": defaultdict(float), "rate": rate, "bonus": 0.0}
            grouped[key]["days"][wdate] += hrs
            grouped[key]["bonus"] += bonus
            if rate > 0:
                grouped[key]["rate"] = rate

    records: list[dict[str, Any]] = []
    for (emp_id, emp_name, wk), info in sorted(grouped.items()):
        days: dict[date, float] = info["days"]
        base_rate: float = info["rate"]
        bonus: float = info["bonus"]
        total_hours = sum(days.values())

        if jur == "flsa":
            reg_hours = min(total_hours, 40.0)
            ot_hours = max(0.0, total_hours - 40.0)
            dt_hours = 0.0
            seventh_day_triggered = False
        else:
            # California Labor Code §510: daily >8 OT, >12 DT; 7th consecutive workday in week: first 8 OT, >8 DT;
            # weekly >40 straight-time hours -> OT (without pyramiding daily OT/DT).
            worked_dates = {wk + timedelta(days=i) for i in range(7) if days.get(wk + timedelta(days=i), 0.0) > 0}
            seventh_day_triggered = len(worked_dates) == 7
            seventh_date = wk + timedelta(days=6)

            reg_hours = 0.0
            ot_hours = 0.0
            dt_hours = 0.0

            for d in sorted(days.keys()):
                h = days[d]
                if h <= 0:
                    continue
                if seventh_day_triggered and d == seventh_date:
                    ot_hours += min(h, 8.0)
                    dt_hours += max(0.0, h - 8.0)
                else:
                    reg_hours += min(h, 8.0)
                    ot_hours += max(0.0, min(h, 12.0) - 8.0)
                    dt_hours += max(0.0, h - 12.0)

            if reg_hours > 40.0:
                excess = reg_hours - 40.0
                reg_hours = 40.0
                ot_hours += excess

        # FLSA 29 CFR §778.209 regular rate recalculation when non-discretionary bonus is present
        straight_earnings = total_hours * base_rate + bonus
        regular_rate = (straight_earnings / total_hours) if total_hours > 0 else base_rate
        ot_premium = ot_hours * (regular_rate * 0.5)
        dt_premium = dt_hours * (regular_rate * 1.0)

        regular_pay = reg_hours * base_rate
        ot_pay = ot_hours * base_rate + ot_premium
        dt_pay = dt_hours * base_rate + dt_premium
        gross_pay = straight_earnings + ot_premium + dt_premium

        records.append(
            {
                "employee_id": emp_id,
                "employee_name": emp_name,
                "week_start": wk.isoformat(),
                "jurisdiction": jur.upper(),
                "base_rate": round(base_rate, 2),
                "regular_rate_of_pay": round(regular_rate, 4),
                "bonus": round(bonus, 2),
                "seventh_day_rule_applied": seventh_day_triggered,
                "total_hours": round(total_hours, 2),
                "regular_hours": round(reg_hours, 2),
                "overtime_hours": round(ot_hours, 2),
                "double_time_hours": round(dt_hours, 2),
                "regular_pay": round(regular_pay, 2),
                "overtime_pay": round(ot_pay, 2),
                "double_time_pay": round(dt_pay, 2),
                "gross_pay": round(gross_pay, 2),
            }
        )

    return {
        "jurisdiction": jur.upper(),
        "employee_weeks": len(records),
        "total_hours": round(sum(r["total_hours"] for r in records), 2),
        "total_gross_pay": round(sum(r["gross_pay"] for r in records), 2),
        "records": records,
    }


def parse_commission_tiers(tier_spec: str) -> list[tuple[float, float]]:
    """Parse '0:5,100:8,125:12' -> [(0.0, 5.0), (100.0, 8.0), (125.0, 12.0)]."""
    tiers: list[tuple[float, float]] = []
    for part in tier_spec.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ValueError(f"Invalid tier segment {part!r}; expected 'attainment_pct:rate_pct'")
        thresh_s, rate_s = part.split(":", 1)
        tiers.append((float(thresh_s.strip()), float(rate_s.strip())))
    if not tiers:
        raise ValueError("At least one commission tier is required")
    tiers.sort(key=lambda x: x[0])
    return tiers


def calc_commission(
    quota: float,
    sales: float,
    tiers: Sequence[tuple[float, float]],
    recoverable_draw: float = 0.0,
    rep_name: str = "Sales Rep",
) -> dict[str, Any]:
    if quota <= 0:
        raise ValueError("Quota must be > 0")
    if sales < 0:
        raise ValueError("Sales cannot be negative")

    sorted_tiers = sorted(tiers, key=lambda x: x[0])
    attainment_pct = (sales / quota) * 100.0
    base_rate_pct = sorted_tiers[0][1]

    breakdown: list[dict[str, Any]] = []
    gross_commission = 0.0

    for idx, (lower_pct, rate_pct) in enumerate(sorted_tiers):
        lower_dollars = quota * (lower_pct / 100.0)
        if idx + 1 < len(sorted_tiers):
            upper_pct: Optional[float] = sorted_tiers[idx + 1][0]
            upper_dollars: Optional[float] = quota * (upper_pct / 100.0)
        else:
            upper_pct = None
            upper_dollars = None

        if sales <= lower_dollars:
            band_sales = 0.0
        elif upper_dollars is None:
            band_sales = sales - lower_dollars
        else:
            band_sales = max(0.0, min(sales, upper_dollars) - lower_dollars)

        band_comm = band_sales * (rate_pct / 100.0)
        gross_commission += band_comm
        breakdown.append(
            {
                "tier_range_pct": f"{lower_pct:g}%-{upper_pct:g}%" if upper_pct is not None else f"{lower_pct:g}%+",
                "rate_pct": rate_pct,
                "sales_in_tier": round(band_sales, 2),
                "commission_earned": round(band_comm, 2),
            }
        )

    flat_base_comm = sales * (base_rate_pct / 100.0)
    accelerator_uplift = gross_commission - flat_base_comm
    effective_rate_pct = (gross_commission / sales * 100.0) if sales > 0 else 0.0
    net_payout = max(0.0, gross_commission - recoverable_draw)
    remaining_draw_deficit = max(0.0, recoverable_draw - gross_commission)

    return {
        "rep_name": rep_name,
        "quota": round(quota, 2),
        "sales": round(sales, 2),
        "attainment_pct": round(attainment_pct, 2),
        "gross_commission": round(gross_commission, 2),
        "effective_rate_pct": round(effective_rate_pct, 3),
        "accelerator_uplift": round(accelerator_uplift, 2),
        "recoverable_draw": round(recoverable_draw, 2),
        "net_payout": round(net_payout, 2),
        "remaining_draw_deficit": round(remaining_draw_deficit, 2),
        "brackets": breakdown,
    }


def calc_commission_csv(csv_path: Path, tiers: Sequence[tuple[float, float]]) -> dict[str, Any]:
    reps: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            rep_name = (row.get("rep_name") or row.get("name") or "Rep").strip()
            quota = float(row["quota"])
            sales = float(row.get("sales") or row.get("closed_sales") or 0)
            draw = float(row.get("recoverable_draw") or row.get("draw") or 0)
            reps.append(calc_commission(quota, sales, tiers, recoverable_draw=draw, rep_name=rep_name))
    return {
        "rep_count": len(reps),
        "total_sales": round(sum(r["sales"] for r in reps), 2),
        "total_gross_commission": round(sum(r["gross_commission"] for r in reps), 2),
        "total_net_payout": round(sum(r["net_payout"] for r in reps), 2),
        "reps": reps,
    }


def calc_pto_employee(
    employee_name: str,
    annual_pto_hours: float,
    periods_per_year: int = 26,
    periods_elapsed: int = 26,
    prior_balance_hours: float = 0.0,
    hours_taken: float = 0.0,
    max_cap_hours: Optional[float] = None,
    annual_salary: Optional[float] = None,
    hourly_rate: Optional[float] = None,
) -> dict[str, Any]:
    if periods_per_year <= 0:
        raise ValueError("periods_per_year must be > 0")
    if hourly_rate is None:
        if annual_salary is None:
            raise ValueError("Provide either annual_salary or hourly_rate")
        hourly_rate = annual_salary / 2080.0

    accrual_per_period = annual_pto_hours / periods_per_year
    accrued_ytd = accrual_per_period * periods_elapsed
    uncapped_balance = prior_balance_hours + accrued_ytd - hours_taken
    if max_cap_hours is not None and max_cap_hours > 0 and uncapped_balance > max_cap_hours:
        ending_balance = max_cap_hours
        forfeited_at_cap = uncapped_balance - max_cap_hours
    else:
        ending_balance = uncapped_balance
        forfeited_at_cap = 0.0

    liability_usd = max(0.0, ending_balance) * hourly_rate

    return {
        "employee_name": employee_name,
        "hourly_rate": round(hourly_rate, 2),
        "accrual_per_period_hours": round(accrual_per_period, 4),
        "accrued_ytd_hours": round(accrued_ytd, 2),
        "prior_balance_hours": round(prior_balance_hours, 2),
        "hours_taken": round(hours_taken, 2),
        "ending_balance_hours": round(ending_balance, 2),
        "forfeited_at_cap_hours": round(forfeited_at_cap, 2),
        "accrued_liability_usd": round(liability_usd, 2),
    }


def calc_pto_csv(csv_path: Path) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            sal = float(row["annual_salary"]) if row.get("annual_salary") else None
            hr = float(row["hourly_rate"]) if row.get("hourly_rate") else None
            cap = float(row["max_cap_hours"]) if row.get("max_cap_hours") else None
            rows.append(
                calc_pto_employee(
                    employee_name=(row.get("employee_name") or "Employee").strip(),
                    annual_pto_hours=float(row["annual_pto_hours"]),
                    periods_per_year=int(row.get("periods_per_year") or 26),
                    periods_elapsed=int(row.get("periods_elapsed") or 26),
                    prior_balance_hours=float(row.get("prior_balance_hours") or 0),
                    hours_taken=float(row.get("hours_taken") or 0),
                    max_cap_hours=cap,
                    annual_salary=sal,
                    hourly_rate=hr,
                )
            )
    return {
        "employee_count": len(rows),
        "total_ending_hours": round(sum(r["ending_balance_hours"] for r in rows), 2),
        "total_accrued_liability_usd": round(sum(r["accrued_liability_usd"] for r in rows), 2),
        "employees": rows,
    }


def calc_employer_burden(
    annual_gross: float,
    ss_wage_base: float = 184_500.0,
    suta_rate_pct: float = 3.4,
    suta_wage_base: float = 7_000.0,
    futa_rate_pct: float = 0.6,
    futa_wage_base: float = 7_000.0,
    workers_comp_pct: float = 0.5,
    monthly_benefits: float = 650.0,
    match_401k_pct: float = 4.0,
    paid_days_off: int = 25,
) -> dict[str, Any]:
    if annual_gross <= 0:
        raise ValueError("annual_gross must be > 0")

    ss_tax = min(annual_gross, ss_wage_base) * 0.062
    medicare_tax = annual_gross * 0.0145
    futa_tax = min(annual_gross, futa_wage_base) * (futa_rate_pct / 100.0)
    suta_tax = min(annual_gross, suta_wage_base) * (suta_rate_pct / 100.0)
    workers_comp = annual_gross * (workers_comp_pct / 100.0)
    annual_benefits = monthly_benefits * 12.0
    match_401k = annual_gross * (match_401k_pct / 100.0)

    total_payroll_taxes = ss_tax + medicare_tax + futa_tax + suta_tax + workers_comp
    total_burden = total_payroll_taxes + annual_benefits + match_401k
    fully_loaded = annual_gross + total_burden
    burden_multiplier = fully_loaded / annual_gross
    burden_pct = (total_burden / annual_gross) * 100.0

    productive_hours = max(1.0, 2080.0 - paid_days_off * 8.0)

    return {
        "annual_gross": round(annual_gross, 2),
        "employer_social_security": round(ss_tax, 2),
        "employer_medicare": round(medicare_tax, 2),
        "futa": round(futa_tax, 2),
        "suta": round(suta_tax, 2),
        "workers_comp": round(workers_comp, 2),
        "annual_benefits": round(annual_benefits, 2),
        "employer_401k_match": round(match_401k, 2),
        "total_payroll_taxes": round(total_payroll_taxes, 2),
        "total_employer_burden": round(total_burden, 2),
        "fully_loaded_annual_cost": round(fully_loaded, 2),
        "burden_pct": round(burden_pct, 2),
        "burden_multiplier": round(burden_multiplier, 4),
        "effective_hourly_2080": round(fully_loaded / 2080.0, 2),
        "effective_productive_hourly": round(fully_loaded / productive_hours, 2),
    }


def _money(v: float) -> str:
    return f"${v:,.2f}"


def render_markdown(section: str, data: dict[str, Any]) -> str:
    lines: list[str] = []
    if section == "overtime":
        lines.extend(
            [
                f"# Overtime Payroll Summary ({data['jurisdiction']})",
                "",
                f"- **Employee-Weeks:** {data['employee_weeks']} | **Total Hours:** {data['total_hours']:.2f} | **Total Gross Pay:** {_money(data['total_gross_pay'])}",
                "",
                "| Employee | Week | Reg Hrs | OT 1.5x | DT 2.0x | Bonus | Reg Rate | Gross Pay |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for r in data["records"]:
            lines.append(
                f"| {r['employee_name']} | {r['week_start']} | {r['regular_hours']:.2f} | {r['overtime_hours']:.2f} | {r['double_time_hours']:.2f} | {_money(r['bonus'])} | ${r['regular_rate_of_pay']:.2f} | **{_money(r['gross_pay'])}** |"
            )
    elif section == "commission":
        if "reps" in data:
            lines.extend(
                [
                    "# Sales Commission Payout Summary",
                    "",
                    f"- **Reps:** {data['rep_count']} | **Total Sales:** {_money(data['total_sales'])} | **Gross Commission:** {_money(data['total_gross_commission'])} | **Net Payout:** {_money(data['total_net_payout'])}",
                    "",
                    "| Rep | Quota | Sales | Attainment | Gross Comm | Eff. Rate | Uplift | Draw | Net Payout |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for r in data["reps"]:
                lines.append(
                    f"| {r['rep_name']} | {_money(r['quota'])} | {_money(r['sales'])} | {r['attainment_pct']:.1f}% | {_money(r['gross_commission'])} | {r['effective_rate_pct']:.2f}% | {_money(r['accelerator_uplift'])} | {_money(r['recoverable_draw'])} | **{_money(r['net_payout'])}** |"
                )
        else:
            lines.extend(
                [
                    f"# Sales Commission Breakdown — {data['rep_name']}",
                    "",
                    f"- **Quota:** {_money(data['quota'])} | **Closed Sales:** {_money(data['sales'])} (**{data['attainment_pct']:.1f}%** attainment)",
                    f"- **Gross Commission:** **{_money(data['gross_commission'])}** ({data['effective_rate_pct']:.2f}% effective rate, +{_money(data['accelerator_uplift'])} accelerator uplift)",
                    f"- **Recoverable Draw:** {_money(data['recoverable_draw'])} | **Net Payout:** **{_money(data['net_payout'])}**",
                    "",
                    "| Attainment Tier | Marginal Rate | Sales in Tier | Commission |",
                    "| --- | ---: | ---: | ---: |",
                ]
            )
            for b in data["brackets"]:
                lines.append(
                    f"| {b['tier_range_pct']} | {b['rate_pct']:.2f}% | {_money(b['sales_in_tier'])} | {_money(b['commission_earned'])} |"
                )
    elif section == "pto":
        if "employees" in data:
            lines.extend(
                [
                    "# PTO Accrual & Balance-Sheet Liability",
                    "",
                    f"- **Employees:** {data['employee_count']} | **Total Accrued Hours:** {data['total_ending_hours']:.2f} | **Total Liability:** **{_money(data['total_accrued_liability_usd'])}**",
                    "",
                    "| Employee | Hourly Rate | Accrued YTD | Taken | Ending Bal | Cap Forfeit | Liability |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
                ]
            )
            for e in data["employees"]:
                lines.append(
                    f"| {e['employee_name']} | {_money(e['hourly_rate'])} | {e['accrued_ytd_hours']:.2f} | {e['hours_taken']:.2f} | {e['ending_balance_hours']:.2f} | {e['forfeited_at_cap_hours']:.2f} | **{_money(e['accrued_liability_usd'])}** |"
                )
        else:
            e = data
            lines.extend(
                [
                    f"# PTO Accrual Summary — {e['employee_name']}",
                    "",
                    "| Metric | Value |",
                    "| --- | ---: |",
                    f"| Accrual Per Pay Period | {e['accrual_per_period_hours']:.2f} hrs |",
                    f"| Accrued YTD | {e['accrued_ytd_hours']:.2f} hrs |",
                    f"| Ending PTO Balance | {e['ending_balance_hours']:.2f} hrs |",
                    f"| Forfeited at Cap | {e['forfeited_at_cap_hours']:.2f} hrs |",
                    f"| **Accrued Balance-Sheet Liability** | **{_money(e['accrued_liability_usd'])}** |",
                ]
            )
    elif section == "burden":
        b = data
        lines.extend(
            [
                "# Fully-Loaded Employer Burden Analysis",
                "",
                "| Component | Annual Cost |",
                "| --- | ---: |",
                f"| Gross Base Compensation | {_money(b['annual_gross'])} |",
                f"| Employer Social Security (6.2% capped) | {_money(b['employer_social_security'])} |",
                f"| Employer Medicare (1.45%) | {_money(b['employer_medicare'])} |",
                f"| FUTA (0.6% on first $7k) | {_money(b['futa'])} |",
                f"| SUTA | {_money(b['suta'])} |",
                f"| Workers' Compensation | {_money(b['workers_comp'])} |",
                f"| Employer Benefits (Health/Dental/Vision) | {_money(b['annual_benefits'])} |",
                f"| Employer 401(k) Match | {_money(b['employer_401k_match'])} |",
                f"| **Total Employer Burden** | **{_money(b['total_employer_burden'])} (+{b['burden_pct']:.2f}%)** |",
                f"| **Fully-Loaded Annual Cost** | **{_money(b['fully_loaded_annual_cost'])} ({b['burden_multiplier']:.3f}x)** |",
                f"| Effective Hourly (2,080 hrs / Productive) | {_money(b['effective_hourly_2080'])} / {_money(b['effective_productive_hourly'])} |",
            ]
        )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="payops_cli.py",
        description="Payroll & HR Ops CLI: FLSA/CA overtime, marginal sales commissions, PTO liability, and FICA/FUTA/SUTA burden multipliers.",
    )
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("-o", "--output", help="Output file path (defaults to stdout)")

    sub = parser.add_subparsers(dest="command", required=True)

    p_ot = sub.add_parser("overtime", help="Compute FLSA or California daily/weekly/7th-day overtime from timesheet CSV")
    p_ot.add_argument("csv_path", help="Timesheet CSV file")
    p_ot.add_argument("--jurisdiction", choices=("flsa", "ca"), default="flsa", help="Overtime ruleset (default flsa)")
    p_ot.add_argument("--hourly-rate", type=float, help="Optional hourly rate override")

    p_cm = sub.add_parser("commission", help="Compute tiered marginal sales commissions with accelerators")
    p_cm.add_argument("--csv", dest="csv_path", help="Batch rep attainment CSV")
    p_cm.add_argument("--rep-name", default="Sales Rep")
    p_cm.add_argument("--quota", type=float, help="Target sales quota ($)")
    p_cm.add_argument("--sales", type=float, help="Actual closed sales ($)")
    p_cm.add_argument("--draw", type=float, default=0.0, help="Recoverable draw ($)")
    p_cm.add_argument("--tiers", default="0:5,100:8,125:12", help="Marginal brackets as 'attainment_pct:rate_pct,...'")

    p_pto = sub.add_parser("pto", help="Compute PTO accrual balances and balance-sheet dollar liability")
    p_pto.add_argument("--csv", dest="csv_path", help="Batch employee PTO roster CSV")
    p_pto.add_argument("--name", default="Employee")
    p_pto.add_argument("--annual-salary", type=float)
    p_pto.add_argument("--hourly-rate", type=float)
    p_pto.add_argument("--annual-pto-hours", type=float, default=120.0)
    p_pto.add_argument("--periods-per-year", type=int, default=26)
    p_pto.add_argument("--periods-elapsed", type=int, default=26)
    p_pto.add_argument("--prior-balance", type=float, default=0.0)
    p_pto.add_argument("--hours-taken", type=float, default=0.0)
    p_pto.add_argument("--max-cap", type=float, default=None)

    p_bd = sub.add_parser("burden", help="Compute fully-loaded employer FICA/FUTA/SUTA burden multiplier")
    p_bd.add_argument("--salary", type=float, required=True, help="Annual gross salary ($)")
    p_bd.add_argument("--ss-wage-base", type=float, default=184500.0, help="Social Security OASDI wage cap (default 184500)")
    p_bd.add_argument("--suta-rate", type=float, default=3.4, help="State unemployment rate (%%)")
    p_bd.add_argument("--suta-wage-base", type=float, default=7000.0, help="State unemployment wage base ($)")
    p_bd.add_argument("--workers-comp", type=float, default=0.5, help="Workers' comp rate (%%)")
    p_bd.add_argument("--monthly-benefits", type=float, default=650.0, help="Employer monthly health/benefits ($)")
    p_bd.add_argument("--match-401k", type=float, default=4.0, help="Employer 401(k) match (%%)")
    p_bd.add_argument("--paid-days-off", type=int, default=25, help="Paid holidays + PTO days per year")

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "overtime":
        data = compute_overtime_from_csv(
            Path(args.csv_path),
            jurisdiction=args.jurisdiction,
            hourly_rate_override=args.hourly_rate,
        )
    elif args.command == "commission":
        tiers = parse_commission_tiers(args.tiers)
        if args.csv_path:
            data = calc_commission_csv(Path(args.csv_path), tiers)
        else:
            if args.quota is None or args.sales is None:
                parser.error("Provide --csv or both --quota and --sales")
            data = calc_commission(args.quota, args.sales, tiers, recoverable_draw=args.draw, rep_name=args.rep_name)
    elif args.command == "pto":
        if args.csv_path:
            data = calc_pto_csv(Path(args.csv_path))
        else:
            data = calc_pto_employee(
                employee_name=args.name,
                annual_pto_hours=args.annual_pto_hours,
                periods_per_year=args.periods_per_year,
                periods_elapsed=args.periods_elapsed,
                prior_balance_hours=args.prior_balance,
                hours_taken=args.hours_taken,
                max_cap_hours=args.max_cap,
                annual_salary=args.annual_salary,
                hourly_rate=args.hourly_rate,
            )
    elif args.command == "burden":
        data = calc_employer_burden(
            annual_gross=args.salary,
            ss_wage_base=args.ss_wage_base,
            suta_rate_pct=args.suta_rate,
            suta_wage_base=args.suta_wage_base,
            workers_comp_pct=args.workers_comp,
            monthly_benefits=args.monthly_benefits,
            match_401k_pct=args.match_401k,
            paid_days_off=args.paid_days_off,
        )
    else:
        parser.error("Unknown command")

    out_text = (
        json.dumps(data, indent=2) + "\n"
        if args.format == "json"
        else render_markdown(args.command, data)
    )
    if args.output:
        Path(args.output).write_text(out_text, encoding="utf-8")
    else:
        sys.stdout.write(out_text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
