#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/audit-temporal.py — MAPDEX 时序一致性自动校验门禁

检查全库时序对齐与常见跨代错标：
  1. data/eras/index.json：切片文件均存在、effectiveSince 严格递增、且 since <= y < next_since；
  2. data/refinements/*.geojson：精修母本声明的目标切片均已合入 data/eras/；
  3. contributions/*/*.geojson：带 era_years 的边界线全部绑定到合法切片，且 start_year/end_year 与绑定切片的接管区间严丝合缝；
  4. 存量切片常见跨代错标黑名单（东晋/北宋/奈良/金帐汗国等）；
  5. data/cities.json 与 data/geography.json 的起止年份与角色区间合法性；
  6. 输出 events.json 与当前切片体系的平均滞后统计。

用法：python tools/audit-temporal.py
退出码：0=通过，1=存在硬错误
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMELINE_MIN = -221
TIMELINE_MAX = 1918


def effective_since(entry: dict) -> int:
    return int(entry["since"]) if isinstance(entry.get("since"), int) else int(entry["y"])


def pick_era(eras: list[dict], year: int) -> dict:
    best = None
    for e in eras:
        if effective_since(e) <= year:
            best = e
        else:
            break
    return best or eras[0]


def main() -> int:
    errors: list[str] = []
    warnings: list[str] = []

    manifest_path = ROOT / "data/eras/index.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    eras: list[dict] = manifest["eras"]

    # 1. index.json 检查：文件存在、since 严格递增、since <= y < next_since
    slice_ranges: dict[int, tuple[int, int]] = {}
    slice_data: dict[int, dict] = {}
    prev_since = None
    for i, e in enumerate(eras):
        y = int(e["y"])
        s = effective_since(e)
        next_s = effective_since(eras[i + 1]) if i + 1 < len(eras) else TIMELINE_MAX + 1
        end_y = next_s - 1
        p = ROOT / "data/eras" / e["f"]
        if not p.is_file():
            errors.append(f"[index.json] 切片文件缺失: {e['f']} (y={y})")
            continue
        if prev_since is not None and s <= prev_since:
            errors.append(f"[index.json] 切片 {y} 的 since={s} 未严格大于前一片 {prev_since}")
        if not (s <= y < next_s):
            errors.append(f"[index.json] 切片 {y} 标称年份未落在自身接管区间 [{s}, {end_y}] 内")
        prev_since = s
        slice_ranges[y] = (s, end_y)
        slice_data[y] = json.loads(p.read_text(encoding="utf-8"))

    # 2. refinements 是否均已合入目标切片
    ref_dir = ROOT / "data/refinements"
    if ref_dir.is_dir():
        for rp in sorted(ref_dir.glob("*.geojson")):
            rfc = json.loads(rp.read_text(encoding="utf-8"))
            feats = rfc.get("features", [])
            by_year: dict[int, list[dict]] = {}
            for f in feats:
                for y in f.get("properties", {}).get("years") or []:
                    by_year.setdefault(int(y), []).append(f)
            for y, rfeats in sorted(by_year.items()):
                if y not in slice_data:
                    errors.append(f"[refinements] {rp.name} 目标切片 {y} 不在 index.json 中")
                    continue
                s_by_name = {f["properties"].get("NAME"): f["properties"] for f in slice_data[y]["features"]}
                merged = 0
                for rf in rfeats:
                    nm = rf["properties"].get("NAME")
                    rsrc = str(rf["properties"].get("source") or "")
                    if nm in s_by_name and rsrc and rsrc[:16] in str(s_by_name[nm].get("source") or ""):
                        merged += 1
                if merged == 0:
                    errors.append(f"[refinements] {rp.name} 尚未合入切片 {y} (0/{len(rfeats)})")

    # 3. contributions 与切片绑定一致性检查
    for cp_str in sorted(glob.glob(str(ROOT / "contributions/*/*.geojson"))):
        cp = Path(cp_str)
        cfc = json.loads(cp.read_text(encoding="utf-8"))
        for idx, f in enumerate(cfc.get("features", []), 1):
            p = f.get("properties", {})
            sy, ey = p.get("start_year"), p.get("end_year")
            era_years = p.get("era_years")
            if era_years is not None:
                if not isinstance(era_years, list) or not era_years or not all(isinstance(v, int) for v in era_years):
                    errors.append(f"[contributions] {cp.name} #{idx}: era_years 非法 {era_years}")
                    continue
                missing_y = [v for v in era_years if v not in slice_ranges]
                if missing_y:
                    errors.append(f"[contributions] {cp.name} #{idx}: era_years 含未知切片 {missing_y}")
                    continue
                # 检查连续区间与 start_year / end_year 是否一致
                min_s = min(slice_ranges[v][0] for v in era_years)
                max_e = max(slice_ranges[v][1] for v in era_years)
                if sy != min_s or ey != max_e:
                    errors.append(
                        f"[contributions] {cp.name} #{idx}: start/end [{sy}, {ey}] "
                        f"与绑定切片 {era_years} 接管区间 [{min_s}, {max_e}] 不一致"
                    )
                # 确认区间内每年 pick_era 都命中 era_years
                for y in range(min_s, max_e + 1):
                    py = int(pick_era(eras, y)["y"])
                    if py not in era_years:
                        errors.append(f"[contributions] {cp.name} #{idx}: 年份 {y} 命中未绑定切片 {py}")
                        break

    # 4. 切片存量跨代错标黑名单
    for e in eras:
        y = int(e["y"])
        sfc = slice_data.get(y)
        if not sfc:
            continue
        for f in sfc["features"]:
            pr = f.get("properties", {})
            nm = pr.get("NAME", "")
            nz = pr.get("_nz", "")
            if nz == "西晋" and y >= 317:
                errors.append(f"[anachronism] slice {y}: {nm} 误标为 西晋")
            elif nz == "南宋" and y < 1127:
                errors.append(f"[anachronism] slice {y}: {nm} 误标为 南宋")
            elif nz == "北宋" and y >= 1127:
                errors.append(f"[anachronism] slice {y}: {nm} 误标为 北宋")
            elif nz == "金帐汗国" and y >= 1503:
                errors.append(f"[anachronism] slice {y}: {nm} 误标为 金帐汗国")
            elif nz == "飞鸟时代日本" and y >= 710:
                errors.append(f"[anachronism] slice {y}: {nm} 误标为 飞鸟时代日本")
            elif nz == "西汉" and y >= 9:
                errors.append(f"[anachronism] slice {y}: {nm} 误标为 西汉")
            elif nz == "东汉" and y >= 221:
                errors.append(f"[anachronism] slice {y}: {nm} 误标为 东汉")

    # 5. cities.json 与 geography.json 时序检查
    cities = json.loads((ROOT / "data/cities.json").read_text(encoding="utf-8"))
    for c in cities:
        cf, ct = c.get("from"), c.get("to")
        if cf is not None and ct is not None and ct < cf:
            errors.append(f"[cities] {c['name']}: to({ct}) < from({cf})")
        roles = sorted(c.get("roles", []), key=lambda r: (r[0], r[1]))
        for r in roles:
            rf, rt = r[0], r[1]
            if rt < rf:
                errors.append(f"[cities] {c['name']}: role {r} 结束早于开始")
            if cf is not None and rf < cf:
                errors.append(f"[cities] {c['name']}: role {r} 早于城市建城年 from={cf}")
            if ct is not None and rt > ct:
                errors.append(f"[cities] {c['name']}: role {r} 晚于城市止年 to={ct}")
        for i in range(len(roles) - 1):
            if roles[i][1] >= roles[i + 1][0]:
                errors.append(f"[cities] {c['name']}: 角色区间重叠 {roles[i]} 与 {roles[i + 1]}")

    geo = json.loads((ROOT / "data/geography.json").read_text(encoding="utf-8"))
    for f in geo.get("features", []):
        p = f.get("properties", {})
        sy = p.get("start_year", p.get("from"))
        ey = p.get("end_year", p.get("to"))
        if isinstance(sy, int) and isinstance(ey, int) and ey < sy:
            errors.append(f"[geography] {p.get('name')}: end({ey}) < start({sy})")

    uprisings_path = ROOT / "data/eras/uprisings.geojson"
    if uprisings_path.is_file():
        ufc = json.loads(uprisings_path.read_text(encoding="utf-8"))
        for idx, f in enumerate(ufc.get("features", []), 1):
            p = f.get("properties", {})
            sy, ey = p.get("start_year"), p.get("end_year")
            ctrl = p.get("ctrl")
            if ctrl not in ("uprising", "rebel"):
                errors.append(f"[uprisings] #{idx}({p.get('id')}): 非法 ctrl={ctrl}")
            if not isinstance(sy, int) or not isinstance(ey, int) or ey < sy:
                errors.append(f"[uprisings] #{idx}({p.get('id')}): 非法起止年 [{sy}, {ey}]")

    # 6. events.json 与切片对齐统计
    events = json.loads((ROOT / "events.json").read_text(encoding="utf-8"))
    abs_diffs = [abs(int(ev["year"]) - int(pick_era(eras, int(ev["year"]))["y"])) for ev in events]
    avg_diff = sum(abs_diffs) / len(abs_diffs) if abs_diffs else 0.0
    max_diff = max(abs_diffs) if abs_diffs else 0

    print(f"时序审计完成：切片 {len(eras)} 个，事件 {len(events)} 条（事件与切片标称年平均差 {avg_diff:.1f} 年，最大差 {max_diff} 年）")
    if warnings:
        print(f"提醒 ({len(warnings)}):")
        for w in warnings:
            print("  !", w)
    if errors:
        print(f"✗ 发现 {len(errors)} 项时序错误：", file=sys.stderr)
        for er in errors:
            print("  -", er, file=sys.stderr)
        return 1
    print("✓ 全部时序一致性门禁通过（0 错误）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
