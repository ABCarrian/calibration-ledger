#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""向临时账本追加 30 条示例，不写入默认正式账本。"""

import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.dont_write_bytecode = True
from ledger import DEFAULT_PATH, InputError, Ledger, ledger_path, new_id


def demo_path() -> Path:
    if not os.environ.get("CALIBRATION_LEDGER_PATH"):
        return Path(tempfile.mkdtemp(prefix="calibration-demo-")) / "ledger.jsonl"
    path = ledger_path()
    if path == DEFAULT_PATH.resolve() or (
        path.exists() and DEFAULT_PATH.exists() and path.samefile(DEFAULT_PATH)
    ):
        raise InputError("不能把示例写入正式账本。请将 CALIBRATION_LEDGER_PATH 指向临时文件。")
    return path


def build_records(book):
    # Five bins, six observations each. High-confidence bins are deliberately
    # less accurate so the report exercises overconfidence diagnostics.
    bins = [
        (0.15, [0, 1, 0, 1, 0, 1]),
        (0.35, [1, 0, 1, 0, 1, 0]),
        (0.55, [1, 1, 0, 1, 0, 1]),
        (0.75, [1, 1, 0, 1, 0, 0]),
        (0.95, [1, 0, 0, 1, 0, 0]),
    ]
    domains = ["工作", "产品", "生活", "学习", "市场"]
    today = datetime.now().astimezone().date()
    index = 1
    for confidence, outcomes in bins:
        for outcome_score in outcomes:
            outcome = "hit" if outcome_score else "miss"
            resolve_by = today - timedelta(days=31 - index)
            created = datetime.combine(resolve_by - timedelta(days=7), datetime.min.time())
            created = created.replace(hour=9).astimezone()
            book.append({
                "id": new_id(book.records, created.date()),
                "created_at": created.isoformat(timespec="seconds"),
                "question": (
                    f"演示预测 {index}：目标事项将在 {resolve_by.isoformat()} 前完成"
                ),
                "confidence": confidence,
                "resolve_by": resolve_by.isoformat(),
                "criteria": "以可核验的交付记录或公开结果为准",
                "falsifier": "截止日仍没有该记录即判定为失败",
                "domain": domains[(index - 1) % len(domains)],
                "rationale": "用于演示不同置信度档位的校准表现",
                "status": "resolved",
                "outcome": outcome,
                "resolved_at": resolve_by.isoformat(),
                "resolution_note": "演示数据：已发生" if outcome == "hit" else "演示数据：未发生",
            })
            index += 1


def main() -> int:
    try:
        path = demo_path()
        book = Ledger(path)
        before = len(book.records)
        build_records(book)
        book.save()
    except InputError as exc:
        print(exc, file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"示例写入失败：{exc}", file=sys.stderr)
        return 1
    print(f"已追加 {len(book.records) - before} 条演示记录（原有 {before} 条）：{path}")
    if not os.environ.get("CALIBRATION_LEDGER_PATH"):
        print("查看演示统计时，请将 CALIBRATION_LEDGER_PATH 临时设为上面的文件路径。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
