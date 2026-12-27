# 扩充新水印样式指南

本技能采用「样式注册表 + Demo 选款 + 按需收数 + 独立样式渲染器」的可扩展架构。新增第 2、第 3 款水印样式时按以下四步接入：

## 1. 在 `styles/registry.json` 注册新样式

在 `styles` 数组中新增一个对象，字段保持完整：

```json
{
  "id": "editorial-hairline-bottom",
  "name": "新样式中文名称",
  "summary": "一句话描述视觉结构、字体、包含元素与适用照片类型。",
  "demo_images": [
    "assets/demos/editorial-hairline-bottom.jpg"
  ],
  "spec_doc": "references/style-02-editorial-hairline.md",
  "required_inputs": [
    {
      "key": "photo",
      "label": "底图照片",
      "description": "需要打水印的运动原图"
    },
    {
      "key": "metrics",
      "label": "所需运动数据",
      "description": "明确列出该样式需要哪几项数据（例如：距离、配速、心率、地点名称等）"
    }
  ],
  "optional_params": {}
}
```

> 当 `styles` 数组长度 `>= 2` 时，Agent 在用户未指定样式时会自动展示各款 `demo_images` 供用户挑选，随后严格按所选样式的 `required_inputs` 向用户收集对应数据。

## 2. 补充视觉令牌文档

在 `references/` 下新建 `style-0X-<id>.md`，写清：
- 字体家族、可变轴或字重、数字特性（`pnum` 或 `tnum`）、字号相对于 `1500px` 基准宽度的比例；
- 轨迹或图形元素的线宽、颜色、是否包含起终点标记；
- 适合什么样的照片负空间（顶部天空、底部暗影、侧边留白等）与避障规则。

## 3. 在 `scripts/watermark_cli.py` 挂载 HTML 模板函数

在 `STYLE_BUILDERS` 字典中注册 `build_html_<style_id>(cfg, scale, svg_data)`，复用统一的：
- GPX / Strava PNG 轨迹中心线提取器；
- 多段数据合并计算器；
- 原图保护区 `max_diff == 0.0` 像素完整性校验；
- 无头 Chrome 透明层渲染、`try/finally` 进程清理与 `360px` Feed 流缩略图导出。

## 4. 生成无隐私风险的官方 Demo 图

准备一张不包含真实用户正脸隐私的运动场景底图，调用 `scripts/watermark_cli.py render --style <id>` 真实渲染导出 `assets/demos/<id>.jpg`（建议控制在 `750×1000` 或 `1080×1440`、文件大小 `< 500 KB`），并在 `SKILL.md` 的样式速览表与 `README.md` 中同步补充一行说明。
