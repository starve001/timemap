# MAPDEX 图源精修方案：历史舆图 + QGIS → GeoJSON（修订版）

> 目标：以带经纬网的历史舆图扫描件与多源地理参考作基准，经地理配准与矢量化，产出比 Cliopatria 更精确的矢量几何，分两条路线并入 MAPDEX 图源。

## 一、现状与改进思路

| 现状 | 问题 | 本方案的对策 |
|---|---|---|
| `data/eras/world_*.geojson`（47 片，约 6.53 MB）派生自 Cliopatria | 全球一致但细部粗：边界走向、都城、关隘、海岸线都只有示意级精度 | 聚焦东亚核心朝代 10–15 个关键切片，配准描图后替换对应政权几何 |
| `tools/build-qin-han-eras.py` 已精修先秦—东汉（`-221 ~ 200` 共 14 片） | 代码手工造多边形，难以推广到唐宋元明清各代 | 建立「纯矢量补丁库 `data/refinements/` + `tools/refine-eras.py` 幂等合片」通用管线 |
| `contributions/` 社区石绿叠加层 | 与主体疆域分离，属增量标注 | 长城 / 关隘 / 河道 / 城址等小增量继续走此路；政权疆域本体精修走路线二 |

**两条入库路线**（上游配准流程相同，下游 Schema 与校验各自独立）：

- **路线一（贡献叠加层）**：墙 / 关隘 / 河道 / 城址等增量 → `contributions/<用户名>/` → `node tools/validate-contribution.js` 门禁 → PR → 石绿叠加层展示。
- **路线二（精修政权切片，本体改善）**：未简化纯矢量母本存入 `data/refinements/` → `python tools/refine-eras.py` 按 `NAME` 匹配替换或拆分扣减 `data/eras/world_*.geojson` 几何（保留全部原属性、自动聚合 `MultiPolygon`、邻接政权互斥裁切、可选陆地海岸线裁剪、仅简化新增/改动要素并统一 3 位小数）→ 内置拓扑与属性校验 → 对应年代前端视觉验收。

> 为什么必须保留 `data/refinements/` 母本：直接原地覆写 `data/eras/` 一旦遇上 `rebuild-eras-cliopatria.js` 重建或邻接政权后续精修，会导致改动丢失且无法二次裁边；把纯矢量补丁入库（绝不含扫描图），合片流程才能可重放、可审计。

## 二、六阶段流程

```
A 选图定范围 → B 图片预处理 → C 地理配准(GCP) → D 矢量化 → E 三重校核 → F 补丁入库与合片
                                                        ↑ 全程记录 GCP/RMSE/图册页码 → 溯源台账
```

### 阶段 A：选图与定范围（约半天）

1. **定切片与政权清单**：先挑 1 个切片做试点——**推荐 `world_1300.geojson` 中的 `Yuan Dynasty`（元，`_nz: "元"`）**。
   - **避坑说明**：`world_1279.geojson` 中 Cliopatria 将元本土与四大汗国合并为单一要素 `Mongol Empire`（并不存在 `Yuan`），不能简单一对一替换；若后续要修 `1279`，需走 `refine-eras.py` 的「插入 + `subtract_from: "Mongol Empire"` 扣减」模式。此外 `-221 ~ 200`（含 `world_bc221` 秦）已由 `tools/build-qin-han-eras.py` 接管，试点不要选该区间以免覆盖冲突。
2. **选参照图**（按优先级）：
   - ① 图幅带**清晰经纬网标注**、断代明确的权威图册图件。没有经纬网的图无法保证配准精度，不建议直接入管线；
   - ② 已有开放矢量数据与古籍地望作交叉校核：CHGIS、OpenHistoricalMap、`data/cities.json` 等。**注意许可兼容**：CHGIS 部分版本含 `NC`/`SA` 限制，与本仓 `CC BY 4.0` 并不直接兼容，严禁未核对许可即直接拷贝几何。
