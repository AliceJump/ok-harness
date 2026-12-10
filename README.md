# ok-harness (v1.0.0)

面向 **ok-script 游戏与桌面自动化生态** 的独立桌面级 Agent 编码与视觉对拍工作台（零三方依赖标准库底座 · 可逆热插拔插件架构 · `ok-ap-lite` 级原生交互工艺与像素视觉实验室）。

## 启动与停止

- **独立无边框地址栏桌面窗口**：双击 `start_desktop.cmd`（静默常驻服务 `http://127.0.0.1:4328` 并拉起独立 Profile `--app` 桌面窗体）。
- **浏览器工作台模式**：双击 `start.cmd`。
- **一键停止后台常驻服务**：双击 `stop.cmd`（按 `%LOCALAPPDATA%\OkHarness\server.json` 优雅退出）。

## 核心工程与交互打磨亮点

1. **`ok-ap-lite` 同源视觉与微交互体系（全矢量 SVG · 零 Emoji 拼凑）**
   - **变色龙实时画面色调采样（`ambient_colors`）**：对当前载入的游戏截图做 `8×4` 饱和度加权采样，自适应生成环境主副渐变色，并严格避开 `[346°, 18°]` 纯红错误禁区以保障告警辨识度。
   - **四套内置主题包**：内置 `星轨深空 (astral)`、`樱落暮色 (sakura)`、`极夜霓虹 (neon)`、`珍珠柔光 (pearl)` 四套完整色板，持久化于本地 SQLite 并实时联动窗体顶栏色。
   - **呼吸皇冠状态灯 + 同轴阻尼弹簧胶囊（`SpringPill`）+ Fluent 跨卡轮廓光（`RevealBorder`）+ 自适应单行诊断条**：平时零冗余噪音，仅在网关离线或体检报错时自动展开单行操作条；一切截断标签与任务行均配备视口钳制悬浮预览卡（`HoverTip`）。
   - **六扇区星盘快捷轮（`AstralRadialWheel`）与 `Ctrl+K` 全局命令面板**：按住 `Alt+Q`（或画布中键 / 顶栏「星盘」）绽放 60fps 六扇区快捷轮，松手触发脉冲波纹直达抓帧、ZNCC 对拍、Doctor、Smoke、热重载与源码幽灵检视。

2. **三视图高密度中枢舞台（告别空洞聊天黑盒）**
   - **工程与对话（AST 工程驾驶舱 + 流式 Trace 对话）**：零消息态直接呈现当前仓库 AST 解析出的全量注册任务矩阵（含 `default_config` 参数预览、引用 `fL.` 模板数与 `self.lang` 键数）及 `ok-script-toolkit.json > config.py > 默认` 约定取值链。
   - **源码 & Git Diff（内置 `ok-script-toolkit` 风格幽灵注释）**：行内自动展开 `self.lang.<mod>.<key>` 的译文幽灵胶囊（悬停查看六语对照）及 `fL.<name> (W×H)` 模板胶囊（单击直接联动右侧视觉台实测 ZNCC 对拍），并支持一键切换彩色 Unified `git diff`。
   - **16 仓全景矩阵**：跨 `1.x / 2.x / 3.x-kit / 原生 Win32 / IDE 工具链` 横向对比全部本地仓库，支持一键切仓与全仓并发静态体检。

3. **像素级视觉实验室与五大专精面板**
   - **视觉台（`vision_lab.py` + `vision.js`）**：`1.0×–24.0×` 光标锚定滚轮缩放与右键平移、不遮挡边缘像素的星轨角标框（`⌜ ⌝ ⌞ ⌟`）与同图琥珀色 COCO 多框叠加、`13×13` 像素网格放大镜（实时 `(X, Y)` / `#HEX` / `HSV` 采样）、`0.1s` 10 帧轮播比对、左下角 UID 一键脱敏打码、**真实 ZNCC 模板匹配置信度对拍**（OpenCV 加速 + 纯标准库金字塔 ZNCC 双后端，输出 Top-5 峰值、次优误检裕度 `Δ2nd`、跨图批量回放与 `45° → 0°` 收敛 AR 锁定准心动画），以及原子化 Split 模板导出与 `FeatureList.py` 枚举同步。
   - **热重载 / 资源库 / 质量门 / 插件坊**：完整支持无界面 `ok mcp` 动态端口发现与 `reload_tasks` + `run_code` 探测、`self.lang` 六语词库与模板裁图画廊、零污染离屏 `QT_QPA_PLATFORM=offscreen` Smoke，以及类 `dsh` Creator Mode 可逆热插拔插件系统（`26` 个内置 Agent 工具）。

## 命令行与自动化测试

```powershell
$env:PYTHONPATH = "./src"
ruff check src tests
python -X utf8 -m unittest discover -s tests -p "test_*.py" -v
```
