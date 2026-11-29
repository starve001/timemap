# 历史舆图图片 → GeoJSON → MAPDEX 入库与网页微调 SOP

> 本文档沉淀自《中国历史地图集》第二册 图 13-14《西汉时期全图》端到端落地实操，供后续任意朝代图幅复用。**新开对话时，直接把本文件与目标图片、切片年份交给 Agent 即可按步复现。**

---

## 快速复用提示词（给以后新对话直接粘贴）

不需要自己查年份、出处或英文 `NAME`，直接发图让 Agent 自动分析即可：

```text
请严格按照 tools/历史舆图转GeoJSON入库SOP.md 处理图片 <图片路径>：
请先看图并对照 data/eras/index.json 自动分析图幅出处、断代、应合入的目标切片年份与对应政权 NAME，再决定纯线或闭合构面填色方案；完成配准和抽线叠图后给我看一眼确认，最后合片、登记台账并截网页实景图验收。
```

---

## 阶段 0：自动读图分析、核键与版权隔离

1. **自动读图识别（无需用户手填元数据）**：
   - 拿到图片后先看图读取左上角/图框标题、政权名、年代注记（如「前110年—前46年」「元始二年」等）、比例尺与图例，自动判断图幅归属（全朝疆域图 vs 局部分幅图）与图册出处。
   - 对照 `data/eras/index.json` 的 47 个切片年份，自动选出断代吻合的切片（如西汉全图 → `-60`、`-1`；元全图 → `1300`；若遇 `1279` 这类合并了四大汗国的 `Mongol Empire`，自动规划 `insert + subtract_from` 拆分）。
   - 自动检查目标 `data/eras/world_<年>.geojson` 中已有的英文 `NAME` 与现有边界，判断是否需要与 `tools/build-qin-han-eras.py` 等脚本协调，并在正式写库前列出分析结论。
2. **图源要求**：优先选用大陆权威历史图集（如谭其骧《中国历史地图集》）无水印、平展无中缝折弯、**带清晰经纬网和四周度数标注**的高清原图（宽 ≥ 2000 px）。
   - 若从 WordPress 站点（如 `dituji.com`）获取，尝试去掉图片 URL 中的 `-scaled` 后缀通常可拿到约 `2900×2030` 原尺寸扫描图。
3. **版权与 Git 红线**：
   - 原图、中间裁切图、配准栅格统一放 `_geo-work/`（已写入 `.gitignore`），**严禁提交进 Git**；若临时放在 `picture/`，提交前务必移入 `_geo-work/` 或清理。
   - 入库的只有纯矢量 GeoJSON（`contributions/` 或 `data/refinements/`）与文字出处 `source`。

---

## 阶段 1：经纬网亚像素量测与经验圆锥配准

1. **初始化与四角读数**：
   ```powershell
   python tools/graticule-geotiff/scripts/inspect_map.py "<原图>" --init "_geo-work/work/<代号>/sheet_init.json"
   python tools/graticule-geotiff/scripts/inspect_map.py "<原图>" --preview "_geo-work/work/<代号>/tl.png" --box 0 0 800 500
   ```
   读出四边内框、图例框与南海诸岛插图的像素坐标，构造避开图例和插图的凹多边形 `frame`。
2. **批量量测经纬交点（≥ 15–29 点，留约 1/5 作独立 `check` 点）**：
   - 谭图蓝色经纬线可用局部高通青色响应 `cyan = (B-R)*0.7 + (G-R)*0.3` 减去 `15×15` 均值滤波背景（屏蔽 `B < 120` 黑字），沿经线/纬线两方向避开交点中心 `[-45,-8] ∪ [8,45]` 投影求峰值 + 抛物线亚像素定位。
   - 用 `tools/graticule-geotiff/scripts/models.py` 的 `fit_model("conic", loc, px)` 检验拟合与独立检查点误差，要求 **检查点 RMSE ≤ 4 px**（谭图平展全图实测约 `1.6 px`）。
3. **必做视觉核验**：输出全部交点的 3× 放大十字丝拼图（`intersections_verify.png`），逐点肉眼确认无一例误吸附到河流或文字。
4. **输出 QGIS 可用 EPSG:3857 配准底图**：
   - 环境有 `rasterio` 时直接跑 `python tools/graticule-geotiff/scripts/register.py "<原图>" "sheet.json" "_geo-work/tif/<名>_EPSG3857.tif"`；
   - 若环境无 `rasterio`，可直接用 `models.py` + `scipy.ndimage.map_coordinates` + `PIL` 输出 **`_geo-work/tif/<名>_EPSG3857.png` + `.pgw` 世界文件 + `.prj`（EPSG:3857 WKT）+ `.registration.json`**，拖进 QGIS 同样自动精确落位。

