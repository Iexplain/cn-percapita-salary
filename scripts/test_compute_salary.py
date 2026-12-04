#!/usr/bin/env python3
"""compute_salary.py 的单元测试。运行：python3 -m unittest test_compute_salary -v"""
import unittest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from compute_salary import (
    income_tax,
    bonus_tax,
    parse_amount,
    accrual_payroll,
    headcount,
    per_capita,
    parse_ratio,
    estimate_net,
    compute_period,
    compute_trend,
    Period,
    Options,
    run,
    EXAMPLE,
)


class TestIncomeTax(unittest.TestCase):
    def test_zero_and_negative(self):
        self.assertEqual(income_tax(0), 0)
        self.assertEqual(income_tax(-5000), 0)

    def test_bracket_boundaries(self):
        self.assertAlmostEqual(income_tax(36000), 1080, places=2)
        self.assertAlmostEqual(income_tax(36000.01), 1080.001, places=2)
        self.assertAlmostEqual(income_tax(144000), 11880, places=2)
        self.assertAlmostEqual(income_tax(300000), 43080, places=2)

    def test_top_bracket(self):
        self.assertAlmostEqual(income_tax(1_000_000), 268080, places=2)


class TestBonusTax(unittest.TestCase):
    def test_zero(self):
        self.assertEqual(bonus_tax(0), 0)

    def test_first_bracket(self):
        # 36000 奖金，月均 3000，适用 3%
        self.assertAlmostEqual(bonus_tax(36000), 1080, places=2)

    def test_cliff_effect(self):
        # 年终奖临界点：多 1 元跨档，税负跳升
        self.assertGreater(bonus_tax(36001), bonus_tax(36000) + 2000)


class TestParseAmount(unittest.TestCase):
    def test_plain_number(self):
        self.assertEqual(parse_amount(1000, "yuan"), 1000)
        self.assertEqual(parse_amount("1000", "yuan"), 1000)

    def test_yi_suffix_to_yuan(self):
        self.assertAlmostEqual(parse_amount("19.6亿", "yuan"), 1.96e9)

    def test_yi_suffix_to_wan(self):
        self.assertAlmostEqual(parse_amount("19.6亿", "wan"), 196000.0)

    def test_wan_suffix_to_wan(self):
        self.assertAlmostEqual(parse_amount("500万", "wan"), 500.0)

    def test_comma_and_yuan_suffix(self):
        self.assertAlmostEqual(parse_amount("1,234.5元", "yuan"), 1234.5)

    def test_none(self):
        self.assertIsNone(parse_amount(None, "yuan"))


