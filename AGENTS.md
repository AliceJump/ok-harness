# ok-harness 协作规范

本仓库是专精于 **ok-script 自动化生态** 的独立 Web/桌面 Agent 编码软件工作台（类 DeepSeek Harness 可逆插件架构），同时保留 CLI 与 Stdio MCP 能力。

## 核心架构与红线

1. **资源外置**：所有前端 Web 界面文件严格外置于 `src/ok_harness/web_static/`（`index.html`、`styles.css`、`app.js`），禁止在 Python 源码中硬编码内嵌 HTML/CSS/JS 字符串。
2. **零外部锁定**：宿主仅使用 Python 3.11+ 标准库（`http.server`、`sqlite3`、`ctypes` Win32 DPAPI、`ast`、`tomllib`、`zlib` 纯标准库 PNG 解码裁剪兜底），无需 `npm install` 或第三方 pip 包即可直接双击 `start.cmd` / `start_desktop.cmd` 启动。
3. **安全与密钥保护**：所有模型 API Key 一律经 Windows DPAPI (`CryptProtectData` CurrentUser) 加密保存在 `%LOCALAPPDATA%\OkHarness\providers.dpapi`（默认只读复用 `%LOCALAPPDATA%\AgentDesk\api-key.dpapi` 连接本机 `codex-muti`），绝不在前端回显或写入代码仓。
4. **对被调试业务仓零污染**：禁止工具覆写目标项目的 `configs/*.json`；离屏沙箱 `smoke` 必须将可变目录重定向到系统临时目录。

## 本地验证

```powershell
$env:PYTHONPATH = "src"
python -X utf8 -m ruff check .
python -X utf8 -m unittest discover -s tests -p "test_*.py" -v
```
