# ClipSlim-AI

Windows clipboard screenshot downscaler prompt for AI token savings.

面向 Windows 2K/4K 屏幕用户的极简剪贴板截图助手：截完图立即弹出简洁选择窗（**用于 AI 输入** vs **不用于 AI 输入**）。

- 点击 **用于 AI 输入**：将剪贴板中的图片按目标标准等比缩放到 1K 级别并原位写回剪贴板，直接 `Ctrl+V` 粘贴给 AI。
- 点击 **不用于 AI 输入**：保持原图分辨率不变。

## 已确认的交互原则

- **不设自动消失超时**：弹窗会一直保留，直到用户明确点击「用于 AI 输入」或「不用于 AI 输入」（或被新的截图替换），避免离开座位时错过选择。

## 当前状态

- 已完成前置项目骨架与 Git 初始化，暂未实现核心业务逻辑。
- **1K 降分辨率标准**：`TBD`（等待 Codex 审核建议后确定具体像素规则与压缩策略）。

## 规划目录结构

```text
ClipSlim-AI/
├── .gitignore
├── LICENSE
├── pyproject.toml
├── README.md
├── src/
│   └── clipslim_ai/
│       └── __init__.py
└── tests/
    └── .gitkeep
```
