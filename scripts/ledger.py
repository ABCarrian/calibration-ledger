#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
calibration-ledger — 预判校准账本

记录预测与置信度 -> 到期对账 -> 计算校准曲线（Brier / ECE）-> 诊断系统性偏差。

数据默认存放在 ~/.workbuddy/calibration/ledger.jsonl（JSON Lines，一行一条）。
可用环境变量 CALIBRATION_LEDGER_PATH 覆盖路径。

用法（各命令均可加 --json）:
  python ledger.py add --question "命题" --confidence 80 --resolve-by 2027-01-31
  python ledger.py list [--status open|resolved|all] [--due] [--domain X]
  python ledger.py resolve <id> --outcome hit|miss|partial|void [--note "..."]
  python ledger.py stats [--domain X] [--json]
  python ledger.py report [--out report.html] [--domain X]
  python ledger.py export --format md|csv [--out path]
"""

import argparse
import csv
import io
import json
import math
import os
import re
import statistics
import sys
import tempfile
import unicodedata
from datetime import date, datetime
from html import escape
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

OUTCOMES = ("hit", "miss", "partial", "void")
SCORE = {"hit": 1.0, "miss": 0.0, "partial": 0.5}
DEFAULT_PATH = Path.home() / ".workbuddy" / "calibration" / "ledger.jsonl"
COLUMNS = ("id", "created_at", "question", "confidence", "resolve_by", "criteria",
           "falsifier", "domain", "rationale", "status", "outcome", "resolved_at",
           "resolution_note")


class InputError(Exception):
    def __init__(self, message, code="invalid_argument"):
        super().__init__(message)
        self.code = code


def emit(data):
    print(json.dumps(data, ensure_ascii=False, allow_nan=False))


# ---------------------------------------------------------------- storage

def ledger_path() -> Path:
    env = os.environ.get("CALIBRATION_LEDGER_PATH")
    path = Path(env).expanduser() if env else DEFAULT_PATH
    if not path.is_absolute():
        raise InputError("CALIBRATION_LEDGER_PATH 必须为绝对路径或以 ~ 开头。")
    return path.resolve()


def safe_output(raw: str) -> Path:
    path = Path(raw).expanduser().resolve()
    source = ledger_path()
    if path == source or (source.exists() and path.exists() and path.samefile(source)):
        raise InputError("输出文件不能覆盖账本。")
    return path


def decode_record(raw):
    row = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(row, dict):
        raise ValueError
    for key in ("id", "question", "resolve_by"):
        if not isinstance(row.get(key), str) or not row[key].strip():
            raise ValueError
    date.fromisoformat(row["resolve_by"])
    p = row.get("confidence")
    if type(p) not in (float, int) or not 0 <= p <= 1:
        raise ValueError
    if row.get("status") == "resolved":
        if row.get("outcome") not in OUTCOMES:
            raise ValueError
    elif row.get("status") != "open" or row.get("outcome") is not None:
        raise ValueError
    row.setdefault("falsifier", "")  # v1 没有这一字段。
    row.setdefault("domain", "未分类")
    return row


class Ledger:
    """用同一对象引用更新有效行；保留不可读行的原始字节及顺序。"""

    def __init__(self, path=None):
        self.path = path or ledger_path()
        self.records = []
        self.lines = []
        if not self.path.exists():
            return
        with self.path.open("rb") as stream:
            for number, raw in enumerate(stream, 1):
                try:
                    row = decode_record(raw)
                except (ValueError, RecursionError):
                    self.lines.append(raw)
                    if raw.strip():
                        print(f"警告：第 {number} 行无法读取，已跳过并保留原文。", file=sys.stderr)
                else:
                    self.append(row)

    def append(self, row):
        self.records.append(row)
        self.lines.append(row)

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False)
        try:
            with tmp:
                for line in self.lines:
                    if isinstance(line, bytes):
                        tmp.write(line if line.endswith(b"\n") else line + b"\n")
                    else:
                        tmp.write((json.dumps(line, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8"))
            os.replace(tmp.name, self.path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def today() -> date:
    return datetime.now().astimezone().date()


# ---------------------------------------------------------------- helpers

def parse_confidence(raw: str) -> float:
    """接受 '80'、'80%'、'0.8'，返回 0..1 的浮点。"""
    s = str(raw).strip()
    percent = s.endswith("%")
    try:
        v = float(s[:-1] if percent else s)
    except ValueError:
        raise InputError("置信度请用数字，如 80、80% 或 0.8。") from None
    if not math.isfinite(v) or not 0 <= v <= 100:
        raise InputError(f"置信度必须在 0 到 100 之间，收到 {raw}")
    if percent or v > 1:
        v = v / 100.0
    return round(v, 4)


def parse_date(raw: str) -> date:
    s = str(raw).strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s).date()
    except ValueError:
        raise InputError(f"无法解析日期：{raw}（用 YYYY-MM-DD）", "invalid_date") from None


def new_id(entries: list, day=None) -> str:
    prefix = "P-" + (day or today()).strftime("%Y%m%d") + "-"
    seq = 1
    for e in entries:
        eid = str(e.get("id", ""))
        if eid.startswith(prefix):
            try:
                seq = max(seq, int(eid[len(prefix):]) + 1)
            except ValueError:
                pass
    return f"{prefix}{seq:03d}"


def matching_entries(entries: list, eid: str) -> list:
    if not eid.strip():
        return []
    exact = [e for e in entries if e.get("id") == eid]
    if exact:
        return exact
    return [e for e in entries if str(e.get("id", "")).endswith(eid)]


def is_due(e: dict) -> bool:
    return e.get("status") == "open" and date.fromisoformat(e["resolve_by"]) <= today()


def pct(x: float) -> str:
    return f"{x * 100:.2f}".rstrip("0").rstrip(".") + "%"


def signed(x: float) -> str:
    return f"{x * 100:+.1f}pp"


def aligned(cells, widths):
    parts = []
    for value, width in zip(cells, widths):
        text = str(value)
        size = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
        parts.append(text + " " * max(0, width - size))
    return "  ".join(parts)


def bucket(p: float):
    lo = min(int(p * 10) * 10, 90)
    hi = 100 if lo == 90 else lo + 10
    return lo, hi


# ---------------------------------------------------------------- commands

def cmd_add(args) -> int:
    conf = parse_confidence(args.confidence)
    resolve_by = parse_date(args.resolve_by)
    now = datetime.now().astimezone()
    if resolve_by <= now.date() and not args.allow_past:
        raise InputError(f"截止日 {resolve_by} 必须晚于今天；补录请加 --allow-past。",
                         "resolve_by_in_past")
    question = args.question.strip()
    if not question or len(question.splitlines()) != 1 or re.search("可能|也许", question):
        raise InputError("请用一句明确的命题，不要含“可能”或“也许”。")
    book = Ledger()
    record_id = args.id.strip() if args.id is not None else new_id(book.records, now.date())
    if not record_id or len(record_id.splitlines()) != 1:
        raise InputError("记录 ID 不能为空或含换行。")
    if any(e["id"] == record_id for e in book.records):
        raise InputError(f"记录 ID 已存在：{record_id}", "duplicate_id")

    e = {
        "id": record_id,
        "created_at": now.isoformat(timespec="seconds"),
        "question": question,
        "confidence": conf,
        "resolve_by": resolve_by.isoformat(),
        "criteria": (args.criteria or "").strip(),
        "falsifier": (args.falsifier or "").strip(),
        "domain": (args.domain or "").strip() or "未分类",
        "rationale": (args.rationale or "").strip(),
        "status": "open",
        "outcome": None,
        "resolved_at": None,
        "resolution_note": None,
    }
    book.append(e)
    book.save()
    if not e["criteria"]:
        print("警告：没有判定标准，请补充可核对的 criteria。", file=sys.stderr)
    if args.json:
        emit({"ok": True, "id": record_id, "record": e})
    else:
        print(f"已记账 {record_id}  置信度 {pct(conf)}  截止 {resolve_by}\n  {question}")
    return 0


def cmd_list(args) -> int:
    entries = Ledger().records
    rows = entries[:]
    if args.status and args.status != "all":
        rows = [e for e in rows if e.get("status") == args.status]
    if args.domain:
        rows = [e for e in rows if e.get("domain") == args.domain]
    if args.due:
        rows = [e for e in rows if is_due(e)]
    open_n = sum(e["status"] == "open" for e in entries)
    due_n = sum(map(is_due, entries))
    rows.sort(key=lambda e: (e.get("status") != "open", e.get("resolve_by") or ""))
    if args.json:
        emit({"ok": True, "records": rows, "count": len(rows),
              "total": len(entries), "open": open_n, "due": due_n})
        return 0

    widths = (16, 7, 10, 16, 0)
    print(aligned(("ID", "置信", "截止", "状态", "命题"), widths))
    for e in rows:
        conf = pct(e.get("confidence", 0))
        status = "open/到期" if is_due(e) else e["status"]
        if e.get("outcome"):
            status += f"/{e['outcome']}"
        q = e.get("question", "")
        if len(q) > 46:
            q = q[:45] + "…"
        print(aligned((e["id"], conf, e["resolve_by"], status, q), widths))
    if not rows:
        print("（没有符合条件的记录）")
    print(f"共 {len(rows)} 条（账本总计 {len(entries)} 条，待对账 {open_n} 条，已到期 {due_n} 条）")
    return 0


def cmd_resolve(args) -> int:
    book = Ledger()
    hits = matching_entries(book.records, args.id.strip())
    if len(hits) != 1:
        message = f"记录 {args.id} 匹配到 {len(hits)} 条，必须提供完整 ID 或唯一后缀"
        raise InputError(message, "id_not_unique" if hits else "id_not_found")
    e = hits[0]
    if e.get("status") == "resolved" and not args.force:
        raise InputError(f"{e['id']} 已对账（{e['outcome']}）。改判需加 --force。",
                         "already_resolved")
    resolved_date = parse_date(args.date) if args.date is not None else today()

    e["status"] = "resolved"
    e["outcome"] = args.outcome
    e["resolved_at"] = resolved_date.isoformat()
    if args.note is not None:
        e["resolution_note"] = args.note.strip() or None
    book.save()

    conf = e["confidence"]
    if args.outcome in SCORE:
        verdict = "命中了" if args.outcome == "hit" else ("没中" if args.outcome == "miss" else "部分命中")
        feedback = f"{verdict}（宣称 {pct(conf)}，实际得分 {SCORE[args.outcome]:.2f}）"
        if args.outcome == "hit" and conf < 0.6:
            feedback += "；低置信命中，如果反复出现说明你低估了自己"
        if args.outcome == "miss" and conf >= 0.85:
            feedback += "；高置信失手，这是最值得复盘的一类"
    else:
        feedback = "已标记为 void（不计入校准统计）"

    if args.json:
        emit({"ok": True, "record": e, "feedback": feedback})
        return 0

    print(f"✓ {e['id']} 已对账：{feedback}")
    return 0


def summarize(entries: list, domain: str = None):
    all_rows = entries
    if domain:
        all_rows = [e for e in entries if e.get("domain") == domain]
    resolved = [e for e in all_rows
                if e.get("status") == "resolved" and e.get("outcome") in SCORE]
    open_rows = [e for e in all_rows if e.get("status") == "open"]
    due_rows = [e for e in all_rows if is_due(e)]

    if not resolved:
        return {"n": 0, "open": len(open_rows), "due": len(due_rows),
                "buckets": [], "brier": None, "ece": None,
                "mean_conf": None, "hit_rate": None, "total": len(all_rows)}

    confs = [e["confidence"] for e in resolved]
    scores = [SCORE[e["outcome"]] for e in resolved]
    mean_conf = statistics.mean(confs)
    hit_rate = statistics.mean(scores)
    brier = statistics.mean((c - s) ** 2 for c, s in zip(confs, scores))

    buckets = {}
    for e, s in zip(resolved, scores):
        lo, hi = bucket(e["confidence"])
        key = (lo, hi)
        b = buckets.setdefault(key, {"lo": lo, "hi": hi, "n": 0, "conf": [], "score": []})
        b["n"] += 1
        b["conf"].append(e["confidence"])
        b["score"].append(s)

    rows = []
    ece = 0.0
    for (lo, hi), b in sorted(buckets.items()):
        avg_conf = statistics.mean(b["conf"])
        acc = statistics.mean(b["score"])
        gap = round(acc - avg_conf, 14)
        ece += (b["n"] / len(resolved)) * abs(gap)
        rows.append({"lo": lo, "hi": hi, "n": b["n"],
                     "avg_conf": avg_conf, "acc": acc, "gap": gap})

    return {
        "n": len(resolved), "open": len(open_rows), "due": len(due_rows),
        "total": len(all_rows), "buckets": rows,
        "brier": round(brier, 14), "ece": round(ece, 14),
        "mean_conf": mean_conf, "hit_rate": hit_rate,
    }


def diagnose(stats: dict) -> list:
    tips = []
    if stats["n"] < 5:
        tips.append(f"样本不足：目前只有 {stats['n']} 条，先攒到 15–20 条再判断趋势。")
    rows = [r for r in stats["buckets"] if r["n"] >= 2]
    if rows:
        worst = max(rows, key=lambda r: abs(r["gap"]))
        if abs(worst["gap"]) >= 0.12:
            kind = "过度自信" if worst["gap"] < 0 else "偏保守"
            direction = "低于" if worst["gap"] < 0 else "高于"
            tips.append(
                f"{worst['lo']}-{worst['hi']}% 区间最偏：{worst['n']} 条里实际命中 "
                f"{pct(worst['acc'])}，{direction}平均置信度 {abs(worst['gap']) * 100:.1f} 个百分点，表现为{kind}。")
    high = [r for r in stats["buckets"] if r["lo"] >= 90 and r["n"] >= 3]
    if high:
        r = high[0]
        if r["acc"] < 0.8:
            tips.append(
                f"高危：最自信的 90-100% 区间只命中 {pct(r['acc'])}。"
                "下次给出这个概率前，先写出一个具体的失败场景。")
    if stats["ece"] is not None:
        if stats["ece"] <= 0.05:
            tips.append("整体校准良好（ECE ≤ 5%），可尝试按 5% 一档记录。")
        elif stats["ece"] <= 0.12:
            tips.append("整体校准中等。主要偏差集中在个别区间，不需要推翻整个判断习惯。")
        else:
            tips.append(f"整体偏差大（ECE {stats['ece']*100:.1f}%）。先调整概率，再考虑如何提高准确率。")
    if stats["due"]:
        tips.append(f"有 {stats['due']} 条到期未对账，请按原标准核对事实。")
    return tips


def brier_grade(value):
    if value < 0.10:
        return "优秀"
    if value <= 0.20:
        return "良好"
    return "一般" if value <= 0.30 else "差"


def cmd_stats(args) -> int:
    stats = summarize(Ledger().records, args.domain)
    if args.json:
        emit(stats)
        return 0

    scope = f" · 领域：{args.domain}" if args.domain else ""
    print(f"校准报告{scope}")
    print(f"有效对账 {stats['n']} 条 · 待对账 {stats['open']} 条 · 已到期 {stats['due']} 条")
    if stats["n"] == 0:
        print(f"账本里有 {stats['total']} 条记录，但还没有可统计的已对账预测。")
    else:
        print(f"平均置信 {pct(stats['mean_conf'])} · 实际命中 {pct(stats['hit_rate'])} · "
              f"Brier {stats['brier']:.3f}（{brier_grade(stats['brier'])}） · ECE {stats['ece']*100:.1f}%\n")
    widths = (9, 4, 8, 8, 8, 0)
    if stats["buckets"]:
        print(aligned(("区间", "样本", "实际命中", "平均置信", "偏差", "命中率"), widths))
    for r in stats["buckets"]:
        label = f"{r['lo']}-{r['hi']}%"
        filled = round(r["acc"] * 20)
        bar = "█" * filled + "░" * (20 - filled)
        print(aligned((label, r["n"], pct(r["acc"]), pct(r["avg_conf"]), signed(r["gap"]), bar), widths))
    print("\n诊断：")
    for t in diagnose(stats):
        print(f"  · {t}")
    return 0


def cmd_export(args) -> int:
    entries = Ledger().records
    if args.domain:
        entries = [e for e in entries if e.get("domain") == args.domain]
    cols = COLUMNS
    buf = io.StringIO(newline="")
    if args.format == "csv":
        w = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for e in entries:
            w.writerow({k: ("" if e.get(k) is None else e.get(k)) for k in cols})
        out = buf.getvalue()
    else:
        def cell(v):
            if v is None:
                return ""
            text = escape(str(v), quote=False).replace("\\", "\\\\").replace("|", "\\|")
            return "<br>".join(text.splitlines())

        lines = ["| " + " | ".join(cols) + " |",
                 "|" + "|".join(["---"] * len(cols)) + "|"]
        for e in entries:
            lines.append("| " + " | ".join(cell(e.get(k)) for k in cols) + " |")
        out = "\n".join(lines) + "\n"

    path = safe_output(args.out) if args.out else None
    if path:
        encoding = "utf-8-sig" if args.format == "csv" else "utf-8"
        with path.open("w", encoding=encoding, newline="") as stream:
            stream.write(out)
    elif args.format == "csv":
        out = "\ufeff" + out
    if args.json:
        result = {"ok": True, "format": args.format, "count": len(entries),
                  "path": str(path) if path else None}
        if not path:
            result["content"] = out
        emit(result)
    elif path:
        print(f"已导出 {len(entries)} 条到 {path}")
    else:
        sys.stdout.write(out)
    return 0


def cmd_report(args) -> int:
    entries = Ledger().records
    stats = summarize(entries, args.domain)
    html = render_html(stats, entries, args.domain)
    out = safe_output(args.out or "calibration_report.html")
    out.write_text(html, encoding="utf-8")
    if args.json:
        print(json.dumps({
            "ok": True,
            "path": str(out.resolve()),
            "records": stats["total"],
            "resolved": stats["n"],
        }, ensure_ascii=False))
        return 0
    print(f"报告已生成：{out}")
    return 0


# ---------------------------------------------------------------- html

def render_html(stats, entries, domain=None) -> str:
    W, H, L, B, T, R = 640, 352, 88, 64, 24, 34
    pw, ph = W - L - R, H - T - B

    def X(c):  # 置信度 0..1
        return L + c * pw

    def Y(a):  # 命中率 0..1
        return T + (1 - a) * ph

    pts = [(r["avg_conf"], r["acc"], r["n"]) for r in stats["buckets"]]
    grid = []
    for i in range(0, 101, 20):
        y = Y(i / 100)
        grid.append(f'<line x1="{L}" y1="{y:.1f}" x2="{W-R}" y2="{y:.1f}" class="g"/>'
                    f'<text x="{L-8}" y="{y+4:.1f}" class="tick" text-anchor="end">{i}%</text>')
        grid.append(f'<line x1="{X(i/100):.1f}" y1="{T}" x2="{X(i/100):.1f}" y2="{H-B}" class="g"/>'
                    f'<text x="{X(i/100):.1f}" y="{H-B+24}" class="tick" text-anchor="middle">{i}%</text>')

    line = ""
    dots = ""
    if pts:
        coords = " ".join(f"{X(c):.1f},{Y(a):.1f}" for c, a, n in pts)
        line = f'<polyline points="{coords}" class="cal"/>'
        for c, a, n in pts:
            r = min(12, 3 + math.sqrt(n))
            dots += (f'<circle cx="{X(c):.1f}" cy="{Y(a):.1f}" r="{r:.1f}" class="dot">'
                     f'<title>置信 {pct(c)} · 命中 {pct(a)} · {n} 条</title></circle>')
    else:
        dots = f'<text x="{L+pw/2}" y="{T+ph/2-24}" class="empty" text-anchor="middle">暂无可计分的预测</text>'

    diag = "".join(f"<li>{escape(t)}</li>" for t in diagnose(stats))

    def metric(v, suffix, name):
        if v is None:
            return f'<div class="m"><div class="mv">—</div><div class="mn">{name}</div></div>'
        return (f'<div class="m"><div class="mv">{v}{suffix}</div>'
                f'<div class="mn">{name}</div></div>')

    if stats["n"]:
        brier_s = f"{stats['brier']:.3f}"
        ece_s = f"{stats['ece']*100:.1f}%"
        conf_s = pct(stats["mean_conf"])
        hit_s = pct(stats["hit_rate"])
    else:
        brier_s = ece_s = conf_s = hit_s = None

    rows = ""
    for r in stats["buckets"]:
        cls = "bad" if r["gap"] < 0 else ("soft" if r["gap"] > 0 else "")
        rows += (f"<tr><td>{r['lo']}–{r['hi']}%</td><td>{r['n']}</td>"
                 f"<td>{pct(r['avg_conf'])}</td><td>{pct(r['acc'])}</td>"
                 f"<td class='{cls}'>{r['gap']*100:+.1f}</td></tr>")

    title = "预判校准报告" + (f" · {escape(domain)}" if domain else "")
    scope = [e for e in entries if not domain or e["domain"] == domain]
    if scope and all(e["question"].startswith("演示预测 ") for e in scope):
        title += " · 演示数据"
    void = stats["total"] - stats["open"] - stats["n"]
    extra = f" · 已作废 {void} 条" if void else ""
    grade = " · " + brier_grade(stats["brier"]) if stats["n"] else ""
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
:root{{--bg:#f5f7f7;--card:#ffffff;--ink:#142d32;--mute:#52646b;--line:#dae2e3;
--accent:#006d63;--accent2:#76858e;--danger:#b52635;--soft:#795900}}
@media (prefers-color-scheme:dark){{:root{{--bg:#131719;--card:#1d2326;--ink:#ecf2f3;
--mute:#b4c4ca;--line:#394449;--accent:#5fe0c5;--accent2:#92a5ad;--danger:#ff9098;--soft:#f6d464}}}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);
font-family:-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
padding:32px 20px;line-height:1.6;font-variant-numeric:tabular-nums}}
.wrap{{max-width:820px;margin:0 auto}}
h1{{font-size:25px;margin:0 0 4px;overflow-wrap:anywhere}}
.sub{{color:var(--mute);font-size:13px;margin-bottom:20px}}
.metrics{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:18px}}
.m{{background:var(--card);border:1px solid var(--line);display:flex;flex-direction:column-reverse;
border-radius:8px;padding:14px 16px}}
.mv{{font-size:26px;font-weight:600}}
.mn{{font-size:13px;color:var(--mute)}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:20px;margin-bottom:18px}}
.card h2{{font-size:16px;margin:0 0 10px;font-weight:600}}
.legend{{float:right;display:flex;gap:16px;font-size:13px;color:var(--mute)}}
.legend span:before{{content:"";display:inline-block;width:20px;border-top:3px solid var(--accent);vertical-align:middle;margin-right:6px}}
.legend span+span:before{{border-top:2px dashed var(--accent2)}}
svg{{width:100%;height:auto;display:block}}
.g{{stroke:var(--line);stroke-width:1}}
.tick{{fill:var(--mute);font-size:12px}}
.cal{{fill:none;stroke:var(--accent);stroke-width:2.6;stroke-linejoin:round}}
.dot{{fill:var(--accent);stroke:var(--card);stroke-width:1.5}}
.empty{{fill:var(--mute);font-size:15px}}
.diag{{stroke:var(--accent2);stroke-width:1.6;stroke-dasharray:5 5;fill:none}}
.lbl{{font-size:13px;fill:var(--ink)}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{padding:8px 10px;text-align:right;border-bottom:1px solid var(--line)}}
th:first-child,td:first-child{{text-align:left}}
th{{color:var(--mute);font-weight:500;font-size:12px}}
td.bad{{color:var(--danger);font-weight:600}}
td.soft{{color:var(--soft);font-weight:600}}
ul.tips{{margin:0;padding-left:18px;font-size:13.5px}}
ul.tips li{{margin-bottom:8px}}
.foot{{color:var(--mute);font-size:12px;text-align:center;margin-top:18px}}
.note{{color:var(--mute);font-size:13px;margin:10px 0 0}}
@media(max-width:620px){{
body{{padding:20px 12px}} h1{{font-size:21px}} .metrics{{grid-template-columns:1fr 1fr;gap:8px}}
.m,.card{{padding:12px}} .card,.metrics{{margin-bottom:12px}} .mv{{font-size:22px}}
th,td{{padding:8px 2px;font-size:12px}} .legend{{font-size:11px;gap:8px}}
.tick{{font-size:19px}} .lbl,.empty{{font-size:21px}} .note{{font-size:12px}}
}}
@media(max-width:360px){{.card{{padding:10px 6px}}th,td{{font-size:11px;padding:7px 1px}}}}
</style></head><body><div class="wrap">
<h1>{title}</h1>
<div class="sub">有效对账 {stats['n']} 条 · 待对账 {stats['open']} 条 · 已到期 {stats['due']} 条{extra}</div>
<div class="metrics">
{metric(conf_s,'','平均置信')}
{metric(hit_s,'','实际命中率')}
{metric(brier_s,'','Brier 分数' + grade)}
{metric(ece_s,'','ECE 校准误差')}
</div>
<div class="card"><div class="legend"><span>实际命中</span><span>完美校准</span></div><h2>校准曲线</h2>
<svg viewBox="0 0 {W} {H}" role="img" aria-label="校准曲线">
{''.join(grid)}
<line x1="{L}" y1="{H-B}" x2="{W-R}" y2="{T}" class="diag"/>
{line}{dots}
<text x="{L+pw/2:.0f}" y="{H-10}" class="lbl" text-anchor="middle">你宣称的置信度</text>
<text x="26" y="{T+ph/2:.0f}" class="lbl" transform="rotate(-90 26 {T+ph/2:.0f})" text-anchor="middle">实际命中率</text>
</svg>
<p class="note">圆点越大，样本越多。虚线下方表示过度自信，上方表示偏保守。</p>
</div>
<div class="card"><h2>分区间明细</h2>
<table><thead><tr><th>区间</th><th>样本</th><th>平均置信</th><th>实际命中</th><th>偏差</th></tr></thead>
<tbody>{rows or '<tr><td colspan="5" style="text-align:center;color:var(--mute)">暂无数据</td></tr>'}</tbody></table>
<p class="note">偏差 = 实际命中率 − 平均置信度，单位为百分点。部分命中按半次计，作废不计分。</p>
</div>
<div class="card"><h2>诊断与下一步</h2><ul class="tips">{diag}</ul></div>
<div class="foot">calibration-ledger · 生成于 {datetime.now().astimezone().isoformat(' ', timespec='minutes')}</div>
</div></body></html>"""