class TestAccrualPayroll(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(accrual_payroll(100, 10, 15), 105)

    def test_without_payable(self):
        self.assertEqual(accrual_payroll(100), 100)

    def test_decrease_in_payable(self):
        self.assertEqual(accrual_payroll(100, 20, 15), 95)

    def test_none_cash_raises(self):
        with self.assertRaises(ValueError):
            accrual_payroll(None)


class TestHeadcount(unittest.TestCase):
    def test_average(self):
        self.assertEqual(headcount(100, 120), 110)

    def test_single_point(self):
        self.assertEqual(headcount(None, 100), 100)
        self.assertEqual(headcount(100, None), 100)

    def test_missing_raises(self):
        with self.assertRaises(ValueError):
            headcount(None, None)


class TestPerCapita(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(per_capita(1000, 100), 10)

    def test_zero_headcount_raises(self):
        with self.assertRaises(ValueError):
            per_capita(1000, 0)


class TestParseRatio(unittest.TestCase):
    def test_percent_string(self):
        self.assertEqual(parse_ratio("18%", 1000), 180)

    def test_absolute_amount(self):
        self.assertEqual(parse_ratio(180, 1000), 180)

    def test_none(self):
        self.assertIsNone(parse_ratio(None, 1000))


class TestNetEstimate(unittest.TestCase):
    def test_range_ordering(self):
        r = estimate_net(200000, Options())
        self.assertLessEqual(r["net_low"], r["net"])
        self.assertLessEqual(r["net"], r["net_high"])

    def test_separate_bonus_tax_is_lighter(self):
        sep = estimate_net(300000, Options(separate_bonus_tax=True))
        merged = estimate_net(300000, Options(separate_bonus_tax=False))
        self.assertGreater(sep["net"], merged["net"])

    def test_special_deductions_raise_net(self):
        a = estimate_net(200000, Options())
        b = estimate_net(200000, Options(special_deductions=24000))
        self.assertGreater(b["net"], a["net"])

    def test_social_base_cap_raises_net(self):
        # 缴费基数封顶后个人扣缴减少，到手应增加
        a = estimate_net(1_000_000, Options())
        b = estimate_net(1_000_000, Options(social_base_cap=400_000))
        self.assertGreater(b["net"], a["net"])


class TestComputePeriod(unittest.TestCase):
    def base(self, **kw):
        d = dict(
            year=2024,
            cash_paid_to_employees=1000,
            payable_begin=100,
            payable_end=120,
            headcount_begin=1000,
            headcount_end=1100,
        )
        d.update(kw)
        return Period(**d)

    def test_full_confidence(self):
        r = compute_period(self.base(), Options())
        self.assertEqual(r["confidence"], "high")
        self.assertEqual(r["payroll_total"], 1020)
        self.assertEqual(r["headcount"], 1050)
        self.assertAlmostEqual(r["per_capita_cost"], 1020 / 1050)

    def test_payroll_total_direct_input(self):
        p = Period(payroll_total=2000, headcount_begin=900, headcount_end=1100)
        r = compute_period(p, Options())
        self.assertEqual(r["payroll_source"], "附注本期增加额")
        self.assertEqual(r["payroll_total"], 2000)
        self.assertAlmostEqual(r["per_capita_cost"], 2.0)

    def test_direct_input_beats_cash(self):
        p = Period(payroll_total=2000, cash_paid_to_employees=1500,
                   headcount_end=1000)
        r = compute_period(p, Options())
        self.assertEqual(r["payroll_total"], 2000)

    def test_contractor_cost_removed(self):
        p = self.base(contractor_cost=200)
        r = compute_period(p, Options())
        self.assertEqual(r["formal_payroll"], 820)
        self.assertAlmostEqual(r["per_capita_cost"], 820 / 1050)

    def test_contractor_count_adds_workforce(self):
        p = self.base(contractor_count=300)
        r = compute_period(p, Options())
        self.assertEqual(r["total_workforce"], 1350)
        self.assertAlmostEqual(r["per_capita_cost_all"], 1020 / 1350)
        self.assertLess(r["per_capita_cost_all"], r["per_capita_cost"])

    def test_missing_contractor_warns(self):
        r = compute_period(self.base(), Options())
        self.assertTrue(any("劳务派遣" in w for w in r["warnings"]))

    def test_housing_fund_split(self):
        p = self.base(employer_social_insurance=200, employer_housing_fund=120)
        r = compute_period(p, Options())
        self.assertEqual(r["employer_housing_fund"], 120)
        self.assertAlmostEqual(r["housing_fund_ratio"], 120 / 1020)

    def test_combined_si_hf_warns_about_split(self):
        p = self.base(employer_si_hf="20%")
        r = compute_period(p, Options())
        self.assertTrue(any("未拆分" in w for w in r["warnings"]))

    def test_pretax_and_net_range(self):
        p = self.base(employer_si_hf="20%")
        r = compute_period(p, Options())
        self.assertAlmostEqual(r["pretax_wage_pool"], 816)
        self.assertLessEqual(r["per_capita_net_low"], r["per_capita_net"])
        self.assertLessEqual(r["per_capita_net"], r["per_capita_net_high"])

    def test_assumed_employer_ratio_warns(self):
        r = compute_period(self.base(), Options(assume_employer_ratio=0.18))
        self.assertTrue(any("估算" in w for w in r["warnings"]))

    def test_missing_payable_low_confidence(self):
        # 现金口径 + 单一人数点 → low
        p = Period(cash_paid_to_employees=1000, headcount_end=1000)
        r = compute_period(p, Options())
        self.assertEqual(r["confidence"], "low")
        self.assertTrue(any("应付职工薪酬" in w for w in r["warnings"]))

    def test_cash_only_both_headcount_medium(self):
        p = Period(cash_paid_to_employees=1000,
                   headcount_begin=900, headcount_end=1100)
        r = compute_period(p, Options())
        self.assertEqual(r["confidence"], "medium")

    def test_headcount_jump_warns(self):
        p = self.base(headcount_begin=1000, headcount_end=1600)
        r = compute_period(p, Options())
        self.assertTrue(any("并表" in w for w in r["warnings"]))

    def test_negative_profit(self):
        p = self.base(net_profit=-50)
        r = compute_period(p, Options())
        self.assertNotIn("cost_to_profit", r)
        self.assertTrue(any("净利润为负" in w for w in r["warnings"]))

    def test_profit_metrics(self):
        p = self.base(net_profit=525)
        r = compute_period(p, Options())
        self.assertAlmostEqual(r["profit_per_capita"], 0.5)
        self.assertAlmostEqual(r["cost_to_profit"], (1020 / 1050) / 0.5)

    def test_exclude_executives(self):
        p = self.base(exec_pay=20, exec_count=10)
        r = compute_period(p, Options())
        self.assertAlmostEqual(r["ordinary_per_capita_cost"], (1020 - 20) / (1050 - 10))

    def test_public_institution_warns(self):
        p = self.base(entity_type="public_institution")
        r = compute_period(p, Options())
        self.assertTrue(any("事业单位" in w for w in r["warnings"]))

    def test_unit_sanity_warning(self):
        p = self.base(cash_paid_to_employees=1_000_000_000,
                      payable_begin=0, payable_end=0)
        r = compute_period(p, Options(unit="wan"))
        self.assertTrue(any("单位" in w for w in r["warnings"]))

    def test_zero_headcount_raises(self):
        p = Period(cash_paid_to_employees=1000, headcount_end=0)
        with self.assertRaises(ValueError):
            compute_period(p, Options())

    def test_missing_payroll_raises(self):
        p = Period(headcount_end=100)
        with self.assertRaises(ValueError):
            compute_period(p, Options())


class TestTrend(unittest.TestCase):
    def test_cagr(self):
        res = [
            {"year": 2022, "per_capita_cost": 100.0},
            {"year": 2024, "per_capita_cost": 121.0},
        ]
        t = compute_trend(res)
        self.assertEqual(t["span"], "2022-2024")
        self.assertAlmostEqual(t["cagr"], 0.1, places=4)
        self.assertAlmostEqual(t["change"], 0.21, places=4)

    def test_single_point_returns_empty(self):
        self.assertEqual(compute_trend([{"year": 2024, "per_capita_cost": 100.0}]), {})


class TestRunEndToEnd(unittest.TestCase):
    def test_two_periods(self):
        cfg = {
            "company": "测试",
            "unit": "wan",
            "assume_employer_ratio": 0.18,
            "periods": [
                {"year": 2023, "cash_paid_to_employees": 180000.0,
                 "payable_begin": 12000.0, "payable_end": 14000.0,
                 "headcount_begin": 9200, "headcount_end": 9400},
                {"year": 2024, "cash_paid_to_employees": 196000.0,
                 "payable_begin": 14000.0, "payable_end": 16000.0,
                 "headcount_begin": 9400, "headcount_end": 9800},
            ],
        }
        out = run(cfg)
        self.assertEqual(len(out["results"]), 2)
        self.assertGreater(out["results"][1]["per_capita_cost"],
                           out["results"][0]["per_capita_cost"])
        self.assertIn("cagr", out["trend"])

    def test_example_config_runs(self):
        out = run(EXAMPLE)
        self.assertEqual(len(out["results"]), 2)
        r = out["results"][1]
        self.assertIn("housing_fund_ratio", r)
        self.assertIn("per_capita_net_low", r)
        self.assertEqual(r["confidence"], "high")


if __name__ == "__main__":
    unittest.main(verbosity=2)
