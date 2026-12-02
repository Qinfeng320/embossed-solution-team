#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
recompute_budget.py — 预算表逐格重算闸

把「数字对不对」交给脚本：读取数据岗落盘的预算表（Markdown 表格或 CSV），
按四条确定性规则逐格重算，对不上即报 FAIL 并给出应为值。

规则（可用 --rules 选择，默认全部）：
  subtotal  小计行 = 其上方连续明细行之和（遇分段标题行或上一小计行重新起算）
  total     合计/总计行 = 全部明细行之和（小计只做分段复核，合计不依赖小计是否覆盖完整）
  pct       占比列 = 本行基数 ÷ 该列合计 × 100
  amount    金额列 = 单价 × 数量（三列同时可解析的行）

支持：千分位、¥/%、负数、加粗标记、区间值（410–1170 / 410~1170，上下限分别校验）、
      单元格内带单位（如 "410 万元" 按 1 万倍折算，同一列须统一用元或统一不带单位）。

用法：
  python recompute_budget.py <预算表.md|csv> [更多文件...] [--json]
                             [--rel-tol 0.005] [--abs-tol 1] [--rules subtotal,total,pct,amount]
退出码：0 = 全部通过；1 = 存在 FAIL；2 = 没有可校验的结构（无表格或无数字列）
        退出码 2 不是失败：说明该文件没有金额可核，团长据此判断是否需要派数据岗。
