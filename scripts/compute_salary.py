#!/usr/bin/env python3
"""人均薪酬测算器（中国企业，尤其央企/国企/上市公司）。

把年报三张表里的几个科目，还原成三个不同口径的数字：

    人均人力成本  —— 公司为一个员工总共花了多少钱（含单位缴社保公积金）
    人均税前工资  —— 扣掉单位缴社保公积金和企业年金后，员工账面工资
    人均到手      —— 再扣个人社保公积金和个税后的现金（给区间，不给单点）

用法：
    python3 compute_salary.py --config data.json
    python3 compute_salary.py --cash 19.6亿 --begin 1.4亿 --end 1.6亿 --hc 9600
    python3 compute_salary.py --payroll-total 19.8亿 --hc-begin 9400 --hc-end 9800
    python3 compute_salary.py --example > data.json

所有金额须同一单位（元或万元），用 --unit 声明。也可带 亿/万 后缀直接写。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from typing import Any

# ---------------------------------------------------------------- 税率表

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

# 全年一次性奖金单独计税：按月换算后适用，速算扣除数取月度表
BONUS_BRACKETS = [
    (3_000, 0.03, 0),
    (12_000, 0.10, 210),
    (25_000, 0.20, 1_410),
    (35_000, 0.25, 2_660),
    (55_000, 0.30, 4_410),
    (80_000, 0.35, 7_160),
    (float("inf"), 0.45, 15_160),
]

DEFAULT_SOCIAL_RATE = 0.105   # 个人养老 8% + 医疗 2% + 失业 0.5%
DEFAULT_HOUSING_RATE = 0.12   # 个人住房公积金
DEFAULT_THRESHOLD = 60_000    # 年度基本减除费用


def income_tax(taxable_annual: float) -> float:
    """综合所得年度个税。"""
    if taxable_annual <= 0:
        return 0.0
    for upper, rate, quick in IIT_BRACKETS:
        if taxable_annual <= upper:
            return taxable_annual * rate - quick
    return 0.0


def bonus_tax(bonus: float) -> float:
    """全年一次性奖金单独计税。bonus 为奖金全额。"""
    if bonus <= 0:
        return 0.0
    monthly = bonus / 12
    for upper, rate, quick in BONUS_BRACKETS:
        if monthly <= upper:
            return bonus * rate - quick
    return 0.0


# ---------------------------------------------------------------- 单位解析


def parse_amount(value: float | str | None, unit: str = "yuan") -> float | None:
    """接受数字或带 亿/万/元 后缀的字符串，统一到指定单位。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip().replace(",", "").replace("人民币", "").replace("元", "")
    mult_yuan = 1.0
    if s.endswith("亿"):
        mult_yuan, s = 1e8, s[:-1]
    elif s.endswith("万"):
        mult_yuan, s = 1e4, s[:-1]
    num = float(s)
    if mult_yuan == 1.0:
        return num                      # 无后缀，按声明的 unit
    yuan = round(num * mult_yuan, 2)    # 抹掉浮点尾差
    return yuan / 1e4 if unit == "wan" else yuan


def parse_ratio(value: float | str | None, base: float) -> float | None:
    """接受金额或百分比字符串（'18%'），统一换算成金额。"""
    if value is None:
        return None
    if isinstance(value, str) and value.strip().endswith("%"):
        return base * float(value.strip().rstrip("%")) / 100
    return float(value)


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


# ---------------------------------------------------------------- 到手估算


def _net_for_bonus_share(pretax: float, bonus_share: float, opt: "Options") -> float:
    bonus = pretax * bonus_share
    salary = pretax - bonus
    # 社保公积金缴费基数有上限（社平工资 300%），超过部分不计基数
    base = min(pretax, opt.social_base_cap) if opt.social_base_cap else pretax
    deduction = base * (opt.employee_social_rate + opt.employee_housing_rate)
    taxable_salary = salary - deduction - opt.tax_threshold - opt.special_deductions
    tax_salary = income_tax(taxable_salary)

    if bonus <= 0:
        tax_bonus = 0.0
    elif opt.separate_bonus_tax:
        tax_bonus = bonus_tax(bonus)
    else:
        combined = income_tax(taxable_salary + bonus)
        tax_bonus = combined - tax_salary

    return pretax - deduction - tax_salary - tax_bonus


def estimate_net(pretax: float, opt: "Options") -> dict[str, float]:
    """给点估计和区间。区间来自年终奖占比的不确定性（0% 与 50%）。"""
    point = _net_for_bonus_share(pretax, opt.bonus_share, opt)
    lo = _net_for_bonus_share(pretax, 0.0, opt)
    hi = _net_for_bonus_share(pretax, 0.5, opt)
    return {
        "net": point,
        "net_low": min(lo, hi, point),
        "net_high": max(lo, hi, point),
    }