---

## 阶段 2：提取纯政权边界线（`LineString` 贡献层）

适用于“只保留线，叠在网页上自然不突兀”或作为阶段 3 构面的精确线网。

1. **CMYK 套印防漏色分离（关键实测经验）**：
   - 谭图紫红色「政权部族界」斜线晕带印在淡紫/白底时 `B-G` 很高，但**印在黄褐色（青藏/羌）或黄绿色（东北/辽东）底色时，蓝通道被黄墨吸收，`B-G` 会降至 `4~20`**。
   - 实测兼容全底色的分离阈值（同时干净排除 `B-G << -15` 的棕褐现代国界、`G > 200` 的淡紫匈奴底色和黑字）：
     ```python
     raw_mag = frame_mask & ((R - G) >= 24) & ((B - G) >= 4) & (R >= 110) & (B >= 100) & (G <= 192)
     ```
2. **形态学闭合成带（严防两大坑）**：
   - `binary_closing(disk(5))` 合并斜线纹理 → 去 `< 180 px` 碎斑 → `binary_closing(disk(10))` 跨过压线汉字；
   - **坑 1**：绝不对整张图调用 `binary_fill_holes`（闭合国界会把整个国家内部填成实心！），只能对反色掩膜做连通域，**仅填充 `< 900 px` 的字符小洞**；
   - **坑 2**：用 `np.bincount(lbl.ravel())` 筛连通域时，必须显式设置 `keep[0] = False`，避免把背景标签 `0` 误选进去。
3. **骨架化与无缝拓扑追线**：
   - Zhang-Suen 细化后，必须做 **3×3 L 型阶梯角冗余像素清理**（不破坏 8 连通前提下删掉直角多余点），否则每个拐角都会产生伪 3 度三角节点把曲线切碎；
   - 剪去 `< 45 px` 毛刺 → 将相邻 `deg >= 3` 交叉点簇收缩为单一虚拟节点 → 追踪所有弧段 → 合并伪 2 度断点链 → 像素空间 `LineString.simplify(2.5~2.8)` → 牛顿迭代反算 `conic` 模型转为 WGS84（3 位小数）。
4. **人工叠图剔噪 & 合并入贡献层**：
   - 把带编号的弧段叠回原图与 `data/basemap/natural-earth.geojson` 核查，人工剔除零星误检的现代省界/国界短段或文字微环，按历史地理边界首尾拼接命名（如 `西汉·北疆与东北疆界（谭图2-13）`）。
   - 写入 `contributions/<handle>/<slug>.geojson`（仅含 `LineString`，设好 `start_year`/`end_year`/`source`/`contributor`/`license`/`traced_on`），跑门禁确认 0 错误 0 提醒：
     ```powershell
     node tools/validate-contribution.js contributions/<handle>/<slug>.geojson
     ```

---

## 阶段 3：闭合线拓扑构面 + 海岸线裁剪 + 历史主题填色

当需要把精修疆域以填色政权形式并入 `data/eras/world_*.geojson`（与纯绿线 0 误差贴合）时执行：

1. **水密拓扑构面（`shapely.ops.polygonize`）**：
   - 直接复用阶段 2 的精确弧段坐标，保证面边界与贡献层绿线逐顶点重合；
   - 补齐内陆次级分界（如凉州敦煌与西域都护府按玉门关—马鬃山自然走向画折线，避免生硬竖直线）；
   - 将入海端点延展至外海并连成海域封口线（把不属于本政权的离岛如台湾/日本/琉球隔在封口线外），对 `< 0.5°` 端点微缝吸附对齐后 `unary_union` → `polygonize`，用各政权内部代表点拾取每个闭面。
2. **1:10m 海岸线裁剪与断代离岛考据**：
   - 临海政权统一与 `.tmp-basemap-src/unpacked/ne_10m_land/ne_10m_land.shp`（无则回退 `data/basemap/natural-earth.geojson`）取交，消除锯齿与漂海；
   - 离岛严格按切片年份史实处理（如西汉珠崖郡前 46 年罢，故 `world_bc60` 含海南岛而 `world_bc1` 扣除海南岛）。
