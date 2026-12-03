#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
model_roster.py — 平台模型清单抽取与差异比对

把「平台现在有哪些模型、各多少倍率、能力参数变没变」交给脚本，不靠人工截图盘点。
读取 WorkBuddy 本地产品配置缓存（acc-product-config-v3-*.json，按修改时间取最新），
抽取全部带倍率的可选模型，与基准快照逐项比对，输出四类差异：

  新增      当前有、基准没有（新上架）
  下线      基准有、当前没有（下架或改名）
  倍率变化  同一 id 的 credits 变了（直接改成本口径）
  能力参数  输入/输出上限、视觉、推理开关变了（决定岗位能不能用，如输出上限减半）

用法：
  python model_roster.py                  # 与基准快照比对
  python model_roster.py --list           # 只列当前全量清单
  python model_roster.py --snapshot       # 用当前清单覆盖基准快照
  python model_roster.py --config <路径>  # 指定配置文件（默认自动找最新）
  python model_roster.py --json           # 机器可读输出
  python model_roster.py --quiet          # 只输出差异与结论行

退出码：0 = 与基准一致；1 = 有变化；2 = 找不到配置或解析失败
       退出码 1 不是错误：说明本轮需要进第二步查外部评测（model-dispatch.md §八）。
注意：只读平台配置，不判断模型能力好坏（那是外部评测与岗位判据的事）。
"""
import argparse
import glob
import json
import os
import sys
from datetime import datetime
from pathlib import Path

BASELINE_NAME = "model-roster-baseline.json"
CONFIG_GLOB = "acc-product-config-v3-*.json"


def _safe_print(text=""):
    try:
        print(text)
    except UnicodeEncodeError:
        sys.stdout.buffer.write((text + "\n").encode("utf-8", "replace"))


def default_baseline_path():
    return Path(__file__).resolve().parent.parent / "references" / BASELINE_NAME


def cache_dirs():
    dirs = []
    env = os.environ.get("WORKBUDDY_CACHE_DIR")
    if env:
        dirs.append(Path(env))
    home = Path.home()
    dirs.append(home / ".workbuddy" / "cache")
    up = os.environ.get("USERPROFILE")
    if up:
        dirs.append(Path(up) / ".workbuddy" / "cache")
    return dirs


def find_latest_config(explicit=None):
    if explicit:
        p = Path(explicit).expanduser()
        return p if p.is_file() else None
    hits = []
    for d in cache_dirs():
        if d.is_dir():
            hits.extend(Path(f) for f in glob.glob(str(d / CONFIG_GLOB)))
    if not hits:
        return None
    return max(hits, key=lambda p: p.stat().st_mtime)


def norm_credit(raw):
    if raw is None:
        return None
    s = str(raw).strip().lower().replace("x", "").replace("×", "")
    if not s:
        return None
    try:
        return round(float(s), 4)
    except ValueError:
        return None


def walk_models(node, out):
    if isinstance(node, dict):
        if node.get("id") and node.get("name") and "credits" in node:
            mid = str(node["id"])
            rec = {
                "name": str(node.get("name")),
                "credits": norm_credit(node.get("credits")),
                "max_input": node.get("maxInputTokens"),
                "max_output": node.get("maxOutputTokens"),
                "images": bool(node.get("supportsImages")),
                "reasoning": bool(node.get("supportsReasoning")),
            }
            old = out.get(mid)
            # 同一 id 可能出现在多处：保留字段最全的一条
            if old is None or _score(rec) > _score(old):
                out[mid] = rec
        for v in node.values():
            walk_models(v, out)
    elif isinstance(node, list):
        for v in node:
            walk_models(v, out)


def _score(rec):
    return sum(1 for k in ("credits", "max_input", "max_output") if rec.get(k) is not None)


def extract(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    models = {}
    walk_models(data, models)
    return {k: v for k, v in models.items() if v.get("credits") is not None}


def load_baseline(path):
    p = Path(path)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None


def fmt_credit(c):
    return "—" if c is None else f"{c:.2f}x"


def fmt_int(n):
    return "—" if n is None else f"{n:,}"


def diff_models(cur, base_models):
    added = sorted(set(cur) - set(base_models))
    gone = sorted(set(base_models) - set(cur))
    credit_changed, caps_changed = [], []
    for mid in sorted(set(cur) & set(base_models)):
        c, b = cur[mid], base_models[mid]
        if c.get("credits") != b.get("credits"):
            credit_changed.append((mid, b.get("credits"), c.get("credits")))
        fields = []
        for k, label in (("max_input", "输入上限"), ("max_output", "输出上限"),
                         ("images", "视觉"), ("reasoning", "推理")):
            if c.get(k) != b.get(k):
                fields.append(f"{label} {b.get(k)} → {c.get(k)}")
        if fields:
            caps_changed.append((mid, fields))
    return added, gone, credit_changed, caps_changed


def print_table(models, title):
    _safe_print(title)
    _safe_print(f"{'倍率':>8}  {'名称':<30} {'id':<28} {'输入':>10} {'输出':>8}  视觉 推理")
    for mid, r in sorted(models.items(), key=lambda kv: (kv[1].get("credits") or 0, kv[0])):
        _safe_print(
            f"{fmt_credit(r.get('credits')):>8}  {r.get('name','')[:30]:<30} {mid[:28]:<28} "
            f"{fmt_int(r.get('max_input')):>10} {fmt_int(r.get('max_output')):>8}  "
            f"{'是' if r.get('images') else '否':<4} {'是' if r.get('reasoning') else '否'}"
        )
    _safe_print(f"共 {len(models)} 个模型\n")


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--config", help="产品配置文件路径；默认自动找最新的 acc-product-config-v3-*.json")
    ap.add_argument("--baseline", default=str(default_baseline_path()), help="基准快照路径")
    ap.add_argument("--snapshot", action="store_true", help="用当前清单覆盖基准快照")
    ap.add_argument("--list", action="store_true", dest="list_only", help="只列当前全量清单，不比对")
    ap.add_argument("--json", action="store_true", dest="as_json", help="机器可读输出")
    ap.add_argument("--quiet", action="store_true", help="只输出差异与结论")
    args = ap.parse_args()

    cfg = find_latest_config(args.config)
    if cfg is None:
        _safe_print("找不到产品配置文件（acc-product-config-v3-*.json）。")
        _safe_print("处置：改用客户端模型选择面板人工核对，并把截图要点记入复核记录。")
        return 2

    try:
        cur = extract(cfg)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        _safe_print(f"读取配置失败：{exc}")
        return 2
    if not cur:
        _safe_print("配置里没有解析到任何带倍率的模型，可能是格式变了。")
        return 2

    mtime = datetime.fromtimestamp(cfg.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    base = load_baseline(args.baseline)

    if args.list_only:
        if args.as_json:
            _safe_print(json.dumps({"config": str(cfg), "models": cur}, ensure_ascii=False, indent=2))
            return 0
        print_table(cur, f"平台模型清单（{cfg.name}，更新于 {mtime}）")
        return 0

    if args.snapshot or base is None:
        payload = {
            "captured_at": datetime.now().strftime("%Y-%m-%d"),
            "source": cfg.name,
            "note": "由 scripts/model_roster.py --snapshot 生成；复核规则见 model-dispatch.md §八",
            "models": cur,
        }
        Path(args.baseline).parent.mkdir(parents=True, exist_ok=True)
        Path(args.baseline).write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        if args.snapshot:
            _safe_print(f"已写入基准快照：{args.baseline}（{len(cur)} 个模型）")
            return 0
        _safe_print(f"未找到基准快照，已按当前清单生成：{args.baseline}（{len(cur)} 个模型）")
        return 1

    base_models = base.get("models", {})
    added, gone, credit_changed, caps_changed = diff_models(cur, base_models)
    changed = bool(added or gone or credit_changed or caps_changed)

    if args.as_json:
        _safe_print(json.dumps({
            "config": str(cfg),
            "config_updated": mtime,
            "baseline": args.baseline,
            "baseline_captured": base.get("captured_at"),
            "count_current": len(cur),
            "count_baseline": len(base_models),
            "added": added,
            "gone": gone,
            "credit_changed": credit_changed,
            "caps_changed": caps_changed,
            "changed": changed,
        }, ensure_ascii=False, indent=2))
        return 1 if changed else 0

    if not args.quiet:
        _safe_print(f"配置：{cfg.name}（更新于 {mtime}）")
        _safe_print(f"基准：{args.baseline}（{base.get('captured_at','—')} 抓取，{len(base_models)} 个模型）")
        _safe_print(f"当前：{len(cur)} 个模型\n")

    if not changed:
        _safe_print("结论：与基准一致，本轮无需外部检索。")
        return 0

    if added:
        _safe_print(f"新增 {len(added)} 个：")
        for mid in added:
            r = cur[mid]
            _safe_print(f"  + {r['name']} ({mid})  {fmt_credit(r.get('credits'))}  "
                        f"输入 {fmt_int(r.get('max_input'))} / 输出 {fmt_int(r.get('max_output'))}  "
                        f"视觉 {'是' if r.get('images') else '否'}  推理 {'是' if r.get('reasoning') else '否'}")
    if gone:
        _safe_print(f"下线 {len(gone)} 个：")
        for mid in gone:
            _safe_print(f"  - {base_models[mid].get('name','')} ({mid})")
    if credit_changed:
        _safe_print(f"倍率变化 {len(credit_changed)} 个：")
        for mid, old, new in credit_changed:
            _safe_print(f"  ~ {cur[mid]['name']} ({mid})  {fmt_credit(old)} → {fmt_credit(new)}")
    if caps_changed:
        _safe_print(f"能力参数变化 {len(caps_changed)} 个：")
        for mid, fields in caps_changed:
            _safe_print(f"  ~ {cur[mid]['name']} ({mid})  " + "；".join(fields))

    n = len(added) + len(gone) + len(credit_changed) + len(caps_changed)
    _safe_print(f"\n结论：有变化（{n} 项）→ 进第二步查外部评测，按 model-dispatch.md §八 判定。")
    _safe_print("提示：确认处置后跑 --snapshot 更新基准，并在 model-review-log.md 记一行。")
    return 1


if __name__ == "__main__":
    sys.exit(main())