# ---------------------------------------------------------------- 单期测算


@dataclass
class Options:
    unit: str = "yuan"
    employee_social_rate: float = DEFAULT_SOCIAL_RATE
    employee_housing_rate: float = DEFAULT_HOUSING_RATE
    social_base_cap: float | None = None      # 年缴费基数上限
    special_deductions: float = 0.0           # 专项附加扣除年额
    bonus_share: float = 0.30                 # 年终奖占税前工资比例
    separate_bonus_tax: bool = True
    tax_threshold: float = DEFAULT_THRESHOLD
    assume_employer_ratio: float | None = None


@dataclass
class Period:
    year: int | None = None
    # 薪酬总额：二选一。附注「本期增加额」优先，否则用现金流量还原
    payroll_total: float | str | None = None
    cash_paid_to_employees: float | str | None = None
    payable_begin: float | str | None = None
    payable_end: float | str | None = None
    # 人数
    headcount_begin: float | None = None
    headcount_end: float | None = None
    # 劳务派遣
    contractor_count: float | None = None
    contractor_cost: float | str | None = None
    # 单位缴部分：可拆开，也可给合并数或比例
    employer_social_insurance: float | str | None = None
    employer_housing_fund: float | str | None = None
    employer_si_hf: float | str | None = None
    enterprise_annuity: float | str | None = None
    # 效益
    revenue: float | str | None = None
    net_profit: float | str | None = None
    # 剔除高管
    exec_pay: float | str | None = None
    exec_count: int | None = None
    # 背景
    entity_type: str = "soe"      # soe | listed | public_institution
    city: str | None = None


