---
name: python-obfuscator
description: 递归混淆指定目录中的 Python 文件（使用 pyarmor），输出到 指定目录/指定目录_混淆。当目录中没有 .py 文件时终止；超过 30KB 或代码对象过多的文件先拆分成 原名_n.py 再混淆。当用户要求“混淆某个目录的 Python 代码 / 用 pyarmor 混淆 / 批量加密 py 文件”时使用本技能。
agent_created: true
---

# Python 目录混淆

## Overview

把一个目录里的 Python 源码批量用 pyarmor 混淆，并保留一份结构完整、可直接运行的输出副本。源目录不会被修改（只会在其中新建输出目录）。

仅支持 pyarmor 9.x（`pyarmor>=9,<10`）；脚本启动时会校验 CLI 主版本号，旧版会直接报错并给出安装命令。

## Workflow

1. 确认用户给出的目标目录路径。若路径含空格，务必在命令中用引号包裹。
2. 运行核心脚本（见下方“运行方式”）。
3. 检查退出码与输出：
   - 退出码 0 且输出含 `混淆完成`，汇报输出目录路径。
   - 若 stderr 出现“未在目录中找到 Python 文件”，说明已按规则终止流程，如实告知用户，不要创建任何产物。
   - 若提示输出目录已存在，先询问用户是否覆盖；确认后加 `--force` 重跑，或让用户自行删除。
4. 如用户关心运行效果，可从输出目录导入模块或在输出目录执行脚本做一次冒烟验证。

## 运行方式

核心脚本：`scripts/obfuscate_dir.py`

```bash
python "<skill目录>/scripts/obfuscate_dir.py" "目标目录"
```

默认输出目录为 `指定目录/指定目录_混淆`。要输出到别处，用 `--output`（相对路径基于当前工作目录解析）：

```bash
python "<skill目录>/scripts/obfuscate_dir.py" "目标目录" --output "自定义/输出路径"
```

若尚未安装 pyarmor 9.x，请先执行：

```bash
python -m pip install -i https://pypi.org/simple "pyarmor>=9,<10"
```

常用参数：

| 参数 | 含义 |
| --- | --- |
| `--suffix _混淆` | 输出目录后缀，默认拼成 `指定目录/指定目录_混淆` |
| `-o, --output <path>` | 显式指定输出目录；默认 `指定目录/指定目录_混淆`。不能是目标目录或其父目录 |
| `--size-kib 30` | 超过该大小的 .py 先拆分，默认 30 |
| `--max-objects 150` | 代码对象过多也拆分（pyarmor 试用版必需） |
| `--no-code-cap` | 只按文件大小拆分，关闭代码对象预算 |
| `--force` | 覆盖已存在的输出目录 |
| `--pyarmor <path>` | 显式指定 pyarmor 可执行文件 |

## 行为约定

- 递归收集所有 `*.py`，自动跳过 `__pycache__`、`venv`、`.venv`、`.git`、`node_modules` 等无关目录；源目录内既往的混淆产物（含 `pyarmor_runtime_*` 的目录）也会跳过，不会二次混淆。
- 默认复制整棵目录树到 `指定目录/指定目录_混淆`；用 `--output` 可改到任意目录（相对路径基于当前工作目录）。出于安全，输出目录不能是目标目录本身或其父目录。非 .py 资源（json、txt、配置等）一并保留。
- 单个源文件超过 30KB 时，按完整的顶层语法块（函数、类、顶层语句）拆成 `原文件名_1.py`、`原文件名_2.py` …；原文件变为聚合入口，按序导入各分片，并保留模块 docstring、`__future__` 导入、`__all__` 与 `if __name__ == "__main__":` 块，尽量不改变调用方式。
- pyarmor 试用版还会拒绝代码对象过多的文件，因此默认同时限制每片约 150 个代码对象。持有正式授权可用 `--no-code-cap` 关闭该限制。
- 输出目录中所有 .py 均为 pyarmor 产物，并附带 `pyarmor_runtime_*` 运行时包；脚本会校验没有明文 .py 残留。
- 混淆完成后，会在输出目录（不是源目录）确保 `requirements.txt` 存在且包含 `pyarmor>=9,<10`；文件不存在则创建，已存在则追加或规范化该行。

## Resources

### scripts/
- `obfuscate_dir.py`：完整流程脚本（扫描 → 复制 → 拆分 → 混淆 → 校验 → 汇总）。直接执行即可，无需预先阅读。

### references/
- `pyarmor-notes.md`：pyarmor 安装源、CLI 路径与各版本授权限制说明。仅在排查安装/授权问题时读取。