# ---------------------------------------------------------------- main

def build_parser():
    p = LedgerParser(prog="ledger.py", description="预判校准账本（每个命令均支持 --json）")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="记一条预测")
    a.add_argument("--question", required=True, help="可判定的命题")
    a.add_argument("--confidence", required=True, help="置信度，如 80 或 0.8")
    a.add_argument("--resolve-by", required=True, help="判定截止日 YYYY-MM-DD")
    a.add_argument("--criteria", help="客观判定标准")
    a.add_argument("--domain", help="领域，如 工作/投资/生活")
    a.add_argument("--rationale", help="当时为什么这么判断")
    a.add_argument("--falsifier", help="什么情况下承认预测错误")
    a.add_argument("--id", help="自定义 ID")
    a.add_argument("--allow-past", action="store_true", help="允许补录过去日期")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_add)

    l = sub.add_parser("list", help="列出预测")
    l.add_argument("--status", choices=["open", "resolved", "all"], default="open")
    l.add_argument("--due", action="store_true", help="只看今天及以前到期的未对账记录")
    l.add_argument("--domain")
    l.add_argument("--json", action="store_true")
    l.set_defaults(func=cmd_list)

    r = sub.add_parser("resolve", help="对账")
    r.add_argument("id")
    r.add_argument("--outcome", required=True, choices=OUTCOMES)
    r.add_argument("--note", help="实际发生了什么")
    r.add_argument("--date", help="判定日期，默认今天")
    r.add_argument("--force", action="store_true", help="覆盖已有判定")
    r.add_argument("--json", action="store_true")
    r.set_defaults(func=cmd_resolve)

    s = sub.add_parser("stats", help="校准统计")
    s.add_argument("--domain")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_stats)

    rep = sub.add_parser("report", help="生成 HTML 校准报告")
    rep.add_argument("--out", help="输出路径，默认 ./calibration_report.html")
    rep.add_argument("--domain")
    rep.add_argument("--json", action="store_true")
    rep.set_defaults(func=cmd_report)

    ex = sub.add_parser("export", help="导出 CSV/Markdown")
    ex.add_argument("--format", choices=["csv", "md"], required=True)
    ex.add_argument("--out")
    ex.add_argument("--domain")
    ex.add_argument("--json", action="store_true")
    ex.set_defaults(func=cmd_export)

    return p


class LedgerParser(argparse.ArgumentParser):
    def error(self, message):
        raise InputError("参数错误：" + message)

    def print_help(self, file=None):
        if "--json" in sys.argv[1:]:
            emit({"help": self.format_help()})
        else:
            super().print_help(file)


def main() -> int:
    try:
        args = build_parser().parse_args()
        return args.func(args)
    except InputError as exc:
        status, code, message = 2, exc.code, str(exc)
    except Exception as exc:
        status, code, message = 1, "runtime_error", f"执行失败：{exc}"
    if "--json" in sys.argv[1:]:
        emit({"ok": False, "error": code, "message": message})
    else:
        print(message, file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
