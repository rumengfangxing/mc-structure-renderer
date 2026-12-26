# mc-nbt-preview

零 Blender、零 GPU 依赖的 **Minecraft 1.20.1 `.nbt` 结构真实贴图 3D 渲染器**。  
专为模组包建筑制作、CityWorld 蓝图质检以及 AI 辅助建筑生成的**视觉复查（Render → Inspect → Score）**打造。

## 核心特性

- **按需拉取真实资产（自动本地缓存）**
  - 自动扫描 `.nbt` 的 `palette` 以及 `Copycats+` 方块实体的 `Material.Name`，只拉取当前建筑实际用到的资源。
  - 原版 `minecraft:*` 自动从 `InventivetalentDev/minecraft-assets` (`1.20.1`) 单文件拉取。
  - 模组方块（Create、Copycats+、Steam 'n' Rails、Farmer's Delight、Lightman's Currency、TACZ 等）通过 Modrinth API 自动拉取 `1.20.1 Forge` JAR 并按需抽取对应的 `blockstates / models / textures`。
- **真实方块模型解析**
  - 支持 `blockstates`（`variants` / `multipart`）、`models` 递归继承（`parent`）、`#texture` 变量替换、`elements` 局部旋转与 UV 映射。
  - 原生支持 `Copycats+` 动态材质替换（斜坡、梁柱、薄片等），还原真实屋顶与建筑细节。
  - 自动处理玻璃/铁栏杆/门/树叶 Alpha 通道与草地/树叶生物群系染色。
- **开箱即用的 6 视角质检总览图**
  - 仅依赖 `numpy` 与 `pillow`，基于 Z-Buffer 软光栅渲染，保留 MC 像素锐度，带方向光照与体素 AO。
  - 单条命令输出 **4 视角外观（SW/SE/NE/NW）+ 2 层室内水平剖面图**，几秒内完成结构外观与室内动线的肉眼复查。

## 快速开始

### 1. 安装依赖
```bash
pip install numpy pillow