def compute_period(p: Period, opt: Options) -> dict[str, Any]:
    u = opt.unit
    out: dict[str, Any] = {
        "year": p.year,
        "unit": u,
        "warnings": [],
        "confidence": "low",
        "city": p.city,
    }
    w = out["warnings"]

    # --- 1. 薪酬总额
    pt = parse_amount(p.payroll_total, u)
    cash = parse_amount(p.cash_paid_to_employees, u)
    pb = parse_amount(p.payable_begin, u)
    pe = parse_amount(p.payable_end, u)

    if pt is not None:
        payroll = pt
        out["payroll_source"] = "附注本期增加额"
    elif cash is not None:
        payroll = accrual_payroll(cash, pb, pe)
        out["payroll_source"] = "现金流量还原"
    else:
        raise ValueError("薪酬总额缺失：需提供 payroll_total 或 cash_paid_to_employees")

    # --- 2. 人数
    staff_hc = headcount(p.headcount_begin, p.headcount_end)

    # --- 3. 劳务派遣：费用从薪酬中剔除，人数并入总用工
    contractor_cost = parse_amount(p.contractor_cost, u) or 0.0
    formal_payroll = payroll - contractor_cost
    if formal_payroll <= 0:
        raise ValueError("剔除劳务费后薪酬总额不为正，请检查 contractor_cost")

    out["payroll_total"] = payroll
    out["formal_payroll"] = formal_payroll
    out["headcount"] = staff_hc
    out["per_capita_cost"] = per_capita(formal_payroll, staff_hc)

    if p.contractor_count:
        total_hc = staff_hc + float(p.contractor_count)
        out["contractor_count"] = float(p.contractor_count)
        out["total_workforce"] = total_hc
        out["per_capita_cost_all"] = per_capita(payroll, total_hc)
    elif contractor_cost:
        w.append("有劳务费但无派遣人数：已从薪酬中剔除，正式员工口径可用")
    else:
        w.append("未提供劳务派遣数据：年报员工数通常不含派遣，若劳务费混在现金支出中会高估人均")

    # --- 4. 置信度
    has_pt = pt is not None
    has_accrual = cash is not None and pb is not None and pe is not None
    has_begin_hc = p.headcount_begin is not None
    has_end_hc = p.headcount_end is not None
    if (has_pt or has_accrual) and has_begin_hc and has_end_hc:
        out["confidence"] = "high"
    elif (has_pt or cash is not None) and has_begin_hc and has_end_hc:
        out["confidence"] = "medium"
    else:
        out["confidence"] = "low"

    if not has_pt and not (pb is not None and pe is not None):
        w.append("现金流量口径但缺应付职工薪酬期初期末：跨年奖金多的公司会低估")
    if not (has_begin_hc and has_end_hc):
        w.append("人数只有单一时点：并表或裁员的年份误差较大")

    if has_begin_hc and has_end_hc and p.headcount_begin:
        chg = (p.headcount_end - p.headcount_begin) / p.headcount_begin
        out["headcount_change"] = chg
        if abs(chg) > 0.2:
            w.append(f"员工人数变动 {chg:+.1%}：可能含并表/剥离，人均口径不可比")

    # --- 5. 单位缴部分：社保与公积金拆开
    si = parse_amount(p.employer_social_insurance, u)
    hf = parse_amount(p.employer_housing_fund, u)
    combined = parse_ratio(p.employer_si_hf, formal_payroll)

    if si is not None or hf is not None:
        si = si or 0.0
        hf = hf or 0.0
        employer_part = si + hf
        out["employer_social_insurance"] = si
        out["employer_housing_fund"] = hf
        out["housing_fund_ratio"] = hf / formal_payroll if formal_payroll else None
    elif combined is not None:
        employer_part = combined
        out["employer_si_hf"] = combined
        w.append("社保与公积金未拆分：无法判断公积金比例，福利档次信息缺失")
    elif opt.assume_employer_ratio is not None:
        employer_part = formal_payroll * opt.assume_employer_ratio
        out["employer_si_hf"] = employer_part
        w.append(f"单位缴社保公积金按 {opt.assume_employer_ratio:.0%} 估算，非报表数")
    else:
        employer_part = None
        w.append("未提供单位缴社保公积金：只能给人力成本，无法还原税前工资与到手")

    annuity = parse_amount(p.enterprise_annuity, u) or 0.0

    # --- 6. 税前与到手
    if employer_part is not None:
        pretax_pool = formal_payroll - employer_part - annuity
        out["enterprise_annuity"] = annuity
        out["pretax_wage_pool"] = pretax_pool
        pc_pretax = per_capita(pretax_pool, staff_hc)
        out["per_capita_pretax"] = pc_pretax
        net = estimate_net(pc_pretax, opt)
        out["per_capita_net"] = net["net"]
        out["per_capita_net_low"] = net["net_low"]
        out["per_capita_net_high"] = net["net_high"]

    # --- 7. 效益
    revenue = parse_amount(p.revenue, u)
    net_profit = parse_amount(p.net_profit, u)
    if revenue:
        out["payroll_revenue_ratio"] = formal_payroll / revenue
    if net_profit is not None:
        ppc = net_profit / staff_hc
        out["profit_per_capita"] = ppc
        if net_profit > 0:
            out["cost_to_profit"] = out["per_capita_cost"] / ppc
        else:
            w.append("净利润为负：人均创利与性价比指标不适用")

    # --- 8. 剔除高管
    exec_pay = parse_amount(p.exec_pay, u)
    if exec_pay is not None and p.exec_count and p.exec_count < staff_hc:
        out["ordinary_per_capita_cost"] = per_capita(
            formal_payroll - exec_pay, staff_hc - p.exec_count)

    # --- 9. 单位性质
    if p.entity_type == "public_institution":
        w.append("事业单位/财政拨款单位：部分人员经费不走『支付给职工的现金』，结果可能偏低")

    # --- 10. 异常值
    pc = out["per_capita_cost"]
    low, high = (5, 200) if u == "wan" else (50_000, 2_000_000)
    if not (low <= pc <= high):
        w.append(f"人均 {pc:,.0f}{u} 超出合理区间，请确认金额单位")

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
    unit = cfg.get("unit", "yuan")
    opt = Options(
        unit=unit,
        employee_social_rate=cfg.get("employee_social_rate", DEFAULT_SOCIAL_RATE),
        employee_housing_rate=cfg.get("employee_housing_rate", DEFAULT_HOUSING_RATE),
        social_base_cap=parse_amount(cfg.get("social_base_cap"), unit),
        special_deductions=parse_amount(cfg.get("special_deductions"), unit) or 0.0,
        bonus_share=cfg.get("bonus_share", 0.30),
        separate_bonus_tax=cfg.get("separate_bonus_tax", True),
        tax_threshold=parse_amount(cfg.get("tax_threshold"), unit) or DEFAULT_THRESHOLD,
        assume_employer_ratio=cfg.get("assume_employer_ratio"),
    )
    periods = [Period(**p) for p in cfg["periods"]]
    results = [compute_period(p, opt) for p in periods]
    return {
        "company": cfg.get("company", ""),
        "unit": unit,
        "results": results,
        "trend": compute_trend(results),
    }


# ---------------------------------------------------------------- 输出


def fmt(v: float | None, unit: str) -> str:
    if v is None:
        return "—"
    if unit == "wan":
        return f"{v:,.1f} 万元"
    return f"{v:,.0f} 元"


