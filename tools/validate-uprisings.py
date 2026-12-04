#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/validate-uprisings.py — 农民起义与叛乱政权叠加层（data/eras/uprisings.geojson）校验门禁

校验项：
  1. 顶层必须为 GeoJSON FeatureCollection；
  2. 几何必须为非空、拓扑合法的 Polygon 或 MultiPolygon，坐标在合法经纬度范围内；
  3. 必填属性齐全：id, NAME, name_zh, ctrl, start_year, end_year, against, leader, stage, source；
  4. ctrl 仅允许 "uprising"（农民起义/革命光复）或 "rebel"（宗室/藩镇/军阀叛乱）；
  5. start_year <= end_year 且落于 [-221, 1918] 时间轴区间内；
  6. id 唯一、_c（标注锚点 [lon, lat]）合法且落在多边形内部或近邻。

用法：python tools/validate-uprisings.py [path]
退出码：0=通过，1=存在硬错误
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from shapely.geometry import Point, shape
from shapely.validation import explain_validity

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "data/eras/uprisings.geojson"
VALID_CTRL = {"uprising", "rebel"}
REQUIRED_STR = ("id", "NAME", "name_zh", "ctrl", "against", "leader", "stage", "source")


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PATH
    if not target.is_file():
        print(f"✗ 文件不存在: {target}", file=sys.stderr)
        return 1

    try:
        fc = json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"✗ JSON 解析失败: {exc}", file=sys.stderr)
        return 1

    errors: list[str] = []
    warnings: list[str] = []

    if fc.get("type") != "FeatureCollection" or not isinstance(fc.get("features"), list):
        print("✗ 顶层必须为 GeoJSON FeatureCollection", file=sys.stderr)
        return 1

    feats = fc["features"]
    if not feats:
        print("✗ features 为空", file=sys.stderr)
        return 1

    seen_ids: set[str] = set()
    by_ctrl = {"uprising": 0, "rebel": 0}

    for idx, f in enumerate(feats, 1):
        p = f.get("properties") or {}
        fid = str(p.get("id") or f"#{idx}")
        tag = f"#{idx}({fid})"

        for k in REQUIRED_STR:
            val = p.get(k)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"{tag}: 缺少必填字符串字段 '{k}'")

        if isinstance(p.get("id"), str) and p["id"]:
            if p["id"] in seen_ids:
                errors.append(f"{tag}: 重复 id '{p['id']}'")
            seen_ids.add(p["id"])

        ctrl = p.get("ctrl")
        if ctrl not in VALID_CTRL:
            errors.append(f"{tag}: ctrl='{ctrl}' 非法，仅允许 {sorted(VALID_CTRL)}")
        else:
            by_ctrl[ctrl] += 1

        sy, ey = p.get("start_year"), p.get("end_year")
        if not isinstance(sy, int) or not isinstance(ey, int):
            errors.append(f"{tag}: start_year / end_year 必须为整数 ({sy}, {ey})")
        else:
            if sy > ey:
                errors.append(f"{tag}: start_year({sy}) > end_year({ey})")
            if sy < -221 or ey > 1918:
                errors.append(f"{tag}: 年份区间 [{sy}, {ey}] 超出时间轴 [-221, 1918]")

        g_dict = f.get("geometry") or {}
        gtype = g_dict.get("type")
        if gtype not in ("Polygon", "MultiPolygon"):
            errors.append(f"{tag}: geometry.type 必须为 Polygon/MultiPolygon，实际为 '{gtype}'")
            continue

        try:
            g = shape(g_dict)
            if g.is_empty:
                errors.append(f"{tag}: 几何为空")
            elif not g.is_valid:
                errors.append(f"{tag}: 拓扑无效 — {explain_validity(g)}")
            else:
                minx, miny, maxx, maxy = g.bounds
                if minx < 65 or maxx > 145 or miny < 15 or maxy > 58:
                    warnings.append(f"{tag}: 边界超出东亚常见范围 {[round(v, 2) for v in g.bounds]}")
                if g.area < 0.08:
                    warnings.append(f"{tag}: 面积过小 ({g.area:.3f} 度²)")
                c = p.get("_c")
                if not isinstance(c, list) or len(c) != 2 or not all(isinstance(v, (int, float)) for v in c):
                    errors.append(f"{tag}: 缺少合法标注锚点 _c ([lon, lat])")
                elif not g.buffer(0.15).contains(Point(c[0], c[1])):
                    warnings.append(f"{tag}: 标注锚点 _c={c} 未落于多边形内部")
        except Exception as exc:
            errors.append(f"{tag}: Shapely 解析失败 — {exc}")

    print(
        f"起义/叛乱叠加层校验完成：{len(feats)} 条要素 "
        f"(农民起义/光复 uprising={by_ctrl['uprising']}，叛乱割据 rebel={by_ctrl['rebel']})，"
        f"错误 {len(errors)}，提醒 {len(warnings)}"
    )
    for w in warnings:
        print(f"  ! {w}")
    if errors:
        for e in errors:
            print(f"  ✗ {e}", file=sys.stderr)
        return 1
    print("✓ 起义/叛乱叠加层校验通过（0 错误）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
