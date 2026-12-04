#!/usr/bin/env python3
"""人均薪酬测算器（中国企业，尤其央企/国企/上市公司）。

把年报三张表里的几个科目，还原成三个不同口径的数字：

    人均人力成本  —— 公司为一个员工总共花了多少钱（含单位缴社保公积金）
    人均税前工资  —— 扣掉单位缴社保公积金和企业年金后，员工账面工资
    人均到手      —— 再扣个人社保公积金和个税后的现金

用法：
    python3 compute_salary.py --config data.json
    python3 compute_salary.py --cash 120 --begin 8 --end 10 --hc 10000 --unit wan
    python3 compute_salary.py --example > data.json

配置格式见 --example。所有金额须同一单位（元或万元），用 --unit 声明。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------- 个税

# 综合所得年度税率表：(级距上限, 税率, 速算扣除数)
IIT_BRACKETS = [
    (36_000, 0.03, 0),
    (144_000, 0.10, 2_520),
    (300_000, 0.20, 16_920),
    (420_000, 0.25, 31_920),
    (660_000, 0.30, 52_920),
    (960_000, 0.35, 85_920),
    (float("inf"), 0.45, 181_920),
]

DEFAULT_DEDUCTION = 0.225   # 个人社保约 10.5% + 公积金 12%
DEFAULT_THRESHOLD = 60_000  # 年度基本减除费用


def income_tax(taxable_annual: float) -> float:
    """按综合所得年度税率表计算个税。taxable_annual 为应纳税所得额。"""
    if taxable_annual <= 0:
        return 0.0
    for upper, rate, quick in IIT_BRACKETS:
        if taxable_annual <= upper:
            return taxable_annual * rate - quick
    return 0.0


# ---------------------------------------------------------------- 核心公式


def accrual_payroll(cash_paid: float, payable_begin: float = 0.0,
                    payable_end: float = 0.0) -> float:
    """收付实现制 → 权责发生制：现金支出 + 应付职工薪酬净增。"""
    if cash_paid is None:
        raise ValueError("缺少『支付给职工以及为职工支付的现金』")
    return float(cash_paid) + float(payable_end or 0) - float(payable_begin or 0)


def headcount(begin: float | None = None, end: float | None = None) -> float:
    """人数口径：两端都有取平均，只有一个用那一个。"""
    if begin is None and end is None:
        raise ValueError("缺少员工人数")
    if begin is None:
        return float(end)
    if end is None:
        return float(begin)
    return (float(begin) + float(end)) / 2


def per_capita(total: float, hc: float) -> float:
    if hc is None or hc <= 0:
        raise ValueError(f"员工人数必须为正数，当前为 {hc}")
    return total / hc


def parse_ratio(value: float | str | None, base: float) -> float | None:
    """接受金额或百分比字符串（'18%'），统一换算成金额。"""
    if value is None:
        return None
    if isinstance(value, str) and value.strip().endswith("%"):
        return base * float(value.strip().rstrip("%")) / 100
    return float(value)


# ---------------------------------------------------------------- 单期测算


@dataclass
class Options:
    unit: str = "yuan"                      # yuan | wan
    employee_deduction_rate: float = DEFAULT_DEDUCTION
    tax_threshold: float = DEFAULT_THRESHOLD
    assume_employer_ratio: float | None = None   # 无明细时按此比例估算单位缴社保公积金


@dataclass
class Period:
    year: int | None = None
    cash_paid_to_employees: float | None = None
    payable_begin: float | None = None
    payable_end: float | None = None
    headcount_begin: float | None = None
    headcount_end: float | None = None
    employer_si_hf: float | str | None = None
    enterprise_annuity: float | None = None
    revenue: float | None = None
    net_profit: float | None = None
    exec_pay: float | None = None
    exec_count: int | None = None


def compute_period(p: Period, opt: Options) -> dict[str, Any]:
    out: dict[str, Any] = {
        "year": p.year,
        "unit": opt.unit,
        "warnings": [],
        "confidence": "low",
    }
    w = out["warnings"]

    payroll = accrual_payroll(p.cash_paid_to_employees,
                              p.payable_begin, p.payable_end)
    hc = headcount(p.headcount_begin, p.headcount_end)

    out["payroll_total"] = payroll
    out["headcount"] = hc
    out["per_capita_cost"] = per_capita(payroll, hc)

    # --- 置信度
    has_begin_payable = p.payable_begin is not None
    has_end_payable = p.payable_end is not None
    has_begin_hc = p.headcount_begin is not None
    has_end_hc = p.headcount_end is not None
    if has_begin_payable and has_end_payable and has_begin_hc and has_end_hc:
        out["confidence"] = "high"
    elif (has_begin_payable or has_end_payable) and (has_begin_hc or has_end_hc):
        out["confidence"] = "medium"
    else:
        out["confidence"] = "low"

    if not (has_begin_payable or has_end_payable):
        w.append("无应付职工薪酬期初期末数：仅现金口径，跨年奖金多的公司会低估")
    if not (has_begin_hc and has_end_hc):
        w.append("人数只有单一时点：并表或裁员的年份误差较大")

    # --- 人数变动异常（合并范围变化信号）
    if has_begin_hc and has_end_hc and p.headcount_begin:
        chg = (p.headcount_end - p.headcount_begin) / p.headcount_begin
        out["headcount_change"] = chg
        if abs(chg) > 0.2:
            w.append(f"员工人数变动 {chg:+.1%}：可能含并表/剥离，人均口径不可比")

    # --- 税前工资池
    si_hf = parse_ratio(p.employer_si_hf, payroll)
    if si_hf is None and opt.assume_employer_ratio is not None:
        si_hf = payroll * opt.assume_employer_ratio
        w.append(f"单位缴社保公积金按 {opt.assume_employer_ratio:.0%} 估算，非报表数")
    annuity = float(p.enterprise_annuity or 0)

    if si_hf is not None:
        pretax_pool = payroll - si_hf - annuity
        out["employer_si_hf"] = si_hf
        out["enterprise_annuity"] = annuity
        out["pretax_wage_pool"] = pretax_pool
        out["per_capita_pretax"] = per_capita(pretax_pool, hc)
        pc_pretax = out["per_capita_pretax"]
        after_deduction = pc_pretax * (1 - opt.employee_deduction_rate)
        taxable = after_deduction - opt.tax_threshold
        out["per_capita_net"] = after_deduction - income_tax(taxable)
        out["per_capita_tax"] = income_tax(taxable)
    else:
        w.append("未提供单位缴社保公积金：只能给人力成本，无法还原税前工资与到手")

    # --- 效益指标
    if p.revenue:
        out["payroll_revenue_ratio"] = payroll / p.revenue
    if p.net_profit is not None:
        out["profit_per_capita"] = p.net_profit / hc
        if p.net_profit > 0:
            out["cost_to_profit"] = out["per_capita_cost"] / out["profit_per_capita"]
        else:
            w.append("净利润为负：人均创利与性价比指标不适用")

    # --- 剔除高管
    if p.exec_pay is not None and p.exec_count and p.exec_count < hc:
        ordinary_hc = hc - p.exec_count
        ordinary_payroll = payroll - float(p.exec_pay)
        out["ordinary_per_capita_cost"] = per_capita(ordinary_payroll, ordinary_hc)

    # --- 异常值
    pc = out["per_capita_cost"]
    low, high = (5, 200) if opt.unit == "wan" else (50_000, 2_000_000)
    if not (low <= pc <= high):
        w.append(f"人均 {pc:,.0f}{opt.unit} 超出合理区间，请确认金额单位")

    return out


# ---------------------------------------------------------------- 多期与趋势


def compute_trend(results: list[dict]) -> dict[str, Any]:
    pts = [(r["year"], r["per_capita_cost"]) for r in results if r.get("year")]
    if len(pts) < 2:
        return {}
    pts.sort()
    (y0, v0), (y1, v1) = pts[0], pts[-1]
    years = y1 - y0
    cagr = (v1 / v0) ** (1 / years) - 1 if v0 > 0 and years > 0 else None
    return {
        "span": f"{y0}-{y1}",
        "first": v0,
        "last": v1,
        "cagr": cagr,
        "change": (v1 - v0) / v0 if v0 else None,
    }


def run(cfg: dict) -> dict:
    opt = Options(
        unit=cfg.get("unit", "yuan"),
        employee_deduction_rate=cfg.get("employee_deduction_rate", DEFAULT_DEDUCTION),
        tax_threshold=cfg.get("tax_threshold", DEFAULT_THRESHOLD),
        assume_employer_ratio=cfg.get("assume_employer_ratio"),
    )
    periods = [Period(**p) for p in cfg["periods"]]
    results = [compute_period(p, opt) for p in periods]
    return {
        "company": cfg.get("company", ""),
        "unit": opt.unit,
        "results": results,
        "trend": compute_trend(results),
    }


# ---------------------------------------------------------------- 输出


def fmt(v: float | None, unit: str, money: bool = True) -> str:
    if v is None:
        return "—"
    if not money:
        return f"{v:.4f}"
    if unit == "wan":
        return f"{v:,.1f} 万元"
    return f"{v:,.0f} 元"


def render(res: dict) -> str:
    unit = res["unit"]
    lines = [f"公司：{res['company'] or '（未填写）'}    金额单位：{'万元' if unit == 'wan' else '元'}"]
    for r in res["results"]:
        lines.append("")
        lines.append(f"=== {r['year'] or ''} 年度 ===")
        lines.append(f"  薪酬总额（权责发生制）  {fmt(r['payroll_total'], unit)}")
        lines.append(f"  员工人数（口径内）      {r['headcount']:,.0f} 人")
        lines.append(f"  人均人力成本            {fmt(r['per_capita_cost'], unit)}")
        if "per_capita_pretax" in r:
            lines.append(f"  人均税前工资            {fmt(r['per_capita_pretax'], unit)}")
            lines.append(f"  人均到手（估）          {fmt(r['per_capita_net'], unit)}")
        if "profit_per_capita" in r:
            lines.append(f"  人均创利                {fmt(r['profit_per_capita'], unit)}")
        if "cost_to_profit" in r:
            lines.append(f"  人均薪酬/人均创利       {r['cost_to_profit']:.2f}")
        if "ordinary_per_capita_cost" in r:
            lines.append(f"  剔除高管后人均成本      {fmt(r['ordinary_per_capita_cost'], unit)}")
        lines.append(f"  数据置信度              {r['confidence']}")
        for w in r["warnings"]:
            lines.append(f"  ! {w}")
    t = res.get("trend") or {}
    if t:
        lines.append("")
        lines.append(f"=== 趋势 {t['span']} ===")
        lines.append(f"  人均人力成本 {fmt(t['first'], unit)} → {fmt(t['last'], unit)}"
                     f"（累计 {t['change']:+.1%}）")
        if t.get("cagr") is not None:
            lines.append(f"  年复合增速 {t['cagr']:+.1%}")
    return "\n".join(lines)


EXAMPLE = {
    "company": "示例：某上市央企",
    "unit": "wan",
    "employee_deduction_rate": 0.225,
    "assume_employer_ratio": 0.18,
    "periods": [
        {
            "year": 2023,
            "cash_paid_to_employees": 180000.0,
            "payable_begin": 12000.0,
            "payable_end": 14000.0,
            "headcount_begin": 9200,
            "headcount_end": 9400,
            "enterprise_annuity": 2000.0,
            "revenue": 1200000.0,
            "net_profit": 60000.0,
        },
        {
            "year": 2024,
            "cash_paid_to_employees": 196000.0,
            "payable_begin": 14000.0,
            "payable_end": 16000.0,
            "headcount_begin": 9400,
            "headcount_end": 9800,
            "enterprise_annuity": 2400.0,
            "revenue": 1280000.0,
            "net_profit": 72000.0,
        },
    ],
}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="计算企业人均薪酬")
    ap.add_argument("--config", help="JSON 配置文件")
    ap.add_argument("--example", action="store_true", help="打印示例配置")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--company", default="")
    ap.add_argument("--cash", type=float, help="支付给职工以及为职工支付的现金")
    ap.add_argument("--begin", type=float, help="期初应付职工薪酬")
    ap.add_argument("--end", type=float, help="期末应付职工薪酬")
    ap.add_argument("--hc", type=float, help="员工人数")
    ap.add_argument("--hc-begin", type=float)
    ap.add_argument("--hc-end", type=float)
    ap.add_argument("--unit", default="yuan", choices=["yuan", "wan"])
    ap.add_argument("--employer-ratio", type=float, help="单位缴社保公积金占比，如 0.18")
    args = ap.parse_args(argv)

    if args.example:
        print(json.dumps(EXAMPLE, ensure_ascii=False, indent=2))
        return 0

    if args.config:
        cfg = json.load(open(args.config, encoding="utf-8"))
    elif args.cash is not None:
        cfg = {
            "company": args.company,
            "unit": args.unit,
            "assume_employer_ratio": args.employer_ratio,
            "periods": [{
                "cash_paid_to_employees": args.cash,
                "payable_begin": args.begin,
                "payable_end": args.end,
                "headcount_begin": args.hc_begin,
                "headcount_end": args.hc_end,
            }],
        }
        if args.hc is not None:
            cfg["periods"][0]["headcount_end"] = args.hc
    else:
        ap.error("需要 --config 或 --cash")

    res = run(cfg)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