def render(res: dict) -> str:
    unit = res["unit"]
    lines = [f"公司：{res['company'] or '（未填写）'}    金额单位：{'万元' if unit == 'wan' else '元'}"]
    for r in res["results"]:
        lines.append("")
        lines.append(f"=== {r['year'] or ''} 年度 ===")
        lines.append(f"  薪酬总额（{r['payroll_source']}）  {fmt(r['payroll_total'], unit)}")
        if r.get("formal_payroll") != r["payroll_total"]:
            lines.append(f"  剔除劳务费后            {fmt(r['formal_payroll'], unit)}")
        lines.append(f"  员工人数（正式口径）    {r['headcount']:,.0f} 人")
        if r.get("total_workforce"):
            lines.append(f"  含派遣总用工            {r['total_workforce']:,.0f} 人")
        lines.append(f"  人均人力成本            {fmt(r['per_capita_cost'], unit)}")
        if r.get("per_capita_cost_all"):
            lines.append(f"  人均（含派遣）          {fmt(r['per_capita_cost_all'], unit)}")
        if "per_capita_pretax" in r:
            lines.append(f"  人均税前工资            {fmt(r['per_capita_pretax'], unit)}")
            lines.append(f"  人均到手（估）          {fmt(r['per_capita_net'], unit)}"
                         f"  区间 {fmt(r['per_capita_net_low'], unit)} – {fmt(r['per_capita_net_high'], unit)}")
        if r.get("housing_fund_ratio") is not None:
            lines.append(f"  单位公积金占比          {r['housing_fund_ratio']:.1%}")
        if "profit_per_capita" in r:
            lines.append(f"  人均创利                {fmt(r['profit_per_capita'], unit)}")
        if "cost_to_profit" in r:
            lines.append(f"  人均薪酬/人均创利       {r['cost_to_profit']:.2f}")
        if "ordinary_per_capita_cost" in r:
            lines.append(f"  剔除高管后人均成本      {fmt(r['ordinary_per_capita_cost'], unit)}")
        lines.append(f"  数据置信度              {r['confidence']}")
        for msg in r["warnings"]:
            lines.append(f"  ! {msg}")

    t = res.get("trend") or {}
    if t:
        lines.append("")
        lines.append(f"=== 趋势 {t['span']} ===")
        lines.append(f"  人均人力成本 {fmt(t['first'], unit)} → {fmt(t['last'], unit)}"
                     f"（累计 {t['change']:+.1%}）")
        if t.get("cagr") is not None:
            lines.append(f"  年复合增速 {t['cagr']:+.1%}")

    lines.append("")
    lines.append("注：以上为全员均值，含低薪操作与后勤岗位，不可直接用于推断特定岗位（如研发硕士）薪资。")
    return "\n".join(lines)


EXAMPLE = {
    "company": "示例：某上市央企",
    "unit": "wan",
    "assume_employer_ratio": 0.18,
    "bonus_share": 0.30,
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
            "contractor_count": 600,
            "contractor_cost": 9000.0,
            "employer_social_insurance": 26000.0,
            "employer_housing_fund": 12500.0,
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
    ap.add_argument("--unit", default="yuan", choices=["yuan", "wan"])
    ap.add_argument("--payroll-total", type=str, help="附注应付职工薪酬本期增加额")
    ap.add_argument("--cash", type=str, help="支付给职工以及为职工支付的现金")
    ap.add_argument("--begin", type=str, help="期初应付职工薪酬")
    ap.add_argument("--end", type=str, help="期末应付职工薪酬")
    ap.add_argument("--hc", type=float, help="员工人数（期末）")
    ap.add_argument("--hc-begin", type=float)
    ap.add_argument("--hc-end", type=float)
    ap.add_argument("--contractor-count", type=float)
    ap.add_argument("--contractor-cost", type=str)
    ap.add_argument("--social-insurance", type=str, help="单位缴社保")
    ap.add_argument("--housing-fund", type=str, help="单位缴住房公积金")
    ap.add_argument("--employer-ratio", type=float, help="单位缴社保公积金合计占比，如 0.18")
    ap.add_argument("--entity-type", default="soe",
                    choices=["soe", "listed", "public_institution"])
    ap.add_argument("--city")
    args = ap.parse_args(argv)

    if args.example:
        print(json.dumps(EXAMPLE, ensure_ascii=False, indent=2))
        return 0

    if args.config:
        cfg = json.load(open(args.config, encoding="utf-8"))
    elif args.payroll_total or args.cash:
        cfg = {
            "company": args.company,
            "unit": args.unit,
            "assume_employer_ratio": args.employer_ratio,
            "periods": [{
                "payroll_total": args.payroll_total,
                "cash_paid_to_employees": args.cash,
                "payable_begin": args.begin,
                "payable_end": args.end,
                "headcount_begin": args.hc_begin,
                "headcount_end": args.hc if args.hc is not None else args.hc_end,
                "contractor_count": args.contractor_count,
                "contractor_cost": args.contractor_cost,
                "employer_social_insurance": args.social_insurance,
                "employer_housing_fund": args.housing_fund,
                "entity_type": args.entity_type,
                "city": args.city,
            }],
        }
    else:
        ap.error("需要 --config，或 --payroll-total / --cash")

    res = run(cfg)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
