---
name: ok-harness
description: 跨 ok-script 1.x/2.x/3.x 项目的统一 Agent Harness：工作区多仓画像、版本升级体检、持久化配置迁移守卫、零污染 Qt/任务沙箱冒烟、安全单测执行与动态 MCP 代理。
---

# ok-harness 使用规程

处理本机任意 `ok-script` 业务仓库（如 `ok-gf2`、`ok-end-field`、`OK-AzurPromilia`、`ok-infinity-nikki`）的日常迭代、跨大版本升级（2.x → 3.x `ok.ui.qt.kit`）、模板/i18n 检查或实机 MCP 联调时，优先使用 `ok-harness` 作为前置探测与后置验收闸门。

## 标准工作流

1. **项目画像与技能发现（改码前必做）**
   ```powershell
   $env:PYTHONPATH = "./src"
   python -X utf8 -m ok_harness discover <workspace_dir>
   python -X utf8 -m ok_harness skills <目标仓库路径>
   ```
   确认目标项目的 `ok-script` 锁定版本、UI 技术栈（`ok-pyside-minimal` 纯 `kit` 还是混合 Fluent 皮肤）、本地 `.agents/skills/*` 与框架内置 `agent_resources` 技能路径，再读取匹配的领域 `SKILL.md`。

2. **静态与环境红线体检（升级 / 发版前必做）**
   ```powershell
   python -X utf8 -m ok_harness doctor <目标仓库路径> --against-ref origin/master
   ```
   重点拦截以下真实事故点：
   - `ENV-QT-COLLISION`：`ok-pyside-minimal` 与 `PySide6` / `PySide6-Essentials` 共存覆盖 `site-packages/PySide6`。
   - `ENV-OPENCV-DUP`：多个 `opencv-*` wheel 互相覆盖 `cv2`。
   - `CFG-SEQUENCE-TRAP`：`windows.interaction` 或 `capture_method` 写成标量类而非 `list`（触发 3.x Qt 捕获页 `len(type)` 崩溃）。
   - `PYAPPIFY-SYNC`：`pyappify.yml` (`--no-deps`) 指向的 `requirements.txt` 与 `pyproject.toml` 框架版本失步。
   - `TPL-SPLIT-GEOM`：手裁 PNG 混入 `assets/templates/`（破坏 `<name>_<W>x<H>_<x>_<y>.png` 缩放几何契约）。
   - `I18N-DUP-MSGID` / `OCR-FIX-LEN`：`.po` 重复 `msgid`、`.mo` 过期、`ocr_text_fix.json` 非等长映射。
   - `CFG-MIGRATION-GUARD`：删除或重命名 `default_config` 持久化键却未声明 `config_key_migrations`（避免 `Config.verify_config` 静默清空用户配置）。

3. **零污染沙箱冒烟与安全单测（改码后必做）**
   ```powershell
   python -X utf8 -m ok_harness smoke <目标仓库路径> --qpa offscreen
   python -X utf8 -m ok_harness test <目标仓库路径> --target tests.TestMain
   ```
   - `smoke` 自动将 `config_folder` 与 `screenshots_folder` 重定向到系统临时目录，并校验前后 `git status --porcelain` 完全一致，验证全部注册任务、`custom_tabs` 导入以及 `ok.ui.qt.kit` 亮/暗双色主题 QSS 切换。
   - 涉及自定义 UI 皮肤/视觉回归时，在完成 `offscreen` 冒烟后再用 `--qpa windows` 做真实窗口走查截图。
   - `test` 强制使用完整 `--top-level-directory`（避免缩写 `-t` 被 `ok-script` 当作 `--task` 截获）且绕开 `ok.test.RunTests` 的 `ok.quit()` 退出崩溃。

4. **动态连接运行中的 `ok-script` MCP**
   `ok-script` 的 `LocalMcpServer` 每次启动会动态分配端口（如避让百度输入法占用的 `8765`）并轮换 Bearer Token 写入 `logs/mcp/connections/<pid>-<port>.json`。无需手改静态 MCP 配置文件，直接用代理命令调用：
   ```powershell
   python -X utf8 -m ok_harness mcp-status <workspace_dir>
   python -X utf8 -m ok_harness mcp-call <目标仓库路径> list_tasks
   python -X utf8 -m ok_harness mcp-call <目标仓库路径> screenshot
   ```
