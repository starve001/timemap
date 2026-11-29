#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tools/refine-eras.py — 路线二时代切片精修合片与校验工具

将 data/refinements/*.geojson 中的精修政权矢量（未简化母本）幂等合入 data/eras/world_*.geojson：
  1. 自动按 NAME 聚合多面（Polygon / MultiPolygon -> 规范 Polygon 或 MultiPolygon）；
  2. 支持 replace（默认，保留 Cliopatria 全部原属性）与 insert + subtract_from（拆分/挖除巨型政权，如从 1279 Mongol Empire 拆出 Yuan Dynasty）；
  3. 可选 --clip-neighbors（对重叠的实控邻国做几何差集裁边，避免半透明压盖脏边）与 --clip-land（按 1:10m 陆地或 natural-earth.geojson 裁剪沿海锯齿）；
  4. 仅简化本次精修/改动的要素（Shapely 拓扑保形简化 + 3 位小数截断），绝不误伤其余切片；
  5. 自动重算 _a / _c 并补齐 name-zh.json 的 _nz / _sz，默认 --dry-run 预演，加 --apply 才落盘；
  6. 提供 --validate 独立门禁模式，检验切片几何合法性、闭环、坐标范围、属性完整度与实控重叠告警。

用法示例：
  python tools/refine-eras.py data/refinements/yuan_1300.geojson --years 1300 --clip-neighbors --clip-land
  python tools/refine-eras.py data/refinements/yuan_1300.geojson --years 1300 --clip-neighbors --clip-land --apply
  python tools/refine-eras.py --validate data/eras/world_1300.geojson
"""
from __future__ import annotations

import argparse
import difflib
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from shapely.geometry import GeometryCollection, MultiPolygon, Polygon, box, mapping, shape
from shapely.ops import unary_union
from shapely.validation import explain_validity, make_valid

ROOT = Path(__file__).resolve().parent.parent
ERAS_DIR = ROOT / "data" / "eras"
NAME_ZH_PATH = ERAS_DIR / "name-zh.json"
NE_GEOJSON_PATH = ROOT / "data" / "basemap" / "natural-earth.geojson"
NE_10M_SHP_PATH = ROOT / ".tmp-basemap-src" / "unpacked" / "ne_10m_land" / "ne_10m_land.shp"

# 与 tools/add-nz.js 保持一致的数据源勘误表
ZH_CORRECTIONS: dict[str, dict[str, str]] = {
    "world_330.geojson": {"Western Jin": "东晋"},
    "world_376.geojson": {"Western Jin": "东晋"},
    "world_400.geojson": {"Western Jin": "东晋"},
    "world_741.geojson": {"Asuka Japan": "奈良时代日本"},
    "world_1100.geojson": {"Southern Song": "北宋"},
    "world_1600.geojson": {"Golden Horde": "蒙古诸部（喀尔喀）"},
    "world_1650.geojson": {"Golden Horde": "喀尔喀蒙古"},
}


def file_for_year(year: int) -> str:
    return f"world_bc{-year}.geojson" if year < 0 else f"world_{year}.geojson"


def hash_name(s: str) -> int:
    h = 0
    for ch in s:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return h


def count_vertices(geom_dict: dict[str, Any]) -> int:
    total = 0

    def walk(c: Any) -> None:
        nonlocal total
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            total += 1
        elif isinstance(c, (list, tuple)):
            for sub in c:
                walk(sub)

    walk(geom_dict.get("coordinates", []))
    return total


def compute_bbox_meta(geom_dict: dict[str, Any]) -> tuple[int, list[float]]:
    x0, x1, y0, y1 = 180.0, -180.0, 90.0, -90.0

    def walk(c: Any) -> None:
        nonlocal x0, x1, y0, y1
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            x, y = float(c[0]), float(c[1])
            if x < x0:
                x0 = x
            if x > x1:
                x1 = x
            if y < y0:
                y0 = y
            if y > y1:
                y1 = y
        elif isinstance(c, (list, tuple)):
            for sub in c:
                walk(sub)

    walk(geom_dict.get("coordinates", []))
    area_deg2 = max(1, int(round((x1 - x0) * (y1 - y0))))
    center = [round((x0 + x1) * 0.5, 2), round((y0 + y1) * 0.5, 2)]
    return area_deg2, center


def extract_polygons(geom: Any, min_area: float = 0.015) -> list[Polygon]:
    out: list[Polygon] = []

    def collect(g: Any) -> None:
        if g is None or g.is_empty:
            return
        if isinstance(g, Polygon):
            if g.area >= min_area:
                holes = [h for h in g.interiors if Polygon(h).area >= min_area * 1.2]
                out.append(Polygon(g.exterior, holes))
        elif isinstance(g, (MultiPolygon, GeometryCollection)):
            for sub in g.geoms:
                collect(sub)

    collect(geom)
    return out


def clean_poly(geom: Any, simplify_tol: float = 0.0, min_area: float = 0.015) -> Polygon | MultiPolygon:
    if geom is None or geom.is_empty:
        return Polygon()
    g = make_valid(geom)
    parts = extract_polygons(g, min_area=min_area)
    if not parts:
        return Polygon()
    u = unary_union(parts)
    if simplify_tol > 0:
        u = make_valid(u.simplify(simplify_tol, preserve_topology=True))
    parts2 = extract_polygons(u, min_area=min_area)
    if not parts2:
        return Polygon()
    return parts2[0] if len(parts2) == 1 else MultiPolygon(parts2)


def geom_to_geojson(geom: Any, simplify_tol: float = 0.015, precision: int = 3, min_area: float = 0.015) -> dict[str, Any] | None:
    g = clean_poly(geom, simplify_tol=simplify_tol, min_area=min_area)
    if g.is_empty:
        return None
    m = mapping(g)

    def rnd(c: Any) -> Any:
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            return [round(float(c[0]), precision), round(float(c[1]), precision)]
        out = [rnd(x) for x in c]
        if out and isinstance(out[0], list) and out[0] and isinstance(out[0][0], (int, float)):
            dedup: list[list[float]] = []
            for pt in out:
                if not dedup or dedup[-1] != pt:
                    dedup.append(pt)
            if len(dedup) >= 3 and dedup[0] != dedup[-1]:
                dedup.append(list(dedup[0]))
            return dedup if len(dedup) >= 4 else []
        return [x for x in out if x]

    coords = rnd(m["coordinates"])
    if m["type"] == "Polygon":
        rings = [r for r in coords if len(r) >= 4]
        cand = {"type": "Polygon", "coordinates": rings} if rings else None
    else:
        polys = [[r for r in poly if len(r) >= 4] for poly in coords]
        polys = [poly for poly in polys if poly]
        if not polys:
            return None
        cand = (
            {"type": "Polygon", "coordinates": polys[0]}
            if len(polys) == 1
            else {"type": "MultiPolygon", "coordinates": polys}
        )

    if not cand:
        return None
    # 舍入后再次检验合法性，防止邻近点塌陷导致自交
    chk = shape(cand)
    if not chk.is_valid:
        chk = clean_poly(chk, simplify_tol=0.0, min_area=min_area)
        if chk.is_empty:
            return None
        m2 = mapping(chk)
        coords2 = rnd(m2["coordinates"])
        if m2["type"] == "Polygon":
            rings = [r for r in coords2 if len(r) >= 4]
            cand = {"type": "Polygon", "coordinates": rings} if rings else None
        else:
            polys = [[r for r in poly if len(r) >= 4] for poly in coords2]
            polys = [poly for poly in polys if poly]
            if not polys:
                return None
            cand = (
                {"type": "Polygon", "coordinates": polys[0]}
                if len(polys) == 1
                else {"type": "MultiPolygon", "coordinates": polys}
            )
    return cand


def load_land_mask(bbox: tuple[float, float, float, float]) -> tuple[Polygon | MultiPolygon | None, str]:
    """按补丁范围加载陆地海岸线掩膜：优先 1:10m shapefile，回退仓库自带 natural-earth.geojson"""
    minx, miny, maxx, maxy = bbox
    clip_b = box(minx - 1.5, miny - 1.5, maxx + 1.5, maxy + 1.5)

    if NE_10M_SHP_PATH.exists():
        try:
            import shapefile  # type: ignore

            polys = []
            with shapefile.Reader(str(NE_10M_SHP_PATH)) as sf:
                for sr in sf.iterShapes():
                    if not sr.bbox:
                        continue
                    if sr.bbox[2] < minx - 1.5 or sr.bbox[0] > maxx + 1.5 or sr.bbox[3] < miny - 1.5 or sr.bbox[1] > maxy + 1.5:
                        continue
                    g = make_valid(shape(sr.__geo_interface__)).intersection(clip_b)
                    if not g.is_empty:
                        polys.append(g)
            if polys:
                return clean_poly(unary_union(polys), simplify_tol=0.015, min_area=0.02), "ne_10m_land.shp"
        except Exception as exc:
            print(f"  ! 无法读取 ne_10m_land.shp（{exc}），回退 natural-earth.geojson", file=sys.stderr)

    if NE_GEOJSON_PATH.exists():
        raw = json.loads(NE_GEOJSON_PATH.read_text(encoding="utf-8"))
        polys = []
        for f in raw.get("features", []):
            if (f.get("properties") or {}).get("k") != "land":
                continue
            g = make_valid(shape(f["geometry"])).intersection(clip_b)
            if not g.is_empty:
                polys.append(g)
        if polys:
            return clean_poly(unary_union(polys), simplify_tol=0.0, min_area=0.01), "natural-earth.geojson"

    return None, "none"


def load_zh_dict() -> dict[str, str]:
    if not NAME_ZH_PATH.exists():
        return {}
    return json.loads(NAME_ZH_PATH.read_text(encoding="utf-8"))


def parse_years(raw: str | None) -> list[int]:
    if not raw:
        return []
    out: list[int] = []
    for part in raw.split(","):
        s = part.strip()
        if not s:
            continue
        out.append(int(s))
    return out


def collect_patch_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p_str in paths:
        p = Path(p_str)
        if not p.exists():
            raise FileNotFoundError(f"补丁路径不存在: {p}")
        if p.is_file():
            files.append(p)
        else:
            files.extend(sorted(p.rglob("*.geojson")))
    return files


def load_patch_groups(patch_files: list[Path], cli_years: list[int]) -> dict[int, list[dict[str, Any]]]:
    """按 (目标年份, NAME) 归并补丁要素；同 NAME 的多条 Polygon 自动合并为 MultiPolygon。"""
    grouped: dict[tuple[int, str], dict[str, Any]] = {}

    for pf in patch_files:
        fc = json.loads(pf.read_text(encoding="utf-8-sig"))
        if fc.get("type") != "FeatureCollection" or not isinstance(fc.get("features"), list):
            raise ValueError(f"{pf}: 顶层必须是 FeatureCollection")
        for idx, feat in enumerate(fc["features"], start=1):
            p = feat.get("properties") or {}
            g_raw = feat.get("geometry")
            if not g_raw or g_raw.get("type") not in ("Polygon", "MultiPolygon"):
                raise ValueError(f"{pf} 第 {idx} 条: 路线二只接受 Polygon / MultiPolygon，实际为 {g_raw and g_raw.get('type')}")

            name = str(p.get("NAME") or p.get("name") or "").strip()
            if not name:
                raise ValueError(f"{pf} 第 {idx} 条: 缺少匹配键 NAME")
            if not p.get("NAME") and p.get("name"):
                print(f"  ! {pf.name} 第 {idx} 条未填 NAME，已回退使用 name='{name}'", file=sys.stderr)

            src = str(p.get("source") or "").strip()
            if len(src) < 6:
                raise ValueError(f"{pf} 第 {idx} 条 ({name}): source 依据过短或缺失，必须写明图册/文献出处")

            feat_years = cli_years if cli_years else [int(y) for y in (p.get("years") or [])]
            if not feat_years:
                raise ValueError(f"{pf} 第 {idx} 条 ({name}): 未指定目标年份（请传 --years 或在属性写 years 数组）")

            geom = make_valid(shape(g_raw))
            if geom.is_empty:
                raise ValueError(f"{pf} 第 {idx} 条 ({name}): 几何为空")

            sub_raw = p.get("subtract_from")
            if isinstance(sub_raw, str):
                sub_list = [sub_raw] if sub_raw.strip() else []
            elif isinstance(sub_raw, list):
                sub_list = [str(x).strip() for x in sub_raw if str(x).strip()]
            else:
                sub_list = []

            for y in feat_years:
                key = (y, name)
                if key not in grouped:
                    grouped[key] = {
                        "NAME": name,
                        "geoms": [geom],
                        "props": dict(p),
                        "source": src,
                        "action": str(p.get("action") or "replace").strip().lower(),
                        "subtract_from": list(sub_list),
                        "clip_neighbors": p.get("clip_neighbors", True),
                        "clip_land": p.get("clip_land", True),
                        "files": {pf.name},
                    }
                else:
                    entry = grouped[key]
                    entry["geoms"].append(geom)
                    entry["files"].add(pf.name)
                    for s in sub_list:
                        if s not in entry["subtract_from"]:
                            entry["subtract_from"].append(s)

    by_year: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for (y, _name), entry in grouped.items():
        entry["geom"] = clean_poly(unary_union(entry["geoms"]), simplify_tol=0.0, min_area=0.005)
        by_year[y].append(entry)
    return by_year


def validate_fc(
    fc: dict[str, Any],
    check_overlaps: bool = True,
    strict_names: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []

    if fc.get("type") != "FeatureCollection" or not isinstance(fc.get("features"), list):
        return ["顶层必须是含 features 数组的 FeatureCollection"], warnings

    seen_names: dict[str, int] = defaultdict(int)
    direct_polys: list[tuple[str, Any]] = []

    for idx, feat in enumerate(fc["features"], start=1):
        p = feat.get("properties") or {}
        g_dict = feat.get("geometry")
        nm = str(p.get("NAME") or "").strip()
        tag = f"#{idx}({nm or '?'})"
        # 当指定 strict_names 时，未改动旧要素的原生拓扑瑕疵降级为提醒，避免被 Cliopatria 历史遗留错误误拦
        is_strict = strict_names is None or nm in strict_names
        bucket = errors if is_strict else warnings
        prefix = "" if is_strict else "[旧要素] "

        if not g_dict or g_dict.get("type") not in ("Polygon", "MultiPolygon"):
            bucket.append(f"{prefix}{tag}: 非法几何类型 {g_dict and g_dict.get('type')}")
            continue

        # 坐标范围与闭合环检查
        def check_ring(ring: list[Any], ring_label: str) -> None:
            if len(ring) < 4:
                bucket.append(f"{prefix}{tag} {ring_label}: 顶点数不足 4")
                return
            if ring[0] != ring[-1]:
                bucket.append(f"{prefix}{tag} {ring_label}: 首尾未闭合")
            for pt in ring:
                if not (isinstance(pt, list) and len(pt) >= 2 and isinstance(pt[0], (int, float)) and isinstance(pt[1], (int, float))):
                    bucket.append(f"{prefix}{tag} {ring_label}: 非法坐标 {pt}")
                    break
                if abs(pt[0]) > 180.0 or abs(pt[1]) > 90.0:
                    bucket.append(f"{prefix}{tag} {ring_label}: 坐标越界 {pt}")
                    break

        if g_dict["type"] == "Polygon":
            for ri, ring in enumerate(g_dict["coordinates"]):
                check_ring(ring, f"ring[{ri}]")
        else:
            for pi, poly in enumerate(g_dict["coordinates"]):
                for ri, ring in enumerate(poly):
                    check_ring(ring, f"poly[{pi}].ring[{ri}]")

        try:
            g = shape(g_dict)
            if g.is_empty:
                bucket.append(f"{prefix}{tag}: 几何为空")
            elif not g.is_valid:
                bucket.append(f"{prefix}{tag}: 拓扑无效 — {explain_validity(g)}")
            elif check_overlaps and p.get("ctrl", "direct") == "direct":
                direct_polys.append((nm or tag, g))
        except Exception as exc:
            bucket.append(f"{prefix}{tag}: Shapely 解析失败 — {exc}")

        # 关键属性检查
        if not nm:
            errors.append(f"{tag}: 缺少 NAME")
        else:
            seen_names[nm] += 1
        if not isinstance(p.get("_a"), (int, float)) or not isinstance(p.get("_c"), list) or len(p.get("_c", [])) != 2:
            bucket.append(f"{prefix}{tag}: 缺少或非法的 _a / _c")
        if "_nz" not in p:
            warnings.append(f"{tag}: 缺少 _nz 字段")
        if not str(p.get("source") or "").strip():
            warnings.append(f"{tag}: 缺少 source 字段")

    for nm, cnt in seen_names.items():
        if cnt > 1:
            warnings.append(f"存在重复 NAME '{nm}' ({cnt} 条)，可能导致前端重复标注或悬停高亮分裂")

    if check_overlaps:
        # 仅告警大面积实控重叠（> 1.5 度²），忽略 Cliopatria 原生微小毛刺
        n = len(direct_polys)
        for i in range(n):
            n1, g1 = direct_polys[i]
            b1 = g1.bounds
            for j in range(i + 1, n):
                n2, g2 = direct_polys[j]
                b2 = g2.bounds
                if b1[2] < b2[0] or b2[2] < b1[0] or b1[3] < b2[1] or b2[3] < b1[1]:
                    continue
                inter = g1.intersection(g2)
                if not inter.is_empty and inter.area > 1.5:
                    warnings.append(f"实控重叠告警: '{n1}' 与 '{n2}' 重叠 {inter.area:.2f} 度²")

    return errors, warnings


def validate_slice(
    path: Path,
    check_overlaps: bool = True,
    strict_names: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    if not path.exists():
        return [f"文件不存在: {path}"], []
    try:
        fc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return [f"JSON 解析失败: {exc}"], []
    return validate_fc(fc, check_overlaps=check_overlaps, strict_names=strict_names)


def apply_year_patches(
    year: int,
    entries: list[dict[str, Any]],
    zh_dict: dict[str, str],
    args: argparse.Namespace,
) -> bool:
    slice_name = file_for_year(year)
    slice_path = ERAS_DIR / slice_name
    if not slice_path.exists():
        print(f"✗ 切片不存在: {slice_path}", file=sys.stderr)
        return False

    raw_bytes = slice_path.stat().st_size
    fc = json.loads(slice_path.read_text(encoding="utf-8"))
    features: list[dict[str, Any]] = fc["features"]
    corr = ZH_CORRECTIONS.get(slice_name, {})

    existing_names = [str((f.get("properties") or {}).get("NAME") or "") for f in features]
    name_to_indices: dict[str, list[int]] = defaultdict(list)
    for idx, nm in enumerate(existing_names):
        if nm:
            name_to_indices[nm].append(idx)

    # 加载陆地掩膜（按本年所有补丁的总外包框一次加载）
    land_mask = None
    land_src = "disabled"
    if args.clip_land and any(e["clip_land"] for e in entries):
        all_bounds = unary_union([e["geom"] for e in entries]).bounds
        land_mask, land_src = load_land_mask(all_bounds)

    print(f"\n=== 切片 {slice_name}（年份 {year}，现有 {len(features)} 要素，{raw_bytes / 1024:.1f} KB）===")
    if args.clip_land:
        print(f"  陆地裁剪掩膜: {land_src}")

    unmatched: list[str] = []
    refined_geoms_for_clip: list[tuple[str, Any]] = []
    modified_names: set[str] = set()
    touched_names: set[str] = set()
    to_drop_indices: set[int] = set()

    for e in entries:
        nm = e["NAME"]
        action = e["action"]
        geom = e["geom"]
        p_patch = e["props"]

        # 1. 可选陆地海岸线裁剪
        if args.clip_land and e["clip_land"] and land_mask is not None:
            clipped = clean_poly(geom.intersection(land_mask), simplify_tol=0.0, min_area=args.min_area)
            if clipped.is_empty:
                print(f"  ! '{nm}' 与陆地掩膜求交为空，保留原几何未裁剪", file=sys.stderr)
            else:
                geom = clipped

        # 2. 简化并格式化 GeoJSON（仅针对本次精修要素）
        gd = geom_to_geojson(geom, simplify_tol=args.simplify_tol, precision=args.precision, min_area=args.min_area)
        if not gd:
            print(f"  ✗ '{nm}' 清理简化后几何为空，已中止", file=sys.stderr)
            return False

        final_shape = make_valid(shape(gd))
        new_verts = count_vertices(gd)
        area_deg2, center = compute_bbox_meta(gd)
        indices = name_to_indices.get(nm, [])

        if indices:
            # 替换已有要素（若旧切片恰有同名多条，合并到第一条并移除多余条）
            primary_idx = indices[0]
            for dup_i in indices[1:]:
                to_drop_indices.add(dup_i)
            feat = features[primary_idx]
            old_verts = count_vertices(feat["geometry"])
            pr = feat["properties"]
            feat["geometry"] = gd
            pr["source"] = e["source"]
            pr["_a"] = area_deg2
            pr["_c"] = center
            # 可选显式覆盖字段
            for field in ("capital", "ctrl", "type", "region", "note", "_fill", "SUBJECTO"):
                if p_patch.get(field) not in (None, ""):
                    pr[field] = p_patch[field]
            for yr_field in ("start_year", "end_year"):
                if isinstance(p_patch.get(yr_field), int):
                    pr[yr_field] = p_patch[yr_field]
            if p_patch.get("name_zh") or p_patch.get("_nz"):
                pr["_nz"] = str(p_patch.get("name_zh") or p_patch.get("_nz"))
            else:
                pr["_nz"] = corr.get(nm) or zh_dict.get(nm) or pr.get("_nz") or ""
            pr["_sz"] = zh_dict.get(pr.get("SUBJECTO", ""), pr.get("_sz", ""))
            print(
                f"  ✓ 替换 {nm}（{pr['_nz'] or '无中文名'}）: {gd['type']} | "
                f"顶点 {old_verts} -> {new_verts} | _a={area_deg2} | 来源={', '.join(sorted(e['files']))}"
            )
            modified_names.add(nm)
        else:
            # 未匹配现有 NAME
            if action == "insert" or args.allow_insert:
                nz = str(p_patch.get("name_zh") or p_patch.get("_nz") or corr.get(nm) or zh_dict.get(nm) or "")
                sub_to = str(p_patch.get("SUBJECTO") or "")
                sy = int(p_patch["start_year"]) if isinstance(p_patch.get("start_year"), int) else year
                ey = int(p_patch["end_year"]) if isinstance(p_patch.get("end_year"), int) else year
                new_feat = {
                    "type": "Feature",
                    "properties": {
                        "NAME": nm,
                        "C": hash_name(nz or nm) % 12,
                        "name": nm,
                        "start_year": sy,
                        "end_year": ey,
                        "capital": str(p_patch.get("capital") or ""),
                        "type": str(p_patch.get("type") or "polity"),
                        "ctrl": str(p_patch.get("ctrl") or "direct"),
                        "SUBJECTO": sub_to,
                        "region": str(p_patch.get("region") or ""),
                        "event": "",
                        "source": e["source"],
                        "wikipedia": str(p_patch.get("wikipedia") or ""),
                        "wikidata": str(p_patch.get("wikidata") or ""),
                        "_a": area_deg2,
                        "_c": center,
                        "_nz": nz,
                        "_sz": zh_dict.get(sub_to, ""),
                    },
                    "geometry": gd,
                }
                if p_patch.get("note"):
                    new_feat["properties"]["note"] = str(p_patch["note"])
                if p_patch.get("_fill"):
                    new_feat["properties"]["_fill"] = str(p_patch["_fill"])
                features.append(new_feat)
                print(
                    f"  + 新增 {nm}（{nz or '无中文名'}）: {gd['type']} | "
                    f"顶点 {new_verts} | _a={area_deg2} | 来源={', '.join(sorted(e['files']))}"
                )
                modified_names.add(nm)
            else:
                suggestions = difflib.get_close_matches(nm, existing_names, n=4, cutoff=0.4)
                hint = f"（相近候选: {', '.join(suggestions)}）" if suggestions else ""
                unmatched.append(f"{nm}{hint}")
                continue

        # 3. 显式 subtract_from（例如从 1279 Mongol Empire 挖出 Yuan Dynasty）
        for target_nm in e["subtract_from"]:
            t_indices = name_to_indices.get(target_nm, [])
            if not t_indices:
                print(f"  ! subtract_from 目标 '{target_nm}' 在 {slice_name} 中未找到", file=sys.stderr)
                continue
            for ti in t_indices:
                if ti in to_drop_indices:
                    continue
                tf = features[ti]
                tg = make_valid(shape(tf["geometry"]))
                diff = clean_poly(tg.difference(final_shape), simplify_tol=0.0, min_area=args.min_area)
                if diff.is_empty:
                    to_drop_indices.add(ti)
                    print(f"  - 扣减后清空旧要素 {target_nm}（已移除）")
                else:
                    tgd = geom_to_geojson(diff, simplify_tol=0.0, precision=args.precision, min_area=args.min_area)
                    if not tgd:
                        to_drop_indices.add(ti)
                        print(f"  - 扣减后旧要素 {target_nm} 仅余碎斑（已移除）")
                    else:
                        old_v = count_vertices(tf["geometry"])
                        tf["geometry"] = tgd
                        ta, tc = compute_bbox_meta(tgd)
                        tf["properties"]["_a"] = ta
                        tf["properties"]["_c"] = tc
                        touched_names.add(target_nm)
                        print(f"  ✂ 从 {target_nm} 扣减 {nm}: 顶点 {old_v} -> {count_vertices(tgd)} | _a={ta}")

        if args.clip_neighbors and e["clip_neighbors"] and str(p_patch.get("ctrl") or "direct") != "protectorate":
            refined_geoms_for_clip.append((nm, final_shape))

    if unmatched:
        print(f"\n✗ {slice_name} 中以下补丁 NAME 未匹配（已中止，拒绝静默丢弃）：", file=sys.stderr)
        for u in unmatched:
            print(f"    - {u}", file=sys.stderr)
        print("  提示：请核对切片内的精确英文 NAME；若是拆分/新增政权，请在要素属性写 \"action\": \"insert\" 或传 --allow-insert。", file=sys.stderr)
        return False

    # 移除重复/清空的旧要素
    if to_drop_indices:
        features = [f for i, f in enumerate(features) if i not in to_drop_indices]

    # 4. 可选邻接实控政权互斥裁切
    if refined_geoms_for_clip:
        clip_union = unary_union([g for _, g in refined_geoms_for_clip])
        cb = clip_union.bounds
        kept_features: list[dict[str, Any]] = []
        for feat in features:
            pr = feat["properties"]
            nm = str(pr.get("NAME") or "")
            if nm in modified_names or pr.get("ctrl", "direct") != "direct":
                kept_features.append(feat)
                continue
            fg = make_valid(shape(feat["geometry"]))
            fb = fg.bounds
            if fb[2] < cb[0] or cb[2] < fb[0] or fb[3] < cb[1] or cb[3] < fb[1]:
                kept_features.append(feat)
                continue
            inter = fg.intersection(clip_union)
            if inter.is_empty or inter.area < 0.005:
                kept_features.append(feat)
                continue
            diff = clean_poly(fg.difference(clip_union), simplify_tol=0.0, min_area=args.min_area)
            if diff.is_empty:
                print(f"  ✂ 邻接裁切: '{nm}' 完全被精修区域覆盖（重叠 {inter.area:.2f} 度²），已移除")
                continue
            ngd = geom_to_geojson(diff, simplify_tol=0.0, precision=args.precision, min_area=args.min_area)
            if not ngd:
                print(f"  ✂ 邻接裁切: '{nm}' 裁后仅余碎斑，已移除")
                continue
            old_v = count_vertices(feat["geometry"])
            feat["geometry"] = ngd
            na, nc = compute_bbox_meta(ngd)
            pr["_a"] = na
            pr["_c"] = nc
            touched_names.add(nm)
            kept_features.append(feat)
            print(f"  ✂ 邻接裁切: '{nm}' 扣除重叠 {inter.area:.2f} 度² | 顶点 {old_v} -> {count_vertices(ngd)}")
        features = kept_features

    fc["features"] = features
    touched_names.update(modified_names)
    serialized = json.dumps(fc, ensure_ascii=False, separators=(",", ":"))
    new_bytes = len(serialized.encode("utf-8"))
    delta_kb = (new_bytes - raw_bytes) / 1024.0
    print(f"  体积变化: {raw_bytes / 1024:.1f} KB -> {new_bytes / 1024:.1f} KB ({delta_kb:+.1f} KB)，要素数: {len(features)}")

    # 5. 落盘前内存自检（只对本次新增/替换/裁切过的要素执行硬拦截，未改动旧要素的原生瑕疵记为提醒）
    errs, warns = validate_fc(fc, check_overlaps=True, strict_names=touched_names)
    if errs:
        print(f"  ✗ 校验失败（{len(errs)} 项错误，拒绝写入）：", file=sys.stderr)
        for er in errs:
            print(f"      - {er}", file=sys.stderr)
        return False

    if args.apply:
        slice_path.write_text(serialized, encoding="utf-8")
        print(f"  ✓ 已写入 {slice_path.relative_to(ROOT)}（改动要素校验通过，提醒 {len(warns)} 条）")
    else:
        print(f"  [DRY-RUN] 内存校验通过（提醒 {len(warns)} 条）；确认无误后追加 --apply 落盘。")
    for w in warns[:8]:
        print(f"      ! {w}")
    if len(warns) > 8:
        print(f"      ... 其余 {len(warns) - 8} 条提醒略")

    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="MAPDEX 时代切片精修合片与校验工具")
    parser.add_argument("patches", nargs="*", help="精修 GeoJSON 文件或目录（如 data/refinements/）")
    parser.add_argument("--years", help="目标切片年份，逗号分隔（如 1300 或 1279,1300；公元前用负数）")
    parser.add_argument("--clip-neighbors", action="store_true", help="对重叠的实控邻国做几何差集裁边")
    parser.add_argument("--clip-land", action="store_true", help="用陆地掩膜裁剪精修要素的出海锯齿")
    parser.add_argument("--allow-insert", action="store_true", help="允许新增切片中尚不存在的 NAME")
    parser.add_argument("--simplify-tol", type=float, default=0.02, help="精修要素保形简化容差（度，默认 0.02≈2km，0 关闭）")
    parser.add_argument("--precision", type=int, default=3, help="输出坐标小数位（默认 3≈110m）")
    parser.add_argument("--min-area", type=float, default=0.025, help="剔除碎斑的最小面积阈值（度²，默认 0.025）")
    parser.add_argument("--apply", action="store_true", help="实际写回 data/eras/world_*.geojson（默认仅预演）")
    parser.add_argument("--validate", nargs="+", metavar="SLICE", help="独立校验模式：检查指定时代切片 GeoJSON")
    args = parser.parse_args()

    if args.validate:
        bad = 0
        for s in args.validate:
            p = Path(s)
            errs, warns = validate_slice(p, check_overlaps=True)
            rel = str(p)
            if not errs:
                print(f"✓ {rel} 校验通过（提醒 {len(warns)} 条）")
            else:
                bad += 1
                print(f"✗ {rel} 校验失败（错误 {len(errs)} 条，提醒 {len(warns)} 条）")
                for e in errs:
                    print(f"    错误  {e}")
            for w in warns[:10]:
                print(f"    提醒  {w}")
            if len(warns) > 10:
                print(f"    ... 其余 {len(warns) - 10} 条提醒略")
        return 1 if bad else 0

    if not args.patches:
        parser.error("请提供精修补丁 GeoJSON 文件/目录，或使用 --validate <切片>")

    cli_years = parse_years(args.years)
    patch_files = collect_patch_files(args.patches)
    if not patch_files:
        print("未找到任何 .geojson 补丁文件。", file=sys.stderr)
        return 2

    by_year = load_patch_groups(patch_files, cli_years)
    zh_dict = load_zh_dict()

    ok = True
    for y in sorted(by_year.keys()):
        if not apply_year_patches(y, by_year[y], zh_dict, args):
            ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
