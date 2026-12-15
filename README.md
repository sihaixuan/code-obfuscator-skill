# code-obfuscator-skill

一个 AI Agent Skill：递归混淆指定目录中的 **Python** 和 **JavaScript** 文件，输出一份结构完整、可直接运行的副本。源目录不会被修改。

- Python 用 [Pyarmor](https://pyarmor.readthedocs.io/) 9.x
- JavaScript 用 [javascript-obfuscator](https://github.com/javascript-obfuscator/javascript-obfuscator)（light / balanced / high 三档）

一次调用同时处理两种语言；某类文件不存在就自动跳过对应工具链，两类都没有则终止。

## 它能做什么

- 递归收集目标目录下所有 `*.py` 与 `*.js` / `*.mjs` / `*.cjs`，自动跳过 `__pycache__`、`venv`、`.git`、`node_modules` 等无关目录。
- 把整棵目录树复制到 `<目标目录>/<目录名>_混淆`，非源码资源（json、配置、图片等）一并保留。
- **Python**：单个源文件超过 30 KB，或代码对象数超过 150 时，按完整的顶层语法块拆成 `原名_1.py`、`原名_2.py` …；原文件变为聚合入口，保留 docstring、`__future__` 导入、`__all__` 与 `if __name__ == "__main__":` 块。混淆后附带 `pyarmor_runtime_*` 运行时包，并校验没有明文 `.py` 残留。
- **JavaScript**：按所选档位混淆，默认 balanced（字符串数组 + 控制流平坦化 + 死代码注入 + 自防御）。
- 输出目录写入 `.obfuscator-output` 隐藏标记，重跑时自动排除既往产物，避免二次混淆。
- 有 `.py` 时，在输出目录确保 `requirements.txt` 包含 `pyarmor>=9,<10`（不存在则创建，已存在则追加或规范化该行）。

## 环境要求

- Python 3.10+
- Pyarmor 9.x（仅在处理 `.py` 时需要；脚本校验 CLI 主版本，非 9.x 直接报错）
- Node.js 16+ 与 javascript-obfuscator（仅在处理 `.js` 时需要）

```bash
# Pyarmor 需要从官方 PyPI 安装（清华等镜像源通常没有）
python -m pip install -i https://pypi.org/simple "pyarmor>=9,<10"

# javascript-obfuscator
npm install -g javascript-obfuscator
```

## 直接命令行使用

```bash
python scripts/obfuscate_dir.py "要混淆的目录"
```

默认输出目录为 `指定目录/指定目录_混淆`。要输出到别处，用 `--output`（相对路径基于当前工作目录解析）：

```bash
python scripts/obfuscate_dir.py "要混淆的目录" --output "自定义/输出路径"
```

常用参数：

| 参数 | 含义 |
| --- | --- |
| `--suffix _混淆` | 输出目录后缀，默认拼成 `指定目录/指定目录_混淆` |
| `-o, --output <path>` | 显式指定输出目录；默认 `指定目录/指定目录_混淆`。不能是目标目录或其父目录 |
| `--js-preset {light,balanced,high}` | JS 混淆强度，默认 `balanced` |
| `--js-target <env>` | JS 运行环境：`node`（默认）、`browser`、`browser-no-eval`、`service-worker` |
| `--js-obfuscator <path>` | 显式指定 javascript-obfuscator 可执行文件 |
| `--size-kib 30` | 超过该大小的 `.py` 先拆分，默认 30 KB |
| `--max-objects 150` | `.py` 代码对象数超过该值也拆分（Pyarmor 试用版必需） |
| `--no-code-cap` | `.py` 关闭代码对象预算，只按文件大小拆分 |
| `--force` | 覆盖已存在的输出目录 |
| `--pyarmor <path>` | 显式指定 pyarmor 可执行文件 |
| `--verify-dir <path>` | 只校验/修复已有产物目录的 pyarmor runtime import，不重新混淆（无需传 directory） |

Pyarmor 产物在混淆后会自动校验每个 `.py` 的 `from pyarmor_runtime_* import __pyarmor__` 是否指向随产物一起分发的运行时包；包名错误会改写，缺失会在 `__pyarmor__(...)` 调用前补上。对历史产物可单独运行：

```bash
python scripts/obfuscate_dir.py --verify-dir "已混淆的目录"
```

JavaScript 三档强度：

| 档位 | 特点 | 实测体积* |
| --- | --- | --- |
| `light` | 字符串数组 + 标识符改名，体积/性能影响最小 | ~1 KB |
| `balanced`（默认） | 加控制流平坦化 + 死代码注入 + 自防御，推荐 | ~4 KB |
| `high` | rc4 编码 + 全量控制流 + 字符串拆分 + 对象键变换，逆向难度最高 | ~36 KB |

\* 极简示例源码（~120B）的对照，仅供量级参考。

## 作为 AI Agent Skill 使用

本目录就是一个标准 Skill：把整个仓库放到 Agent 的 skills 目录下，Agent 读取 `SKILL.md` 后即可按其中的工作流调用脚本。

已知可用的平台：

- **WorkBuddy / Claude Code**：原生支持 `SKILL.md` 格式，放到对应的 skills 目录即可。
- **OpenAI Codex**：使用 `AGENTS.md` 作为项目指令，可把 `SKILL.md` 的 Workflow 与参数表并入；脚本本身跨平台可直接使用。
- **豆包桌面/工作模式**：需选择“本地电脑”模式并授予文件与命令执行权限。

真正跨平台的是 `scripts/obfuscate_dir.py` 本身；平台差异只在于“如何把 `SKILL.md` 的指令喂给 Agent”。

## 目录结构

```
.
├── SKILL.md                              # Skill 定义：工作流、参数、行为约定
├── scripts/
│   └── obfuscate_dir.py                  # 完整流程脚本（扫描→复制→拆分→双工具链混淆→校验→汇总）
└── references/
    ├── pyarmor-notes.md                  # Pyarmor 安装源、CLI 路径、试用版限制
    └── javascript-obfuscator-notes.md    # JS CLI 查找、三档预设、target 与性能说明
```

## 安全提醒

混淆不是加密。Pyarmor trial 只能产出默认 std 混淆，公开工具已能对其做静态脱壳并得到准确的字节码反汇编；javascript-obfuscator 属于可逆的代码变换，同样挡不住有决心的逆向。请：

1. 不要把 API key、密钥等机密硬编码在客户端代码里，改用环境变量或服务端下发。
2. 检查输出目录，避免 `.env` 等明文凭证文件被复制到产物中。
3. 需要更强保护时，使用 Pyarmor 正式授权的 `--enable-bcc --enable-rft --mix-str` 等选项，或把核心逻辑移到服务端。

## License

MIT