3. **版权与合规红线**：
   - 扫描图像与配准 GeoTIFF **绝不入库**（也不进 Git LFS），只放 `_geo-work/` 作本地工作底图；
   - 尽量多源综合（参照历史图册 + 文献地望 + 仓库自带 Natural Earth 海岸线/水系/DEM 地形约束），避免对单一在保版权图集做纯机械像素复刻；
   - 入库矢量必须填清 `source` 依据（图册页码 + 考据说明 + 配准摘要），例如：`参照谭其骧《中国历史地图集》第7册 3-4（元时期全图）并结合 Natural Earth 海岸线与文献考据精修`。

### 阶段 B：图片预处理（约半小时/幅）

- 分辨率：整幅 ≥ 2000px 宽（最好 300dpi），无反光、无严重折痕遮挡经纬网；
- **跨页装订中缝处理（重要）**：谭图等图册多为双页跨幅（如 `26-27`）。若为实体书扫描且中缝有折弯或错位，**先沿中缝拆成左右两幅分别配准**（或直接走 C2 的 TPS 局部弹性配准），不要强行用单全局模型拟合跨缝整图；
- 裁装订白边、拉正，必要时调对比度；
- 存放约定：`_geo-work/img/<切片年份>/<图名>.png`（`_geo-work/` 已加入 `.gitignore`，绝不提交）。

### 阶段 C：地理配准（两条路线任选，可并行互验）

#### C1 自动配准（推荐用于电子版/平整单页）：`tools/graticule-geotiff` 技能

工作区已内置经纬网配准工具（`tools/graticule-geotiff/scripts/inspect_map.py` 与 `register.py`）。流程：扫描件放进 `_geo-work/` → Agent 读图并用 `--preview --box` 局部放大标尺量测经纬网交点，生成 `sheet.json`（含 `frame`、`exclude`、≥3 个不共线 `fit` 点 + ≥1 个独立 `check` 点，圆锥投影大区域图建议 15–25 点、约 1/5 留作检查）→ 运行：

```bash
python tools/graticule-geotiff/scripts/register.py "map.png" "sheet.json" "map_EPSG3857.tif"
```

- 在经纬度仿射 / 墨卡托仿射 / **经验圆锥** / 二次多项式四模型间留一法自动选模，吃透谭图这类圆锥投影平展图幅（≥8 点且 ≥2 条纬线启用圆锥模型）；
- 独立检查点默认 **RMSE ≤ 4 原图像素**（单点 ≤ 8 px），超限直接报错拒产；
- 输出 north-up **EPSG:3857** GeoTIFF，模型名、逐点误差、原图 SHA-256 与全部控制点写入 TIFF 的 **`REGISTRATION_JSON` 标签**，可直接抄入台账；
- 已知边界：仅支持单幅区域图（不跨 180° 经线、纬度在 ±85° 内）；4px RMSE 衡量的是「贴合印刷经纬网」，不包含历史图集旧基准面（如北京 54）相对现代 WGS84 的数公里系统偏移；跨页折痕请拆幅或改走 C2。

#### C2 QGIS 手动配准（备选，或跨页折痕 / 经纬网稀疏时首选）

工具：QGIS 3.26+（内置 `Raster → Georeferencer`）。**优先使用仓库自带本地参考图层，无需依赖在线 OSM 瓦片**：

1. 主画布拖入仓库现成参考层（项目 CRS 设 `EPSG:4326`）：
   - `data/qgis/graticules.geojson`（同名 `graticules.qml` 自动生效；每 1° 置顶点，开启顶点捕捉即可在 Georeferencer 里「从画布取点」零手输打经纬交点）；
   - `data/basemap/natural-earth.geojson`（自托管陆地/海岸/水系基准）；
   - `data/cities.json`（103 座历史名城）与待修切片 `data/eras/world_<年>.geojson`。
   - 需要时再额外叠 CARTO / OSM XYZ 作辅助目检。
2. `Raster → Georeferencer` 加载扫描件，变换设置：
   - **目标 CRS：`EPSG:4326`**；
   - 变换模型：平整单页用 `Polynomial 1` 或 `Polynomial 2`；跨页折痕/纸张变形直接用 **`Thin Plate Spline (TPS)`**（需均匀布满 12–20 点）；
   - 重采样 `Cubic`，输出压缩 `LZW` 的 GeoTIFF。
