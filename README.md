# code-obfuscator-skill

一个 AI Agent Skill：递归混淆指定目录中的 **Python** 文件，输出一份结构完整、可直接运行的副本。源目录不会被修改。

- 使用 [Pyarmor](https://pyarmor.readthedocs.io/) 9.x（强制锁定主版本 9，旧版本直接报错）

目录中没有 `.py` 文件时终止流程，不创建任何产物。

## 它能做什么

- 递归收集目标目录下所有 `*.py`，自动跳过 `__pycache__`、`venv`、`.git`、`node_modules` 等无关目录。
- 把整棵目录树复制到 `<目标目录>/<目录名>_混淆`，非源码资源（json、配置、图片等）一并保留。
- 单个源文件超过 30 KB，或代码对象数超过 150 时，按完整的顶层语法块拆成 `原名_1.py`、`原名_2.py` …；原文件变为聚合入口，保留 docstring、`__future__` 导入、`__all__` 与 `if __name__ == "__main__":` 块。
- 拆分后、混淆前自动校验分片：`import *` 不会携带下划线开头的私有名（如 `_ENV_FILE`），若私有全局量被拆到不同分片，会从定义它的分片注入显式 `from <stem>_n import <名>`（带相对/绝对回退），并对所有分片做 `compile()` 语法门禁。
- 混淆完成后附带 `pyarmor_runtime_*` 运行时包；若输出目录存在 `scripts/`，运行时包会自动移入该目录，便于入口脚本就近加载。
- 自动校验每个 pyarmor 产物的 `from pyarmor_runtime_* import __pyarmor__`：包名错误会改写，缺失会在 `__pyarmor__(...)` 调用前补上。
- 输出目录写入 `.obfuscator-output` 隐藏标记，重跑时自动排除既往产物，避免二次混淆。
- 在输出目录确保 `requirements.txt` 包含 `pyarmor>=9,<10`（不存在则创建，已存在则追加或规范化该行）。

## 安装 Skill

**前置依赖**（脚本运行需要）：

- Python 3.10+
- Pyarmor 9.x（脚本校验 CLI 主版本，非 9.x 直接报错）

```bash
# Pyarmor 需要从官方 PyPI 安装（清华等镜像源通常没有）
python -m pip install -i https://pypi.org/simple "pyarmor>=9,<10"
```

**安装到 AI Agent**：克隆仓库，把整个目录放进 Agent 的 skills 目录：

```bash
git clone https://github.com/sihaixuan/code-obfuscator-skill.git
```

各平台放置位置：

| 平台 | 放置位置 | 说明 |
| --- | --- | --- |
| WorkBuddy | `~/.workbuddy/skills/code-obfuscator-skill/`（Windows：`C:\Users\<用户名>\.workbuddy\skills\code-obfuscator-skill\`） | 原生支持 `SKILL.md`，重开会话后自动识别 |
| Claude Code | `~/.claude/skills/code-obfuscator-skill/` | 原生支持 `SKILL.md` |
| OpenAI Codex | 项目根目录 `AGENTS.md` | 把 `SKILL.md` 的 Workflow 与参数表并入 `AGENTS.md`；脚本跨平台可直接使用 |
| 豆包桌面/工作模式 | 选择“本地电脑”模式并授予文件与命令执行权限 | 让 Agent 读取本目录的 `SKILL.md` 后调用脚本 |

真正跨平台的是 `scripts/obfuscate_dir.py` 本身；平台差异只在于“如何把 `SKILL.md` 的指令喂给 Agent”。

## 使用 Skill

安装后，在 Agent 对话中直接用自然语言描述即可，Agent 会读取 `SKILL.md` 并调用脚本：

```text
混淆 F:\work_space\dev\python\my_project
```

默认输出到 `F:\work_space\dev\python\my_project\my_project_混淆`，源目录不会被修改。

指定输出目录：

```text
混淆 F:\work_space\dev\python\my_project，输出到 D:\release\my_project_out
```

需要覆盖已有产物时，直接说明（Agent 会加 `--force` 重跑）：

```text
重新混淆 F:\work_space\dev\python\my_project，覆盖旧产物
```

执行完成后 Agent 会汇报输出目录、混淆文件数，以及是否触发了大文件拆分、运行时归位等处理；如需要，还可以要求它导入产物模块做一次运行冒烟验证。

## 直接命令行使用

不经过 Agent 也可以直接运行脚本：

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
| `--size-kib 30` | 超过该大小的 `.py` 先拆分，默认 30 KB |
| `--max-objects 150` | `.py` 代码对象数超过该值也拆分（Pyarmor 试用版必需） |
| `--no-code-cap` | `.py` 关闭代码对象预算，只按文件大小拆分 |
| `--force` | 覆盖已存在的输出目录 |
| `--pyarmor <path>` | 显式指定 pyarmor 可执行文件 |

## 目录结构

```
.
├── SKILL.md                              # Skill 定义：工作流、参数、行为约定
├── scripts/
│   └── obfuscate_dir.py                  # 完整流程脚本（扫描→复制→拆分→校验修复→混淆→归位/自愈→汇总）
└── references/
    └── pyarmor-notes.md                  # Pyarmor 安装源、CLI 路径、试用版限制
```

## 安全提醒

混淆不是加密。Pyarmor trial 只能产出默认 std 混淆，公开工具已能对其做静态脱壳并得到准确的字节码反汇编。请：

1. 不要把 API key、密钥等机密硬编码在客户端代码里，改用环境变量或服务端下发。
2. 检查输出目录，避免 `.env` 等明文凭证文件被复制到产物中。
3. 需要更强保护时，使用 Pyarmor 正式授权的 `--enable-bcc --enable-rft --mix-str` 等选项，或把核心逻辑移到服务端。

## License

MIT
