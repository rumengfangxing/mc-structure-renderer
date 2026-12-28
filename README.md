# MC Structure Renderer 2.0 (`mc-structure-renderer`)

用于在无 Blender、无 GPU 环境下，按需拉取 Minecraft `1.20.1` 原版与模组真实 `blockstates / models / textures`，并对任意 `.nbt` 结构输出**外观四向 + 逐层正交平面图（含 1×2 玩家胶囊 3D BFS 可达性热力图）+ 梯井竖向纵剖面图 + 工程自动化体检报告**，配合 6 维度 100 分 + 4 条硬红线准入流程使用。

## 2.0 新增核心能力
- **薄方块严格状态渲染 (`mc_model_resolver.py`)**：所有 `*_pane / *_bars / *_fence / *_wall` 在回退渲染时严格读取 `.nbt` 中的 `north/south/east/west`（及墙类 `low/tall/up`）属性；未预烘焙连接状态的方块会直接渲染为孤立细棍并在体检图中亮洋红报警，不再掩盖实机断连 Bug。
- **自动逐层正交平面图 + 3D 1×2 BFS 可达性叠层 (`--floor-plans-out`)**：自动识别建筑各可行走楼层 `Y` 坐标，从外围入口运行真实玩家 1×2 碰撞箱 3D BFS，以绿色（可达）/ 紫色（不可达孤岛）/ 亮洋红（断连薄方块）/ 橙色（战利品容器）/ 红色叉号（梯井脱节或孤立 1×1 `vault_gate`）清晰标注。
- **自动梯井竖向纵剖面图 (`--sections-out`)**：自动锁定主梯井/楼梯间坐标沿 X/Z 轴切开纵剖面，彻底消除外墙与核心筒遮挡，直观检查梯子与各层楼板门洞是否无缝桥接。
- **结构化自动化体检 JSON (`--audit-json`)**：输出断连薄方块统计、未桥接梯井入口、超长无分段直落梯井、孤立 `fib_mod:vault_gate`、不可达战利品箱、室内光照 0 暗区占比与硬红线（`vetoes`）判定。

## 依赖
- Python 3.9+
- `numpy`, `pillow`（零 3D 引擎外部依赖）

## 工作原理（按需拉取，自动缓存）
1. 扫描 `.nbt` 的 `palette` 以及 `Copycats+` 方块实体的 `Material.Name`。
2. 优先从 `--local-assets`（例如 `FIB-mod/src/main/resources` 或本地自建 `local_assets/<modid>/`）加载；
3. `minecraft:*` 按单文件从 `InventivetalentDev/minecraft-assets` (`1.20.1`) 拉取并落盘缓存；
4. 模组方块通过 Modrinth API 自动拉取对应 `1.20.1 Forge` JAR 并仅抽取当前建筑用到的 JSON 模型与 PNG 贴图；
5. 无法公网直拉的私有/闭源模组，会在控制台 JSON 报告的 `fallback_textures` 中列出，将其 JAR 里的 `assets/<modid>/` 放入 `local_assets/` 即可永久生效。

## 快速用法
```bash
python3 render_structure.py path/to/building.nbt \
  --out preview_sheet.png \
  --floor-plans-out preview_floors.png \
  --sections-out preview_sections.png \
  --audit-json audit.json \
  --local-assets path/to/FIB-mod/src/main/resources \
  --cache-dir .mc_asset_cache
```

## 输出内容
- `--out`：6 格肉眼复查总览图（西南 / 东南 / 东北 / 西北四向外观 + 2 层室内水平剖面），顶部带尺寸、方块数与真实贴图命中率统计。
- `--floor-plans-out`（推荐）：全楼层 90° 顶视正交平面蓝图 + 1×2 BFS 可达性与工程缺陷叠层。
- `--sections-out`（推荐）：沿主梯井/楼梯间自动切开的 X/Z 竖向纵剖面图。
- `--audit-json`（可选）：结构化自动化体检报告（含 `vetoes` 硬红线清单）。
- `--hero-out`（可选）：`1024×768` 主立面近景特写图。