3. **打 GCP（8–20 点，四角 + 四边中点 + 内部均匀分布）**：优先捕捉 `graticules.geojson` 的整数经纬交点，经纬稀疏处再辅以名城/河口/海峡地物点。
4. **RMSE 审查**：多项式模型整体 ≤ 1–2 像素（TPS 残差恒为 0，必须靠**叠加 `natural-earth.geojson` 与 `cities.json` 目视检查**或留出检查点核验）。
5. **存档**：`.points` 与误差记录保存到 `_geo-work/archive/<切片年份>/`，摘要写入台账。

### 阶段 D：矢量化（0.5–2 小时/政权）

以**手工描图 + 复用底图海岸线/水系几何**为主路线。

> 说明：谭图这类印刷色块上叠满地名文字、河流、山脉晕渲和网点，栅格按颜色自动 polygonize 会产生海量碎斑，清理成本通常高于手描，仅在无注记纯色电子底图上才值得尝试半自动提取。

在 QGIS 中新建 GeoPackage 图层（CRS `EPSG:4326`），开启顶点+线段捕捉与拓扑编辑，图层顺序为：**矢量编辑层（顶）→ 半透明 GeoTIFF（中）→ `natural-earth.geojson` + 原 Cliopatria 切片（底）**。

**两条路线的属性与几何约定分开执行**：

- **路线一（贡献叠加层，走 `validate-contribution.js`）**：
  - 几何**只收** `Point` / `LineString` / `Polygon`（不可用 `MultiPolygon`）；单要素软限 300 点、硬限 1200 点；
  - 字段按 `CONTRIBUTING.md`：`name`、`kind`（`wall`/`pass`/`polity`/`route`/`site`/`misc`）、`start_year`、`end_year`、`source`、`contributor`、`license`（`CC0 1.0`/`CC BY 4.0`）、`traced_on`（`YYYY-MM-DD`）、`note`。
- **路线二（切片政权精修，走 `tools/refine-eras.py`）**：
  - 几何允许直接画 **`MultiPolygon`**，也可把本土与海南/离岛分多条 `Polygon` 画但填相同 `NAME`（`refine-eras.py` 会自动按 `NAME` 合并为规范 `MultiPolygon`）；
  - 沿海与大河界段，直接从 `data/basemap/natural-earth.geojson` 复制/捕捉，或留给 `refine-eras.py --clip-land` 统一按 1:10m 陆地海岸线裁剪，避免版图“漂出海面”；
  - 字段精简明确：

| 字段 | 必填 | 说明 |
|---|---|---|
| `NAME` | ✓ | Cliopatria 英文匹配键（如 `Yuan Dynasty`；新增/拆出政权填规范英文名） |
| `source` | ✓ | 精修依据（图册页码 + 配准方法/误差摘要 + 日期） |
| `years` | 可选 | 适用切片年份数组（如 `[1300]`），便于全量重放；命令行 `--years` 可覆盖 |
| `action` | 可选 | `replace`（默认，按 `NAME` 替换已有政权）或 `insert`（新增/拆出政权） |
| `subtract_from` | 可选 | 字符串或数组，如 `"Mongol Empire"`，将本几何从目标旧要素中扣除（用于拆分巨型政权） |
| `name_zh` / `capital` / `ctrl` / `type` / `start_year` / `end_year` | 可选 | 仅在需要覆盖原属性或 `insert` 新政权时填写，留空则继承原切片属性 |
| `note` | 可选 | 断代推断、边界争议等考据说明 |

- **简化原则**：QGIS 导出到 `data/refinements/` 时**保留原描精细母本（4 位小数即可）**，不要手动对整库切片跑 `tools/simplify-eras.ps1`（该脚本会对全库 47 个文件反复二次简化）；精修要素的抽稀与 3 位小数截断由 `tools/refine-eras.py` **仅针对改动要素**自动完成。

### 阶段 E：三重校核 + 拓扑核验（约半小时/政权）

