# javascript-obfuscator 环境备注

## 安装与 CLI 查找

需要 Node.js（16+）环境。全局安装：

```bash
npm install -g javascript-obfuscator
```

`scripts/obfuscate_dir.py` 的 `find_js_obfuscator()` 按以下顺序查找：

1. 显式 `--js-obfuscator <path>`
2. PATH 中的 `javascript-obfuscator`
3. `sys.executable` 同级的 `javascript-obfuscator` / `javascript-obfuscator.cmd`（Windows 全局 npm 常在此处）
4. 同级 `node_modules/.bin/` 下的可执行文件

找到后会执行 `--version` 确认 CLI 可用（如 `5.12.0_2026-...`）。本技能不强锁主版本，只要 CLI 能正常响应即可。

## 调用方式

脚本用**目录模式**处理，命令形如：

```bash
javascript-obfuscator <stage目录> --output <临时目录> --config <预设JSON>
```

行为要点（实测 5.12.0）：

- 递归处理 `.js`/`.mjs`/`.cjs`，在 `--output` 下保留相对路径与文件名。
- **不会**复制非 JS 资源（txt/json/图片等）——这正是脚本先复制整棵树、再只 overlay JS 产物的原因。
- 校验阶段会逐个确认每个源文件都有对应产物，缺失即报错。

## 三档预设

预设以 JSON 配置写入临时文件，通过 `--config` 传给 CLI。定义在同目录脚本的 `JS_PRESETS`。所有档位都**不开启** `renameGlobals` / `renameProperties`（后者官方标注 UNSAFE，会改属性名、破坏代码）。

| 选项 | light | balanced | high |
| --- | --- | --- | --- |
| stringArray | ✓ | ✓ | ✓ |
| stringArrayEncoding | 无 | base64 | rc4 |
| controlFlowFlattening | ✗ | ✓(0.5) | ✓(1.0) |
| deadCodeInjection | ✗ | ✓(0.3) | ✓(0.7) |
| selfDefending | ✗ | ✓ | ✓ |
| splitStrings | ✗ | ✗ | ✓(10) |
| transformObjectKeys | ✗ | ✗ | ✓ |
| debugProtection | ✗ | ✗ | ✓ |

体积实测（极简示例源码 ~120B）：light ≈ 1.1KB，balanced ≈ 4.5KB，high ≈ 36KB。high 档体积与运行开销显著，前端加载敏感场景慎用。

## target 取值

由 `--js-target` 指定，写进配置的 `target` 字段：

- `node`（默认）：服务端 / Node 脚本场景。
- `browser`：浏览器前端。
- `browser-no-eval`：禁用 eval 的浏览器环境（如 CSP 严格场景）。
- `service-worker`：Service Worker。

注意：默认 target 是 `node`。混淆浏览器前端代码时记得显式传 `--js-target browser`。`selfDefending` 在浏览器开启 DevTools 时可能导致卡顿/冻结（这是该选项的已知行为），如不需要可用 light 档关闭它。

## 可重复性

内置预设未设置固定 `seed`，每次混淆结果不同（标识符与字符串数组顺序随机）。这本身增强保护；若需可复现构建，可在自定义配置里加 `seed`。本技能当前不暴露 seed 参数。
