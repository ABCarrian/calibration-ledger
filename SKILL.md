---
name: calibration-ledger
description: 预判校准账本。用于用户表达“我觉得”“大概率”“八成会”“几乎肯定”等预测、下注或询问“我准不准”时，记录可验证判断，到期对账，用 Brier 和 ECE 复盘概率偏差。
agent_created: true
---

# 预判校准账本

## Overview
把直觉写成带概率和期限的命题。对照原始记录与实际结果，找出容易高估或低估的判断。

## When to use
- 捕捉可核验的预测、担忧或下注，不把普通意见当作记账授权。
- 检查到期判断，复盘个人或团队的预测。

## Core workflow
1. 捕捉：提取一个可验证的结果。
2. 转化：确认日期、证据、反证和概率。追问“做十次类似判断，预计错几次？”
3. 记账：复述命题，经用户确认后运行 `add`，返回 ID。
4. 提醒：本技能会话开始或被问及到期项时运行 `list --due`，不主动推送。
5. 对账：展示原标准和反证，确认结果后运行 `resolve`，证据不足则保持待定。
6. 复盘：月度回顾或被问“我准不准”时用 `stats` 或 `report`，展示报告路径。

## Writing checkable predictions
写明截止日、指定谁依据什么判定、列出失败场景、用百分比表达概率。参考[十组示例](references/prediction-writing.md)。

- 项目会成功 → 2027-03-31 前 A 项目首笔外部客户款到账，以银行流水为准，70%。
- 他会同意 → 2026-12-20 前 B 书面接受报价，85%。
- 市场可能跌 → 2026-12-31 沪深 300 官方收盘低于 3800 点，60%。

## Commands
以技能目录为基准运行 `python scripts/ledger.py`，后接下表命令。均支持 `--json`。

|目的|命令|
|---|---|
|记账|`add --question Q --confidence P --resolve-by DATE --criteria C --falsifier F`|
|查账|`list --due`|
|对账|`resolve ID --outcome hit\|miss\|partial\|void --note TEXT`|
|统计|`stats [--domain TEXT]`|
|报告|`report --out PATH`|
|导出|`export --format md\|csv --out PATH`|

## Interpreting results
报样本数、平均置信、实际命中率、Brier 和 ECE。实际低于置信表示过度自信，反之偏保守；不足 5 条不定性。按[校准方法](references/calibration-method.md)解释，如“平均报 80%，实际 65%，下次先列一条反证”。

## Hard rules
- 只记录用户判断。必须由用户确认事实和结果，不代判 `hit` 或 `miss`；改判前另行确认。
- 只在命题失效时用 `void`，不可掩盖失败。
- 不为美化曲线改历史 `confidence`，不删除记录，不联网。
- 每次记账后提醒核对或补充 `criteria`。
- 复盘先给数字，再给一句通俗结论，最后给一条可执行建议。