| 对照 | 判什么 | 做法 |
|---|---|---|
| GeoTIFF vs `natural-earth.geojson` + `cities.json` | 配准质量 | 半透明叠加，主要海岸线、黄河长江干流、大城偏差应与历史图预期吻合 |
| 矢量 vs GeoTIFF | 描图误差 | 矢量轮廓贴住图上界线，无漏画离岛/飞地 |
| 矢量 vs 原 Cliopatria 切片 | 差异清单（改善量）与邻接接边 | 叠加对比差异；检查 `--clip-neighbors` 裁边后与邻国（如察合台、大越、掸邦）无异常重叠或撕裂白缝 |

另做两项核查：都城/关隘与 `data/cities.json` 对照；图册断代与切片年份差异写入 `note`。

### 阶段 F：导出、合片与验证

1. QGIS 右键矢量层 → `Export → Save Features As` → **GeoJSON**、`EPSG:4326`、UTF-8、精度 4 位小数。
2. 按路线入库：

**路线一（贡献叠加层）**：存 `contributions/<用户名>/xxx.geojson` → 跑门禁 → PR：

```bash
node tools/validate-contribution.js contributions/<用户名>/xxx.geojson
```

**路线二（精修政权切片）**：存 `data/refinements/<切片或专题>.geojson` → 先预演再合片 → 校验切片与前端渲染：

```bash
# 1. 预演（不改写 data/eras/，查看匹配情况、邻接裁切影响与顶点数变化）
python tools/refine-eras.py data/refinements/yuan_1300.geojson --years 1300 --clip-neighbors --clip-land

# 2. 确认无误后落盘合片（仅简化本次改动的要素，保留其余 46 片不动）
python tools/refine-eras.py data/refinements/yuan_1300.geojson --years 1300 --clip-neighbors --clip-land --apply

# 3. 校验改动后的时代切片几何合法性、属性完整性与重叠情况
python tools/refine-eras.py --validate data/eras/world_1300.geojson

# 4. 构建静态站并检查目标年份渲染与语法（注意 tools/smoke-app.py 仅测 755 年，改动 1300 需切到 #y=1300 目检）
node tools/check-syntax.js
node tools/build-pages.js
```

## 三、溯源台账

统一维护在 `data/eras/REFINEMENTS.md`，一条精修一行，与 `source` 字段互为映照（走 C1 时直接抄 GeoTIFF 的 `REGISTRATION_JSON` 标签）。

## 四、试点排期（一个周末走通）

| # | 任务 | 产出 | 预估 |
|---|---|---|---|
| 1 | 选 `world_1300`（`Yuan Dynasty`），备好谭图第 7 册对应幅（跨页先拆幅） | `_geo-work/img/1300/` 图件 | 0.5h |
| 2 | 配准 1–2 幅（C1 自动配准或 C2 QGIS + `graticules.geojson`） | GeoTIFF（含 `REGISTRATION_JSON` 或 `.points`） | 0.5–1.5h |
| 3 | 描出「元（`Yuan Dynasty`）」及必要邻接边界修正 | `data/refinements/yuan_1300.geojson` | 2–3h |
| 4 | 运行 `refine-eras.py` 预演 + `--clip-neighbors --clip-land --apply` 合片与校验 | 更新 `data/eras/world_1300.geojson` + 台账 | 0.5h |
| 5 | 三重校核 + 网页 `#y=1300` 实景目检，提交 PR | 合并进图源 | 1h |

## 五、风险与红线

- **版权与许可**：扫描件与 GeoTIFF 绝不入库；避免机械复刻单一版权图集；引入 CHGIS 等第三方矢量前必查与 `CC BY 4.0` 的协议兼容性。
- **断代一致性**：图册断限 ≠ 切片年份时，以文献事件校核并在 `note` 写清依据；拿不准宁缺毋滥。
- **精度与体积预期**：目标是「显著优于 Cliopatria 的粗轮廓」，输出统一 3 位小数（约 110 米级）+ 拓扑保形简化；全库 47 片目前约 6.53 MB，单次精修仅动目标切片，严禁误跑全库二次简化。
- **失败隔离**：`refine-eras.py` 默认 `--dry-run`，未匹配 `NAME` 显式报错并给出候选名提示，绝不静默丢弃；母本在 `data/refinements/`，切片改动在 Git 内可整体回退。
