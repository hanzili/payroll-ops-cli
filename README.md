# payroll-ops-cli

A zero-dependency Python 3 CLI (`payops_cli.py`) for payroll managers, HR ops teams, and finance analysts to compute **FLSA Federal & California daily/weekly/7th-day overtime** from timesheet CSVs, **tiered marginal sales commissions** with accelerators, **PTO accrual balance-sheet liability**, and **fully-loaded employer FICA/FUTA/SUTA burden multipliers**.

> **Need browser-local payroll ops calculators with instant CSV/PDF exports and zero cloud uploads?**
> Try **[PayOpsSheet (`https://payops.hanzilla.co`)](https://payops.hanzilla.co)** — 100% browser-local HR & payroll ops toolkit:
> - [PTO Accrual & Liability Calculator](https://payops.hanzilla.co/pto-accrual-calculator)
> - [Tiered Sales Commission Calculator](https://payops.hanzilla.co/sales-commission-calculator)
> - [FLSA & California Overtime Pay Calculator](https://payops.hanzilla.co/overtime-pay-calculator)

## What It Computes

- **Overtime Payroll (`overtime`):**
  - **FLSA Federal:** `>40 hrs/week` at `1.5×`.
  - **California Labor Code §510 (`--jurisdiction ca`):** Daily `>8 hrs` at `1.5×`, `>12 hrs` at `2.0×`, **7th consecutive workday** in a workweek (first `8 hrs` at `1.5×`, `>8 hrs` at `2.0×`), and weekly `>40` straight-time hours at `1.5×` without pyramiding.
  - Automatic **FLSA 29 CFR §778.209 regular-rate-of-pay recalculation** when non-discretionary bonuses are present in the timesheet CSV.
- **Tiered Marginal Sales Commissions (`commission`):**
  - Bracketed marginal commission tiers (e.g. `0:5,100:8,125:12` — 5% up to 100% quota, 8% from 100–125%, 12% above 125%), accelerator uplift over base rate, effective blended commission rate, and recoverable draw reconciliation for single reps or batch CSVs.
- **PTO Accrual & Balance-Sheet Liability (`pto`):**
  - Computes per-period accruals, YTD accruals, cap forfeitures (`max_cap_hours`), ending balances, and GAAP accrued PTO dollar liability for individuals or team rosters.
- **Employer Burden Multiplier (`burden`):**
  - Models employer Social Security OASDI (`6.2%` up to configurable wage cap), Medicare (`1.45%` uncapped), net FUTA (`0.6%` up to `$7,000`), SUTA, workers' compensation, monthly health/benefits, 401(k) match, burden multiplier (`1.20x+`), and effective productive hourly cost.

## Quick Usage

```bash
# Compute California daily/double-time/7th-day overtime from a timesheet CSV
python3 payops_cli.py overtime samples/timesheet_ca_week.csv --jurisdiction ca

# Compare against Federal FLSA weekly overtime rules
python3 payops_cli.py overtime samples/timesheet_ca_week.csv --jurisdiction flsa

# Compute marginal sales commissions for a team CSV with custom accelerator tiers
python3 payops_cli.py commission \
  --csv samples/sales_team_q4.csv \
  --tiers "0:5,100:8,125:12"

# Calculate company-wide PTO accrual liability from a roster CSV
python3 payops_cli.py pto --csv samples/pto_roster.csv

# Compute fully-loaded employer FICA/FUTA/SUTA burden multiplier (JSON or Markdown)
python3 payops_cli.py burden \
  --salary 100000 --suta-rate 3.4 --monthly-benefits 650 --match-401k 4.0
```

### Sample California Overtime Output

```markdown
# Overtime Payroll Summary (CA)

- **Employee-Weeks:** 2 | **Total Hours:** 93.50 | **Total Gross Pay:** $3,233.04

| Employee | Week | Reg Hrs | OT 1.5x | DT 2.0x | Bonus | Reg Rate | Gross Pay |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Maya Lin | 2026-11-09 | 40.00 | 6.00 | 1.50 | $0.00 | $32.00 | **$1,664.00** |
| Carlos Vega | 2026-11-09 | 36.00 | 8.00 | 2.00 | $100.00 | $30.17 | **$1,569.04** |
```

## Running Tests

```bash
python3 -m unittest
```

## License

MIT — see [LICENSE](LICENSE).
