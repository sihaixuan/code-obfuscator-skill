---
name: code-obfuscator-skill
description: 递归混淆指定目录中的 Python 和/或 JavaScript 文件，输出到 指定目录/指定目录_混淆。Python 用 pyarmor 9.x，JavaScript 用 javascript-obfuscator（light/balanced/high 三档）。一次调用同时处理两种语言，某类文件不存在则自动跳过；两类都没有则终止。当用户要求“混淆某个目录的代码 / 用 pyarmor 混淆 py / 用 javascript-obfuscator 混淆 js / 批量加密 py 或 js 文件”时使用本技能。
agent_created: true
---

# 目录混淆（Python + JavaScript）

## Overview

把一个目录里的 Python 和/或 JavaScript 源码批量混淆，并保留一份结构完整、可直接运行的输出副本。源目录不会被修改（只会在其中新建输出目录）。

- **Python**：用 pyarmor 9.x（`pyarmor>=9,<10`），启动时校验主版本，旧版直接报错。大文件先拆分再混淆。
- **JavaScript**：用 javascript-obfuscator（支持 `.js`/`.mjs`/`.cjs`），默认 balanced 档，可切 light/high。

两种语言在同一次运行里各自处理：**某类文件不存在就完全跳过该工具链**（不会要求安装用不到的 CLI，也不会写出用不到的运行时/依赖文件）。只有两类文件都没有时才终止。

## Workflow

1. 确认用户给出的目标目录路径。若路径含空格，务必在命令中用引号包裹。
2. 运行核心脚本（见下方“运行方式”）。
3. 检查退出码与输出：
   - 退出码 0 且输出含 `混淆完成`，汇报输出目录路径及各类文件数量。
   - 若 stderr 出现“未在目录中找到 Python 或 JavaScript 文件”，说明已按规则终止流程，如实告知用户，不要创建任何产物。
   - 若提示输出目录已存在，先询问用户是否覆盖；确认后加 `--force` 重跑，或让用户自行删除。
   - 若提示找不到某个 CLI，按报错里的安装命令装好后重试。
4. 如用户关心运行效果：对 JS 可用 `node --check <文件>` 或 `node <入口>` 做冒烟验证；对 Python 可导入模块或执行入口脚本。

## 运行方式

核心脚本：`scripts/obfuscate_dir.py`

```bash
python "<skill目录>/scripts/obfuscate_dir.py" "目标目录"
```

默认输出目录为 `指定目录/指定目录_混淆`。要输出到别处，用 `--output`（相对路径基于当前工作目录解析）：

```bash
python "<skill目录>/scripts/obfuscate_dir.py" "目标目录" --output "自定义/输出路径"
```

依赖安装（按需，只装有对应源码时的那一个即可）：

```bash
# Python -> pyarmor 9.x（常见镜像没有，需官方源）
python -m pip install -i https://pypi.org/simple "pyarmor>=9,<10"

# JavaScript -> javascript-obfuscator（Node.js 环境）
npm install -g javascript-obfuscator
```

常用参数：

| 参数 | 含义 |
| --- | --- |
| `--suffix _混淆` | 输出目录后缀，默认拼成 `指定目录/指定目录_混淆` |
| `-o, --output <path>` | 显式指定输出目录；默认 `指定目录/指定目录_混淆`。不能是目标目录或其父目录 |
| `--js-preset {light,balanced,high}` | JS 混淆强度，默认 `balanced` |
| `--js-target <env>` | JS 运行环境：`node`（默认）、`browser`、`browser-no-eval`、`service-worker` |
| `--js-obfuscator <path>` | 显式指定 javascript-obfuscator 可执行文件 |
| `--size-kib 30` | 超过该大小的 .py 先拆分，默认 30 |
| `--max-objects 150` | .py 代码对象过多也拆分（pyarmor 试用版必需） |
| `--no-code-cap` | .py 只按文件大小拆分，关闭代码对象预算 |
| `--pyarmor <path>` | 显式指定 pyarmor 可执行文件 |
| `--force` | 覆盖已存在的输出目录 |

## 行为约定

- 递归收集 `*.py` 与 `*.js`/`*.mjs`/`*.cjs`，自动跳过 `__pycache__`、`venv`、`.venv`、`.git`、`node_modules` 等无关目录。源目录内既往的混淆产物（带 `.obfuscator-output` 标记或 `pyarmor_runtime_*` 目录）也会跳过，不会二次混淆。
- 默认复制整棵目录树到 `指定目录/指定目录_混淆`；用 `--output` 可改到任意目录（相对路径基于当前工作目录）。出于安全，输出目录不能是目标目录本身或其父目录。非源码资源（json、txt、图片等）一并保留。
- 单个 .py 超过 30KB 时，按完整的顶层语法块（函数、类、顶层语句）拆成 `原文件名_1.py`、`原文件名_2.py` …；原文件变为聚合入口，按序导入各分片，并保留模块 docstring、`__future__` 导入、`__all__` 与 `if __name__ == "__main__":` 块，尽量不改变调用方式。
- pyarmor 试用版还会拒绝代码对象过多的文件，因此默认同时限制每片约 150 个代码对象。持有正式授权可用 `--no-code-cap` 关闭该限制。
- Python 产物：输出目录所有 .py 均为 pyarmor 产物，并附带 `pyarmor_runtime_*` 运行时包；有 .py 时会在输出目录确保 `requirements.txt` 含 `pyarmor>=9,<10`。
- **运行时归位**：混淆完成后，若输出目录存在 `scripts/` 子目录，会把根目录的 `pyarmor_runtime_*` 移动到 `scripts/` 下（入口脚本在 scripts/ 时 `sys.path[0]` 即该目录，可就近加载运行时）；没有 scripts/ 则保持原样放在根目录。import 校验在归位后执行，仍可正确识别运行时包。
- **import 自愈**：混淆完成后自动校验每个 pyarmor 产物的 `from pyarmor_runtime_* import __pyarmor__`，与实际生成的运行时包比对；包名错误则改写、缺失则在 `__pyarmor__(...)` 调用前补上，避免运行期 `ModuleNotFoundError`/`NameError`。全程自动，无需额外命令。
- JavaScript 产物：输出目录中所有 .js/.mjs/.cjs 均被替换成 javascript-obfuscator 产物，不改动文件名和相对路径。JS 混淆产物是纯 JS，无需额外运行时依赖。
- JS 三档强度：`light`（仅字符串数组+改名，体积/性能影响最小）、`balanced`（字符串数组 + 控制流平坦化 + 死代码注入 + 自防御，推荐）、`high`（rc4 编码 + 全量控制流 + 字符串拆分 + 对象键变换，逆向难度最高但体积/性能开销大）。三档均**不开启** `renameGlobals`/`renameProperties`，避免破坏入口与属性访问。
- 每次成功运行都会在输出目录写入隐藏标记 `.obfuscator-output`，用于识别既往产物、防止重跑时二次混淆。

## Resources

### scripts/
- `obfuscate_dir.py`：完整流程脚本（扫描 → 复制 → 拆分 → 双工具链混淆 → 校验 → 覆盖 → 汇总）。直接执行即可，无需预先阅读。

### references/
- `pyarmor-notes.md`：pyarmor 安装源、CLI 路径、版本校验与试用版限制。仅在排查 Python 侧问题时读取。
- `javascript-obfuscator-notes.md`：JS CLI 查找、三档预设选项、target 取值与性能注意事项。仅在排查 JavaScript 侧问题时读取。
