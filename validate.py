#!/usr/bin/env python3
"""
validate.py — ciaoyong-gantt 發布前驗證（schema ＋ 公開紅線樣態掃描）

用法：
    python3 validate.py            # 驗 gantt.json ＋ 掃描 gantt.json/README.md/index.html
    python3 validate.py <file>...  # 只驗指定檔

紅線補充：已知人名等在地黑名單可放本機檔（不入 repo），
以環境變數 GANTT_BLOCKLIST 指定路徑，一行一詞。
"""
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path


def is_real_date(s) -> bool:
    """格式正確且真實存在（擋 2026-99-99 這類會被 JS Date 滾動的值）。"""
    try:
        datetime.strptime(str(s), "%Y-%m-%d")
        return True
    except (ValueError, TypeError):
        return False


STATUSES = {"idle", "active", "done", "blocked", "milestone"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
# 這兩張週期卡必須保留 start／end（外部的週期檢查靠它們推算）
MUST_DATED = {"audit-geo-cycle", "audit-tech-cycle"}
WARNINGS: list[str] = []          # 只警告、不擋發布
MISSING_DURATION: list[str] = []  # 未完成卻缺 duration 的卡 id（暫時只警告，各線補完後再轉錯誤）

SENSITIVE = [
    ("電話樣態", re.compile(r"(?<!\d)09\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)|(?<!\d)0[2-8][-\s]?\d{3,4}[-\s]?\d{4}(?!\d)")),
    ("Email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("客戶 H 碼", re.compile(r"H-\d{9}")),
    ("舊客戶代號", re.compile(r"(?<![A-Za-z])C-\d{3,}")),
    ("統編樣態", re.compile(r"統編[^0-9]{0,4}\d{8}")),
    ("LINE ID 樣態", re.compile(r"(?<![\w@])@(?=[a-z0-9]*\d)[a-z0-9]{4,}(?![\w])")),  # 必含數字，排除 CSS @media 等
    ("非 GitHub 外部連結", re.compile(r"https?://(?!github\.com|ciaoyong\.github\.io|www\.w3\.org)[^\s\"')]+")),
]


def check_schema(path: Path) -> list[str]:
    errs = []
    try:
        j = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return [f"{path}: JSON 解析失敗 — {e}"]
    if not isinstance(j.get("meta"), dict) or not DATE_RE.match(j["meta"].get("updated", "")):
        errs.append("meta.updated 缺漏或非 YYYY-MM-DD")
    phases = j.get("phases")
    if not isinstance(phases, list) or not phases:
        return errs + ["phases 缺漏或為空"]
    ids = set()
    all_ids = set()
    for p in phases:
        for t in p.get("tasks", []):
            all_ids.add(t.get("id", ""))
    for p in phases:
        if not ID_RE.match(str(p.get("id", ""))):
            errs.append(f"phase id 不合法：{p.get('id')}")
        for t in p.get("tasks", []):
            tid = str(t.get("id", ""))
            label = t.get("name") or tid
            if not ID_RE.match(tid):
                errs.append(f"任務 id 不合法：{tid}")
            if tid in ids:
                errs.append(f"任務 id 重複：{tid}")
            ids.add(tid)
            if not t.get("name"):
                errs.append(f"任務 {tid} 缺 name")
            if t.get("status") not in STATUSES:
                errs.append(f"「{label}」status 不合法：{t.get('status')}")
            pr = t.get("progress")
            if not (isinstance(pr, int) and 0 <= pr <= 100):
                errs.append(f"「{label}」progress 須為 0–100 整數")
            if t.get("status") == "done" and pr != 100:
                errs.append(f"「{label}」done 但 progress ≠ 100")
            # 起迄日選填（板主 2026-12-12 裁）：沒寫（缺欄位、空字串、null）就是「待排程」；有寫才驗
            has = {d: t.get(d) not in (None, "") for d in ("start", "end")}
            for d in ("start", "end"):
                if not has[d]:
                    continue
                if not DATE_RE.match(str(t[d])):
                    errs.append(f"「{label}」{d} 非 YYYY-MM-DD")
                elif not is_real_date(t[d]):
                    errs.append(f"「{label}」{d} 不是真實存在的日期：{t[d]}")
            if has["start"] != has["end"]:
                WARNINGS.append(f"「{label}」只填了 start 或 end 其一，畫面會當成待排程")
            if has["start"] and has["end"] and DATE_RE.match(str(t["start"])) \
                    and DATE_RE.match(str(t["end"])) and t["end"] < t["start"]:
                errs.append(f"「{label}」end 早於 start")
            if tid in MUST_DATED and not (has["start"] and has["end"]):
                errs.append(f"「{label}」必須有 start 與 end（週期檢查靠這兩個日期）")
            # duration＝工作天數（週一至五，不含國定假日），非負整數，里程碑填 0
            if "duration" in t:
                du = t["duration"]
                if isinstance(du, bool) or not isinstance(du, int) or du < 0:
                    errs.append(f"「{label}」duration 須為非負整數（工作天數）")
            elif t.get("status") != "done":
                MISSING_DURATION.append(tid)
            # deps 欄位必須存在且為陣列（可為空陣列）
            if not isinstance(t.get("deps"), list):
                errs.append(f"「{label}」deps 欄位必須存在且為陣列（無前置就寫 []）")
                continue
            for dep in t["deps"]:
                if dep not in all_ids:
                    errs.append(f"「{label}」的前置 {dep} 不存在")
    return errs


def scan_sensitive(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    errs = []
    for name, pat in SENSITIVE:
        for m in pat.finditer(text):
            errs.append(f"{path.name}: {name} → {m.group(0)[:40]}")
    bl_path = os.environ.get("GANTT_BLOCKLIST")
    if bl_path and Path(bl_path).exists():
        for word in Path(bl_path).read_text(encoding="utf-8").split():
            if word and word in text:
                errs.append(f"{path.name}: 黑名單詞命中 → {word}")
    else:
        # 未設或檔不在＝黑名單這一道沒有跑。以前靜默跳過、照印通過（2026-10-22 自盤查出從未執行）；
        # 現在出聲但不擋——要不要列為錯誤由板主裁（2026-10-24）
        print(f"⚠ {path.name}: 人名黑名單未掃（GANTT_BLOCKLIST "
              f"{'未設定' if not bl_path else '指向不存在的檔'}），只掃了內建樣態", file=sys.stderr)
    return errs


def main():
    here = Path(__file__).parent
    # pdca.json 也走 update_gantt.py 發布，一併掃（2026-10-22；不存在則略過）
    defaults = [here / "gantt.json", here / "pdca.json", here / "README.md", here / "index.html"]
    targets = [Path(a) for a in sys.argv[1:]] or [p for p in defaults if p.name != "pdca.json" or p.exists()]
    errs = []
    for p in targets:
        if not p.exists():
            errs.append(f"{p}: 檔案不存在")
            continue
        if p.name == "gantt.json":
            errs += check_schema(p)
        errs += scan_sensitive(p)
    if MISSING_DURATION:
        print(f"⚠ 工作天數（duration）：{len(MISSING_DURATION)} 張未完成的卡尚未填，暫只警告、不擋發布", file=sys.stderr)
    for w in WARNINGS:
        print(f"⚠ {w}", file=sys.stderr)
    if errs:
        for e in errs:
            print(f"  ✗ {e}", file=sys.stderr)
        raise SystemExit(f"驗證失敗：{len(errs)} 項。修正後才可 push。")
    print("✅ 驗證通過（schema ＋ 紅線樣態）", file=sys.stderr)


if __name__ == "__main__":
    main()
