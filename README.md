# sport-track-watermark（运动轨迹水印）

为跑步、越野跑、爬山、徒步、骑行等户外照片叠加**零重绘矢量 GPS 轨迹 + 核心运动数据水印**的通用 Agent Skill（兼容 Claude Code、OpenAI Codex / GPT 与 Google Antigravity）。

![Demo Preview](assets/demos/neon-expanded.jpg)

## 核心特性

1. **可扩展多样式选款工作流**：
   - 先展示 `styles/registry.json` 中的可选水印样式与 `assets/demos/` 示例图供用户选择；
   - 再根据所选样式的 `required_inputs` 定向收集底图、轨迹（Strava 透明贴纸 / 轨迹截图 / `.gpx` 文件）与运动数据（支持多段记录自动相加合并）；
   - 最后自动勘测底图主体保护区（人脸、关键装备、现场题字零遮挡且像素 `max_diff = 0.0`）与暗部负空间动态落位。
2. **首款内置样式：`neon-expanded`（极简荧光轨迹 · SF Pro 扁宽印章）**：
   - **零框线、零品牌 Logo、轨迹只留单根平滑曲线**：默认户外机能荧光绿 `#84FF00`（可选纯白 `#FFFFFF`），通过 Zhang-Suen 骨架细化从轨迹截图提取单像素中心线矢量化为圆润 SVG 路径；
   - **原生 `SF Pro` 扁宽可变轴 + 比例数字**：调用 macOS 原生 `SF Pro` 可变字体宽度轴（`wdth: 148`），强制启用 `proportional-nums`（`'pnum' 1`）与光学字偶距，彻底消除等宽数字下 `11` 的大间隙；
   - **小红书双列 Feed 流可读性校准**：自动随原图分辨率等比缩放并导出 `360px` 宽双列信息流模拟小卡供目视复验。

## 安装

### Claude Code
```bash
git clone https://github.com/championwang00/sport-track-watermark ~/.claude/skills/sport-track-watermark
```

### Codex (GPT)
```bash
git clone https://github.com/championwang00/sport-track-watermark ~/.codex/skills/sport-track-watermark
```

### Antigravity / 多端共用软链接
```bash
git clone https://github.com/championwang00/sport-track-watermark ~/.agents/skills/sport-track-watermark
ln -s ~/.agents/skills/sport-track-watermark ~/.claude/skills/sport-track-watermark
ln -s ~/.agents/skills/sport-track-watermark ~/.codex/skills/sport-track-watermark
ln -s ~/.agents/skills/sport-track-watermark ~/.gemini/config/skills/sport-track-watermark
```

## 目录结构

- `SKILL.md`：Agent 交互与避障制作主规程
- `styles/registry.json`：水印样式注册表（样式描述、Demo 路径与所需输入定义）
- `assets/demos/`：各样式示例预览图
- `scripts/watermark_cli.py`：轨迹骨架提取、GPX 解析、多段数据合并、无头 Chrome 透明层合成与 Feed 缩略图导出引擎
- `references/style-01-neon-expanded.md`：样式 01 完整排印与空间令牌
- `references/adding-new-styles.md`：新增后续水印样式的接入规范

## 环境依赖

- macOS（内置 `SF Pro` 可变字体 `/System/Library/Fonts/SFNS.ttf` 或 `/Library/Fonts/SF-Pro.ttf`）
- Google Chrome 或 Chromium（供 `--headless=new` 渲染透明矢量层）
- Python 3 + `numpy` + `Pillow`
