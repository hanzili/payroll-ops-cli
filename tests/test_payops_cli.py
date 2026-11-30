import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import unittest

import payops_cli as po


SAMPLES = Path(__file__).resolve().parent.parent / "samples"
TIMESHEET_CSV = SAMPLES / "timesheet_ca_week.csv"
SALES_CSV = SAMPLES / "sales_team_q4.csv"
PTO_CSV = SAMPLES / "pto_roster.csv"


class TestPayOpsCli(unittest.TestCase):
    def test_flsa_vs_california_overtime_and_7th_day_and_bonus_regular_rate(self) -> None:
        flsa = po.compute_overtime_from_csv(TIMESHEET_CSV, jurisdiction="flsa")
        ca = po.compute_overtime_from_csv(TIMESHEET_CSV, jurisdiction="ca")

        maya_flsa = [r for r in flsa["records"] if r["employee_id"] == "E101"][0]
        maya_ca = [r for r in ca["records"] if r["employee_id"] == "E101"][0]

        # Maya: 8 + 10 + 13.5 + 8 + 8 = 47.5h @ $32/hr
        self.assertEqual(maya_flsa["regular_hours"], 40.0)
        self.assertEqual(maya_flsa["overtime_hours"], 7.5)
        self.assertEqual(maya_flsa["double_time_hours"], 0.0)
        self.assertAlmostEqual(maya_flsa["gross_pay"], 40 * 32 + 7.5 * 48, places=2)

        # Under CA §510: Mon 8, Tue 8+2ot, Wed 8+4ot+1.5dt, Thu 8, Fri 8 => 40 reg, 6 ot, 1.5 dt
        self.assertEqual(maya_ca["regular_hours"], 40.0)
        self.assertEqual(maya_ca["overtime_hours"], 6.0)
        self.assertEqual(maya_ca["double_time_hours"], 1.5)
        self.assertAlmostEqual(maya_ca["gross_pay"], 40 * 32 + 6 * 48 + 1.5 * 64, places=2)

        # Carlos: 6 days x 6h = 36h + 7th consecutive day 10h = 46h @ $28/hr + $100 bonus
        carlos_ca = [r for r in ca["records"] if r["employee_id"] == "E102"][0]
        self.assertTrue(carlos_ca["seventh_day_rule_applied"])
        self.assertEqual(carlos_ca["regular_hours"], 36.0)
        self.assertEqual(carlos_ca["overtime_hours"], 8.0)
        self.assertEqual(carlos_ca["double_time_hours"], 2.0)
        # Regular rate with $100 bonus = (46 * 28 + 100) / 46 = 1388 / 46 = 30.173913...
        expected_reg_rate = (46 * 28 + 100) / 46
        expected_gross = 1388 + 8 * 0.5 * expected_reg_rate + 2 * 1.0 * expected_reg_rate
        self.assertAlmostEqual(carlos_ca["gross_pay"], expected_gross, places=2)

    def test_tiered_marginal_commissions_and_draw(self) -> None:
        tiers = po.parse_commission_tiers("0:5,100:8,125:12")
        res = po.calc_commission(quota=100_000, sales=145_000, tiers=tiers, recoverable_draw=2_000, rep_name="Devon")
        # 100k*5% + 25k*8% + 20k*12% = 5000 + 2000 + 2400 = 9400
        self.assertEqual(res["attainment_pct"], 145.0)
        self.assertEqual(res["gross_commission"], 9400.0)
        self.assertEqual(res["accelerator_uplift"], 2150.0)
        self.assertEqual(res["net_payout"], 7400.0)

        team = po.calc_commission_csv(SALES_CSV, tiers)
        self.assertEqual(team["rep_count"], 3)
        self.assertEqual(team["reps"][0]["gross_commission"], 9400.0)

    def test_pto_accrual_caps_and_liability(self) -> None:
        roster = po.calc_pto_csv(PTO_CSV)
        self.assertEqual(roster["employee_count"], 3)
        # Devon Brooks: 110 prior + (160/26)*18 (=110.7692) - 12 taken = 208.7692 -> capped at 180!
        devon = [e for e in roster["employees"] if e["employee_name"] == "Devon Brooks"][0]
        self.assertEqual(devon["ending_balance_hours"], 180.0)
        self.assertGreater(devon["forfeited_at_cap_hours"], 28.0)
        self.assertAlmostEqual(devon["accrued_liability_usd"], 180.0 * (115_000 / 2080.0), places=2)

    def test_employer_burden_multiplier_and_oasdi_cap(self) -> None:
        # Standard earner under SS cap
        b1 = po.calc_employer_burden(
            annual_gross=100_000,
            ss_wage_base=184_500,
            suta_rate_pct=3.4,
            suta_wage_base=7_000,
            workers_comp_pct=0.5,
            monthly_benefits=650,
            match_401k_pct=4.0,
        )
        # SS 6200 + Med 1450 + FUTA 42 + SUTA 238 + WC 500 + Benefits 7800 + 401k 4000 = 20,230
        self.assertEqual(b1["employer_social_security"], 6200.0)
        self.assertEqual(b1["futa"], 42.0)
        self.assertEqual(b1["suta"], 238.0)
        self.assertEqual(b1["total_employer_burden"], 20230.0)
        self.assertAlmostEqual(b1["burden_multiplier"], 1.2023, places=4)

        # High earner above OASDI cap ($250k -> SS capped at 184,500 * 6.2% = 11,439)
        b2 = po.calc_employer_burden(annual_gross=250_000, ss_wage_base=184_500)
        self.assertEqual(b2["employer_social_security"], 11439.0)
        self.assertEqual(b2["employer_medicare"], 3625.0)

    def test_cli_json_outputs(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = po.main(["--format", "json", "overtime", str(TIMESHEET_CSV), "--jurisdiction", "ca"])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["jurisdiction"], "CA")
        self.assertEqual(data["employee_weeks"], 2)


if __name__ == "__main__":
    unittest.main()
