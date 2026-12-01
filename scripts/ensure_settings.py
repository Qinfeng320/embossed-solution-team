# -*- coding: utf-8 -*-
"""ensure_settings.py —— 分享/打包前补齐运行态声明文件（PR-038）

背景：团队型专家包要求根目录存在 `settings.json`（内容为团长 ID），
但它同时是平台运行态文件——专家停用或会话切换时会被自动清理。
于是分享/打包校验会间歇性报 “Team type must have settings.json”，
每次都要手工补一个文件。

本脚本从 `plugin.json` 读取团长 ID 并幂等写入 `settings.json`，
随后可直接跑官方校验与一致性校验。放在分享流程第一步即可。

用法：
    python scripts/ensure_settings.py [包目录]
    缺省包目录 = 本脚本所在目录的上一级

退出码：0 = 文件已就位；1 = 无法确定团长 ID 或写入失败
"""
import json
import os
import sys


def main():
    pkg = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    meta_path = os.path.join(pkg, ".codebuddy-plugin", "plugin.json")

    if not os.path.isfile(meta_path):
        sys.stderr.write(f"[ensure_settings] 找不到清单文件：{meta_path}\n")
        return 1
    try:
        meta = json.load(open(meta_path, encoding="utf-8"))
    except Exception as e:
        sys.stderr.write(f"[ensure_settings] 清单文件无法解析：{e}\n")
        return 1

    lead = meta.get("agentName") or (meta.get("teamInfo") or {}).get("leadAgent")
    if not lead:
        sys.stderr.write("[ensure_settings] 清单里没有团长 ID（agentName / teamInfo.leadAgent），"
                         "非团队型包无需本文件\n")
        return 1

    want = {"agent": lead}
    target = os.path.join(pkg, "settings.json")

    if os.path.isfile(target):
        try:
            cur = json.load(open(target, encoding="utf-8"))
        except Exception:
            cur = None
        if cur == want:
            print(f"[ensure_settings] 已在位：{target} → {{'agent': '{lead}'}}")
            return 0

    try:
        with open(target, "w", encoding="utf-8") as f:
            json.dump(want, f, ensure_ascii=False, indent=2)
            f.write("\n")
    except Exception as e:
        sys.stderr.write(f"[ensure_settings] 写入失败：{e}\n")
        return 1

    print(f"[ensure_settings] 已补齐：{target} → {{'agent': '{lead}'}}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
