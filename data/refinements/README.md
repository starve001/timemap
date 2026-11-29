# `data/refinements/` — 时代切片精修纯矢量母本

本目录存放路线二（替换/拆分 `data/eras/world_*.geojson` 政权疆域）的**未简化纯矢量 GeoJSON 母本**。

## 约定

1. **只放纯矢量 GeoJSON**：严禁放入历史地图扫描件、GeoTIFF 或其他受版权保护的栅格图像（本地底图请放 `_geo-work/`）。
2. **字段说明**：
   - `NAME`（必填）：目标切片中的 Cliopatria 英文政权名（如 `Yuan Dynasty`），同 `NAME` 的多个 `Polygon` 会被自动合并为 `MultiPolygon`。
   - `source`（必填）：精修依据（图册页码、文献出处、配准误差摘要等）。
   - `years`（可选）：适用切片年份数组，如 `[1300]`；命令行传入 `--years` 时优先以命令行为准。
   - `action`（可选）：`replace`（默认）或 `insert`（新增/拆出政权）。
   - `subtract_from`（可选）：字符串或数组（如 `"Mongol Empire"`），合片时从指定旧政权中扣除本几何。
   - `name_zh`、`capital`、`ctrl`、`type`、`start_year`、`end_year`、`note`（可选）：需要覆盖原属性或新增政权时填写。

## 常用命令

```bash
# 预演（不修改 data/eras/，打印匹配清单、邻接裁切与顶点数对照）
python tools/refine-eras.py data/refinements/yuan_1300.geojson --years 1300 --clip-neighbors --clip-land

# 正式合片
python tools/refine-eras.py data/refinements/yuan_1300.geojson --years 1300 --clip-neighbors --clip-land --apply

# 独立校验目标切片几何与属性完整性
python tools/refine-eras.py --validate data/eras/world_1300.geojson
```
