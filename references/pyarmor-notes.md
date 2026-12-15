# pyarmor 环境备注

## 安装

常见镜像（如清华源）没有 pyarmor，需要从官方 PyPI 安装。本技能仅支持 9.x，必须显式锁定主版本：

```bash
python -m pip install -i https://pypi.org/simple "pyarmor>=9,<10"
```

混淆脚本会在输出目录的 `requirements.txt` 中写入同一版本约束（`pyarmor>=9,<10`，不存在则创建），不会修改源目录。

## CLI 路径

 pip 安装后 `pyarmor.exe` 位于 Python 的 `Scripts/` 目录，该目录不一定在 PATH 中。
 `scripts/obfuscate_dir.py` 的 `find_pyarmor()` 会按以下顺序查找：

1. PATH 中的 `pyarmor`
2. `sys.executable` 同级的 `Scripts/pyarmor.exe` / `Scripts/pyarmor`
3. `sys.executable` 同级的 `bin/pyarmor`

若仍找不到，用 `--pyarmor <绝对路径>` 显式传入。

找到 CLI 后，`check_pyarmor_version()` 会执行 `pyarmor --version` 并校验主版本号为 9；检测到 8.x/10.x 等非 9.x 版本会立即报错，不会进入混淆流程。

## 试用版限制（实测 pyarmor 9.3.1 trial）

- 源码字节数过大（约 32KB 以上）会报 `ERROR out of license`。
- 代码对象数量过多也会失败：200 个函数可通过，210 个即失败；因此默认每片限制 150 个代码对象。
- `--mix-str` 等高级功能不可用；本技能不启用这些选项。
- 输出结构：`pyarmor gen -r -O OUT STAGE` 会把镜像目录写到 `OUT/STAGE名/`，运行时包 `pyarmor_runtime_*/` 则位于 `OUT/` 根目录。两者都必须复制到最终输出目录，否则导入时会报 `ModuleNotFoundError: No module named 'pyarmor_runtime_000000'`。

## runtime import 自愈

每个 pyarmor 产物顶部都有 `from pyarmor_runtime_<id> import __pyarmor__`，其中 `<id>` 必须与随产物分发的 `pyarmor_runtime_*/` 目录名一致。文件被移动、拆分或从多次混淆结果合并时，这一行可能指向不存在的运行时，导致 `ModuleNotFoundError`。

`verify_pyarmor_imports()` 在每次混淆完成后自动校验并修复：

- 包名错误 → 改写为实际分发的运行时包名；
- import 缺失 → 在首个 `__pyarmor__(...)` 调用前补上；
- 全部正确 → 不动文件。

对已有的旧产物可单独运行，不重新混淆：

```bash
python scripts/obfuscate_dir.py --verify-dir "已混淆的目录"
```

该命令会对目录内所有含 `__pyarmor__(...)` 调用的产品逐一校验，并打印检查数/修复数。

## 版本兼容

脚本只依赖 pyarmor 9.x 的 `gen -r -O` 命令。pyarmor 7/8 使用 `obfuscate` 子命令，且会被启动时的版本校验直接拒绝；请先按上面的命令安装 9.x，不要降级。pyarmor 10.x 目前同样未验证，会被校验拒绝。