注意：只做算术复核，不判断单价与数量本身是否合理（那是数据岗的判断面）。
"""
import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

NUM = r"[¥￥]?\s*[−\-－]?\d[\d,]*(?:\.\d+)?"
RANGE_RE = re.compile(rf"^\s*(?:\*\*)?[¥￥]?\s*({NUM})\s*[–\-~～至]\s*[¥￥]?\s*({NUM})\s*((?:万元|元|万))?\s*(?:\*\*)?\s*$")
NUM_RE = re.compile(rf"^\s*(?:\*\*)?[¥￥]?\s*({NUM})\s*(万元|元|万)?\s*(?:\*\*)?\s*$")
PCT_RE = re.compile(rf"^\s*(?:\*\*)?\s*({NUM})\s*%\s*(?:\*\*)?\s*$")
SUBTOTAL_WORDS = ("小计", "分项合计")
TOTAL_WORDS = ("合计", "总计", "总额")
PCT_HEADER = re.compile(r"占比|比例|百分比|比重")
UNIT_HEADER = re.compile(r"单价|单位价格|价格|台价")
UNIT_MULT = {"万元": 10000.0, "万": 10000.0, "元": 1.0}
QTY_HEADER = re.compile(r"数量|台数|套数|个数|人数|里程")
AMOUNT_HEADER = re.compile(r"金额|总价|费用")


def _num(s: str) -> float:
    return float(s.replace("¥", "").replace("￥", "").replace(",", "").replace("−", "-").replace("－", "-").strip())


def parse_cell(s: str):
    """返回 ("range", lo, hi) / ("num", v) / ("pct", v) / None"""
    s = (s or "").strip()
    if not s:
        return None
    m = RANGE_RE.match(s)
    if m:
        k = UNIT_MULT.get(m.group(3) or "", 1.0)
        return ("range", _num(m.group(1)) * k, _num(m.group(2)) * k)
    m = NUM_RE.match(s)
    if m:
        return ("num", _num(m.group(1)) * UNIT_MULT.get(m.group(2) or "", 1.0))
    m = PCT_RE.match(s)
    if m:
        return ("pct", _num(m.group(1)))
    return None


def parse_tables(path: Path):
    """统一成 [{"line": 起始行号, "header": [...], "rows": [(行号, cells)]}]"""
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".csv":
        rows = list(csv.reader(io.StringIO(text)))
        if not rows:
            return []
        body = [(i + 2, r) for i, r in enumerate(rows[1:]) if any(c.strip() for c in r)]
        return [{"line": 1, "header": rows[0], "rows": body}]
    tables, cur = [], None
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s.startswith("|") and s.endswith("|"):
            cells = [c for c in s.strip("|").split("|")]
            if cur is None:
                cur = {"line": i, "header": cells, "rows": []}
            elif re.fullmatch(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?", s):
                continue
            else:
                cur["rows"].append((i, cells))
        else:
            if cur is not None and cur["rows"]:
                tables.append(cur)
            cur = None
    if cur is not None and cur["rows"]:
        tables.append(cur)
    return tables


def _label(cells):
    return (cells[0] if cells else "").replace("*", "").strip()


def _classify(label: str, rules):
    if "subtotal" in rules and any(w in label for w in SUBTOTAL_WORDS):
        return "subtotal"
    if "total" in rules and any(w in label for w in TOTAL_WORDS) and "小计" not in label:
        return "total"
    return "item"


def _is_section_row(parsed):
    return all(p is None for p in parsed)


def _close(found, expect, rel, ab):
    return abs(found - expect) <= max(ab, rel * abs(expect))


def _fmt(v):
    return str(int(v)) if abs(v - round(v)) < 1e-9 else f"{v:g}"


def check_table(t, rules, rel, ab):
    """返回 (findings, n_checked)；findings 为 FAIL 列表"""
    ncol = len(t["header"])
    header = [h.replace("*", "") for h in t["header"]]
    parsed_rows = [((ln, c), [parse_cell(c[j]) if j < len(c) else None for j in range(ncol)]) for ln, c in t["rows"]]
    kinds = {}  # col -> "num" | "range" | "pct"
    for col in range(ncol):
        cnt = {"num": 0, "range": 0, "pct": 0}
        for _, p in parsed_rows:
            if p[col]:
                cnt[p[col][0]] += 1
        tot = cnt["num"] + cnt["range"] + cnt["pct"]
        if tot and tot >= 0.6 * sum(1 for _, p in parsed_rows if not _is_section_row(p)):
            kinds[col] = max(cnt, key=cnt.get)
    for col, h in enumerate(header):
        if col not in kinds and PCT_HEADER.search(h):
            kinds[col] = "pct"
    fails, n_checked = [], 0

    def fail(ln, msg):
        fails.append({"line": ln, "issue": msg})

    # 区间上下限顺序
    for (ln, _), p in parsed_rows:
        for col, cell in enumerate(p):
            if cell and cell[0] == "range" and cell[1] > cell[2]:
                n_checked += 1
                fail(ln, f"第 {col + 1} 列区间下限大于上限（{_fmt(cell[1])} > {_fmt(cell[2])}）")

    # subtotal / total
    if "subtotal" in rules or "total" in rules:
        block = {c: [0.0, 0.0] for c in kinds}
        block_rows = 0
        all_items = {c: [0.0, 0.0] for c in kinds}
        for (ln, c), p in parsed_rows:
            role = _classify(_label(c), rules) if not _is_section_row(p) else "section"
            if role == "section":
                block = {k: [0.0, 0.0] for k in block}
                block_rows = 0
                continue
            if role == "item":
                block_rows += 1
                for col, cell in enumerate(p):
                    if col in kinds and cell:
                        v = [cell[1], cell[2]] if cell[0] == "range" else [cell[1], cell[1]]
                        block[col][0] += v[0]
                        block[col][1] += v[1]
                        all_items[col][0] += v[0]
                        all_items[col][1] += v[1]
                continue
            if role == "total":  # 合计 = 全部明细之和（小计只做分段复核，合计不依赖小计覆盖是否完整）
                base = all_items
            elif block_rows == 0:
                continue  # 上方没有明细行的小计不校验（明细可能在别处）
            else:
                base = block
            for col, cell in enumerate(p):
                if col not in kinds or not cell or cell[0] == "pct":
                    continue
                lo, hi = (cell[1], cell[2]) if cell[0] == "range" else (cell[1], cell[1])
                n_checked += 1
                name = "小计" if role == "subtotal" else "合计"
                src = "全部明细" if role == "total" else "上方明细"
                if not _close(lo, base[col][0], rel, ab) or not _close(hi, base[col][1], rel, ab):
                    fail(ln, f"第 {col + 1} 列{name}应为 {base[col][0]:g}"
                                 + (f"–{base[col][1]:g}" if cell[0] == "range" else "")
                                 + f"（{src}求和），表内为 {lo:g}" + (f"–{hi:g}" if cell[0] == "range" else ""))
            if role == "subtotal":
                block = {k: [0.0, 0.0] for k in block}
                block_rows = 0

    # pct：基数取占比列左侧的数值列；左侧有多列（如低值/高值）时任一列对上即通过
    if "pct" in rules:
        pct_cols = [c for c, k in kinds.items() if k == "pct"]

        def col_total(bc):
            for (ln, c), p in parsed_rows:
                if _classify(_label(c), ("total",)) == "total" and p[bc] and p[bc][0] == "num":
                    return p[bc][1], ln
            tot = sum(p[bc][1] for (ln, c), p in parsed_rows
                      if _classify(_label(c), ("subtotal", "total")) == "item" and p[bc] and p[bc][0] == "num")
            return tot, None

        for pc in pct_cols:
            bases = [(bc,) + col_total(bc) for bc in range(pc) if kinds.get(bc) == "num"]
            bases = [b for b in bases if b[1] != 0]
            if not bases:
                continue
            for (ln, c), p in parsed_rows:
                if not (p[pc] and p[pc][0] == "pct" and ln not in {b[2] for b in bases}):
                    continue
                expect = [(b[0], p[b[0]][1] / b[1] * 100) for b in bases if p[b[0]] and p[b[0]][0] == "num"]
                if not expect:
                    continue
                n_checked += 1
                decimals = len(c[pc].split("%")[0].split(".")[-1].replace("*", "").strip()) if "." in c[pc] else 0
                tol = 0.6 if decimals == 0 else 0.06
                if all(abs(p[pc][1] - e) > tol for _, e in expect):
                    bc, ev = expect[-1]
                    fail(ln, f"第 {pc + 1} 列占比应为 {ev:.1f}%（按第 {bc + 1} 列 {p[bc][1]:g} ÷ 合计 {bases[-1][1]:g}），表内为 {p[pc][1]:g}%")

    # amount = unit × qty
    if "amount" in rules:
        uc = next((i for i, h in enumerate(header) if UNIT_HEADER.search(h) and kinds.get(i) in ("num", "range")), None)
        qc = next((i for i, h in enumerate(header) if QTY_HEADER.search(h) and kinds.get(i) == "num"), None)
        ac = next((i for i, h in enumerate(header) if AMOUNT_HEADER.search(h) and i not in (uc, qc) and kinds.get(i) in ("num", "range")), None)
        if uc is not None and qc is not None and ac is not None:
            for (ln, c), p in parsed_rows:
                u, q, a = p[uc], p[qc], p[ac]
                if not (u and q and a):
                    continue
                n_checked += 1
                if u[0] == "range" or a[0] == "range":
                    ul, uh = (u[1], u[2]) if u[0] == "range" else (u[1], u[1])
                    al, ah = (a[1], a[2]) if a[0] == "range" else (a[1], a[1])
                    ok = _close(al, ul * q[1], 0.001, 1) and _close(ah, uh * q[1], 0.001, 1)
                    exp = f"{ul * q[1]:g}–{uh * q[1]:g}"
                else:
                    ok = _close(a[1], u[1] * q[1], 0.001, 1)
                    exp = f"{u[1] * q[1]:g}"
                if not ok:
                    fail(ln, f"第 {ac + 1} 列金额应为 {exp}（单价 × 数量），表内为 {c[ac].strip()}")
    return fails, n_checked


def main() -> int:
    ap = argparse.ArgumentParser(description="售前专家团 · 预算表逐格重算闸")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--rel-tol", type=float, default=0.005, help="求和类相对容差（默认 0.5%%）")
    ap.add_argument("--abs-tol", type=float, default=1.0, help="求和类绝对容差（默认 1，吸收取整误差）")
    ap.add_argument("--rules", default="subtotal,total,pct,amount")
    a = ap.parse_args()
    rules = {r.strip() for r in a.rules.split(",") if r.strip()}
    report, any_fail, any_check = [], False, False
    for f in a.files:
        p = Path(f)
        if not p.exists():
            report.append({"file": f, "error": "文件不存在"})
            any_fail = True
            continue
        entry = {"file": f, "tables": 0, "checked": 0, "fails": []}
        try:
            tables = parse_tables(p)
        except Exception as e:  # noqa: BLE001
            report.append({"file": f, "error": f"解析失败：{e}"})
            any_fail = True
            continue
        for t in tables:
            fails, n = check_table(t, rules, a.rel_tol, a.abs_tol)
            entry["tables"] += 1
            entry["checked"] += n
            entry["fails"] += fails
        any_check = any_check or entry["checked"] > 0
        any_fail = any_fail or bool(entry["fails"])
        report.append(entry)
    if a.json:
        print(json.dumps({"status": "PASS" if not any_fail else "FAIL", "files": report}, ensure_ascii=False, indent=2))
    else:
        print("预算表逐格重算")
        print("-" * 56)
        for e in report:
            if "error" in e:
                print(f"  ERROR {e['file']}：{e['error']}")
                continue
            tag = "PASS" if not e["fails"] else "FAIL"
            print(f"  {tag}  {e['file']}｜表格 {e['tables']} 张｜校验 {e['checked']} 格｜问题 {len(e['fails'])} 处")
            for x in e["fails"]:
                print(f"        L{x['line']}  {x['issue']}")
        print("-" * 56)
        if not any_check and not any_fail:
            print("结果：NO-CHECK（没有可校验的数字结构）")
        else:
            print(f"结果：{'PASS' if not any_fail else 'FAIL'}")
    if any_fail:
        return 1
    return 0 if any_check else 2


if __name__ == "__main__":
    sys.exit(main())
