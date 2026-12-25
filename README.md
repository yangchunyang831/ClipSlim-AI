# ClipSlim-AI

Windows clipboard screenshot downscaler prompt for AI token savings.

面向 Windows 2K / 4K 屏幕用户的轻量剪贴板截图工具：截完图进入剪贴板后，自动弹出一个**不抢焦点、不自动消失**的选择窗，由你决定是否降采样后给 AI 使用。

- **用于 AI 输入**：按所选档位使用 Pillow `Lanczos` 缩放 + 轻微 RGB 锐化，并同时以 `PNG`、`CF_DIBV5`、`CF_DIB` 写回剪贴板，随后直接 `Ctrl+V` 粘贴给 GPT Codex、Claude、Gemini 等视觉模型。
- **不用于 AI 输入**：保持原图不动，不修改剪贴板。

> **隐私与本地原则**：所有图像处理完全在本地内存完成，不联网、不调用生成式图片模型、不自动保存原图到磁盘、不在日志中输出像素内容或剪贴板文本。

---

## 模块结构

```text
ClipSlim-AI/
├── pyproject.toml
├── README.md
├── LICENSE
├── src/clipslim_ai/
│   ├── __init__.py
│   ├── __main__.py
│   ├── settings.py             # 默认档位、阈值与类型化配置
│   ├── image_rules.py          # 小图跳过、面积限制、超宽/超长保护规则
│   ├── image_resize.py         # RGBA 归一化、Lanczos 缩放、RGB 轻微锐化与哈希
│   ├── clipboard_formats.py    # PNG / CF_DIBV5 / CF_DIB 编解码与原子写回
│   ├── clipboard_listener.py   # Win32 AddClipboardFormatListener + 去抖
│   ├── state_machine.py        # latest-capture-wins、过期点击与多层防死循环
│   ├── popup_window.py         # WS_EX_NOACTIVATE 不抢焦点、无超时常驻选择窗
│   └── app.py                  # 单槽后台 Worker、消息调度与 CLI 入口
└── tests/
    ├── test_image_rules.py
    ├── test_image_resize.py
    ├── test_clipboard_formats.py
    ├── test_state_machine.py
    └── test_windows_integration.py
```

---

## 默认图像与弹窗规则

### 档位（默认 `balanced`）

| 档位 | 最大长边 | 面积上限 | 说明 |
| --- | ---: | ---: | --- |
| `economy` | 1080 px | 1.2 MP | 更省 Token |
| `balanced`（默认） | 1280 px | 1.6 MP | 清晰度与 Token 成本均衡 |
| `fidelity` | 1568 px | 2.5 MP | 保留更多文字细节 |
| `original` | 不缩放 | 不限制 | 仅保持原图分辨率 |

### 小图跳过与特殊长宽比

- **≤ 640×480（或面积 ≤ 307,200 px）**：直接忽略，不进入处理流程。
- **长边 ≤ 1280 px 且总像素 ≤ 1.6 MP**（例如 `1280×720`）：不弹窗、不写回剪贴板。
- **永远不放大图片**。
- **超宽图（宽高比 2 ~ 3，高度 ≤ 3000 px）**：优先保留短边 ≥ 720 px，长边可放宽至 1920 px（例如 `3440×1440 → 1720×720`）。
- **极端超宽 / 超长图（宽高比 > 3 或高度 > 3000 px）**：优先保护文字可读性，不压成难以阅读的细长条，并在弹窗内给出简短提示；已预留 `TileModeHint`（默认重叠 `56 px`，48–64 px 范围），供 V2 分段切图模式扩展。

### 剪贴板格式与透明度

写回剪贴板时**原子准备并同时提供 3 种格式**：

1. `PNG`（无损保真，保留 `RGBA` 透明通道）
2. `CF_DIBV5`（32-bpp bottom-up BGRA，`BITMAPV5HEADER` + sRGB 色彩空间，保留 alpha）
3. `CF_DIB`（兼容旧应用；若存在有效透明度则白底合成后输出 24-bpp BMP 无文件头数据）

原图若含有效透明度（任意像素 `alpha < 255`）会完整保留 `RGBA`；普通不透明截图保留 `alpha = 255`，不会无条件丢弃通道转为 `RGB`。轻微锐化（`UnsharpMask`）仅作用于 RGB 通道，避免透明边缘出现白边或黑边。

---

## 普通用户直接下载使用（免装 Python）

1. 前往仓库右侧 **Releases** 页面下载最新的单文件 **`ClipSlim-AI.exe`**。
2. 双击运行后不会弹出黑框，也不会占任务栏图标；平时静默待机，仅在你截完大图（如 `Win+Shift+S`）时在右下角弹出选择卡片。
3. **设为开机静默自启**：按 `Win+R` 输入 `shell:startup` 回车，把 `ClipSlim-AI.exe` 的快捷方式放进打开的文件夹即可。
4. **关闭弹窗 / 取消自启**：点击卡片右上角 **`×`** 仅关闭本次弹窗并保留原图，**不影响后台常驻**；如需彻底结束后台程序，请在任务管理器中结束 `ClipSlim-AI.exe`；删除启动文件夹中的快捷方式即可取消开机自启。

---

## 安装与运行

要求：Windows 10/11、Python 3.11+、`uv`。

```powershell
uv sync
uv run clipslim-ai
```

常用启动参数：

```powershell
uv run clipslim-ai --preset balanced --debounce-ms 150
uv run clipslim-ai --preset fidelity --no-sharpen
uv run clipslim-ai --duration 5   # 运行 5 秒后自动退出（便于冒烟测试）
```

也可直接以模块运行：

```powershell
uv run python -m clipslim_ai
```

---

## 运行测试

```powershell
uv run pytest -v
```

- 纯逻辑测试（`test_image_rules.py`、`test_image_resize.py`、`test_clipboard_formats.py`、`test_state_machine.py`）覆盖所有缩放规则、RGBA 保真、格式编解码、多层防死循环、连续截图 `latest-capture-wins`、过期点击保护和写入失败保留原图。
- Windows 集成测试（`test_windows_integration.py`）在非 Windows 平台自动跳过；在 Windows 上会自动备份并恢复当前剪贴板内容，实测真实 `PNG`/`CF_DIBV5`/`CF_DIB` 写回、`WS_EX_NOACTIVATE` 不抢焦点以及 `WM_CLIPBOARDUPDATE` 防死循环。

---

## 打包成单文件 `.exe`

```powershell
uv add --dev pyinstaller
uv run pyinstaller --onefile --noconsole --name ClipSlim-AI src/clipslim_ai/__main__.py
```

生成的单文件位于 `dist\ClipSlim-AI.exe`。

---

## 已知限制

- 当前仅支持 Windows（依赖 `AddClipboardFormatListener`、`WM_CLIPBOARDUPDATE`、`WS_EX_NOACTIVATE`、`MA_NOACTIVATE` 与 Win32 GDI/剪贴板 API）。
- V1 使用纯原生 Win32 无边框置顶窗（零 Tkinter 依赖，点击按钮也不会抢占焦点）；在少数全屏独占游戏或高权限（管理员）应用上，系统 UIPI 可能会限制置顶或消息交互。
- 部分老旧应用仅读取 `CF_DIB` 而忽略 `PNG` / `CF_DIBV5`，因此无法显示透明通道（工具已自动以白底合成输出 24-bpp `CF_DIB` 保证兼容性）。
- V1 未包含系统托盘图标和超长图多段 `tile mode` 自动粘贴（已预留 `TileModeHint`）。