3. **暗底历史主题填色（不刺眼、不撞色）**：
   - 选低饱和矿彩/漆器感暗调色，确保相邻政权色相清晰拉开，参考色板：
     - 中原正统示例：汉绛朱 `#9E4A42`
     - 羁縻/都护统辖：`ctrl: "protectorate"` 用鎏金斜纹 `#C9A24B`（半透明透出内部城邦与地形）
     - 草原汗国示例：漠北紫黛 `#7B5E8C`（若属内附藩属可设 `ctrl: "tributary"` 叠斜纹，同时用 `_fill` 防止与中原撞成同色棕黄）
     - 东北/林海示例：松青 `#4E7D63`；高原部族：古铜赭 `#8C6244`；西南政权：靛青 `#52738E`
   - 要素属性同时写 MAPDEX 用的 `_fill` 与 QGIS/通用 GeoJSON 用的 `fill` / `fill-opacity` / `stroke`，把**未简化纯矢量母本**存入 `data/refinements/<slug>.geojson` 长期入库。

---

## 阶段 4：合片、邻国裁边、前端微调与台账

1. **先预演再落盘（`tools/refine-eras.py`）**：
   ```powershell
   # 预演：查看匹配情况、邻接裁切影响、顶点数与体积变化（不改写文件）
   python tools/refine-eras.py data/refinements/<slug>.geojson --clip-neighbors

   # 确认无误后落盘合片（仅简化本次改动要素，3 位小数，绝不对全库 47 片跑 simplify-eras.ps1）
   python tools/refine-eras.py data/refinements/<slug>.geojson --clip-neighbors --apply
   ```
   - 拆分巨型政权（如从 `world_1279` 的 `Mongol Empire` 挖出 `Yuan Dynasty`）时，在补丁属性中写 `"action": "insert"` 与 `"subtract_from": "Mongol Empire"`。
   - `refine-eras.py` 落盘前会在内存中对所有新增/替换/裁切要素执行硬拓扑校验，未改动的旧 Cliopatria 要素原生瑕疵降级为提醒，不误拦合片。
2. **前端显示微调核查（`server/src/main/resources/static/index.html`）**：
   - 现已支持优先读取 `properties._fill` 渲染政权填色与描边，并将带 `_fill` 要素的注记统一提亮为 `#EFE3CE` 保证暗底清晰可读（不含 `_fill` 的旧切片行为不变）。
   - 若新增了重点政权中文名，同步检查 `index.html` 的 `PRIORITY` 标注保送数组与 `data/eras/name-zh.json`。
3. **登记溯源台账**：在 `data/eras/REFINEMENTS.md` 新增一行，记录日期、切片、政权、补丁母本、图册页码与配准 RMSE。

---

## 阶段 5：静态构建与网页实景截图验收

1. **语法校验与静态构建**：
   ```powershell
   node tools/check-syntax.js
   node tools/build-pages.js
   ```
2. **无头浏览器实景截图（避开 3 个 Windows 实测坑）**：
   - **坑 1（`.mjs` MIME 拦截 Worker）**：Windows 下 Python `SimpleHTTPRequestHandler` 默认把 `.mjs` 识别为 `text/plain`，会直接阻断 MapLibre 的 GeoJSON Worker 导致所有矢量层不渲染。本地验图脚本必须显式配置：
     ```python
     extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                       ".mjs": "application/javascript", ".js": "application/javascript",
                       ".webp": "image/webp", ".json": "application/json", ".geojson": "application/geo+json"}
     ```
   - **坑 2（单线程队列超时）**：使用 `ThreadingMixIn` 多线程 HTTP 服务，防止并发瓦片和切片请求排队阻塞。
   - **坑 3（软渲染超时触发降级画布）**：Playwright 优先走正常 GPU 渲染（不强加 `--enable-unsafe-swiftshader`），避免 12 秒内 `ne-vec` 未完触发离线降级；且 `tools/smoke-app.py` 仅测试 755 年，必须按本次目标年份（如 `#y=-1`）实景截图。
3. **必查三张图 + 两项指标**：
   - 控制台 `MAP_ERRORS: []`、`PAGE ERRORS: []`，`window.__contribsDebug()` 命中新要素；
   - 肉眼核验三视角：**① 全景（版图 + 绿线）**、**② 关版图（仅纯绿线叠 3D 地形）**、**③ 重点边疆特写**，确认线条贴合山川湖泊、填色与闭合绿线零缝隙、注记清晰不突兀。
