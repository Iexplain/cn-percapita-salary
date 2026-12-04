# cn-percapita-salary

从年报、债券评级报告、国资委数据反推一家企业的人均薪酬与福利水平。

适用于央企、国企、上市公司，尤其是查不到公开薪资数据的单位。

## 它解决什么问题

同一个"人均 20 万"，三种算法能差 37%：

| 口径 | 含义 |
|---|---|
| **人均人力成本** | 公司为每名员工的总花费，含单位缴社保公积金、企业年金 |
| **人均税前工资** | 员工账面工资，即人力成本扣掉单位缴的部分 |
| **人均到手** | 银行卡实收，再扣个人社保公积金和个税 |

多数二手榜单把三者混用，导致数字无法比较。这个 skill 强制分开，并标注每个数字的口径、置信度和偏差方向。

## 安装

克隆到 Claude Code 的 skills 目录即可，无需其他配置：

```bash
git clone git@github.com:Iexplain/cn-percapita-salary.git \
  ~/.claude/skills/cn-percapita-salary
```

用 HTTPS 的话：

```bash
git clone https://github.com/Iexplain/cn-percapita-salary.git \
  ~/.claude/skills/cn-percapita-salary
```

装完在 Claude Code 里用 `/skill-doctor` 确认已被识别。skill 目录名需与 `SKILL.md` 里的 `name` 字段一致（都是 `cn-percapita-salary`）。

## 使用

**方式一：直接问 Claude**

```
帮我算一下中国船舶 2024 年的人均薪酬
某某研究所的待遇到底怎么样，反推一下
对比一下这几家央企的员工福利
```

skill 会被自动触发，按六步流程取数、计算、交叉校验、出报告。

**方式二：手动跑计算脚本**

```bash
cd ~/.claude/skills/cn-percapita-salary/scripts

# 生成配置模板
python3 compute_salary.py --example > data.json

# 按实际数据编辑 data.json 后计算
python3 compute_salary.py --config data.json
```

单期快速算：

```bash
python3 compute_salary.py \
  --company "某公司" \
  --cash 196000 --begin 14000 --end 16000 \
  --hc-begin 9400 --hc-end 9800 \
  --unit wan --employer-ratio 0.18
```

参数说明：

| 参数 | 含义 |
|---|---|
| `--cash` | 支付给职工以及为职工支付的现金（合并现金流量表） |
| `--begin` / `--end` | 应付职工薪酬期初/期末（合并资产负债表） |
| `--hc-begin` / `--hc-end` | 员工人数期初/期末 |
| `--unit` | `yuan` 或 `wan`，所有金额须同一单位 |
| `--employer-ratio` | 单位缴社保公积金占比，用于估算税前工资；不给则只算人力成本 |

## 输出示例

```
公司：某制造央企    金额单位：万元

=== 2024 年度 ===
  薪酬总额（权责发生制）  968,000.0 万元
  员工人数（口径内）      47,000 人
  人均人力成本            20.6 万元
  人均税前工资            16.9 万元
  人均到手（估）          13.1 万元
  人均创利                7.5 万元
  人均薪酬/人均创利       2.75
  数据置信度              high
  ! 单位缴社保公积金按 18% 估算，非报表数
```

## 数据源优先级

```
公司上市？
├─ 是 → 年报（巨潮资讯网 / 港交所披露易）
└─ 否
   ├─ 集团或子公司发债？ → 评级报告 + 募集说明书（企业预警通最省事）
   ├─ 国资委监管央企？   → 央企信息公开平台
   └─ 地方国企           → 地方国资委平台 + 地方债评级报告
```

**关键点**：非上市央企集团通常不披露细表，但只要发过债就必须披露完整财报，评级报告往往直接写"员工人数、工资总额、人均工资"。这是查非上市央企最实用的入口。

## 目录结构

```
.
├── SKILL.md                          六步工作流、类型判定、硬性规则
├── scripts/
│   ├── compute_salary.py             计算器
│   └── test_compute_salary.py        单元测试
├── references/
│   ├── data-sources.md               各渠道入口与取数字段
│   ├── formulas-and-pitfalls.md      公式推导、算例、12 个坑
│   └── benchmarks.md                 行业区间与福利判断阈值
└── assets/
    └── report-template.md            交付模板
```

## 测试

```bash
cd scripts && python3 -m unittest test_compute_salary -v
```

29 个用例，覆盖个税分档边界、缺失字段、零人数、负利润、并表告警、单位量级。

## 已知限制

- 人均是**均值**，会被高管和稀缺岗位拉高，不等于中位数
- 劳务派遣若只计现金不计人数，会显著高估人均
- 军工、公用事业利润受定价管制，利润高不代表能多发工资
- 招聘平台数据（牛客、OfferShow 等）仅用于交叉校验，不作主证据
- 年报滞后 4–6 个月，使用时务必标注数据年份

## 依赖

Python 3.9+，标准库即可，无需安装第三方包。

## License

MIT
