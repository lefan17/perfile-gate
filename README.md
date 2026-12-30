# perfile-gate

per-file 覆盖率门禁：读 coverage.py 的 JSON 产物，逐文件判定覆盖率下限。零第三方依赖（纯标准库），支持机器可读输出。

> 本节应用场景
> CI 里已经有了 `--cov-fail-under`，但单个模块整体掉到 0% 而仓库总量仍达标——仓库级门槛看不见这种单点失守。本工具补的就是这一层。

## 为什么需要它

coverage.py 的 `fail_under` 只有全局一个。`CoverageConfig` 里能查到的只有 `['fail_under']`，没有 per-file 的 `fail_under`：

    >>> [a for a in dir(CoverageConfig()) if 'fail' in a.lower()]
    ['fail_under']

后果：

- 一个模块整体掉到 0%，只要仓库总量还高于门槛，CI 就是绿的；
- 反过来，把某个大模块从 90% 拉到 98%，也能把另一个模块的崩塌补回来。

所以本工具不重跑测试，只读 `coverage json` / `pytest --cov-report=json` 已经产出的 JSON，口径与那次运行逐字一致（不会出现「全局看 56%、per-file 看 86%」两套数字打架）。

## 四条刻意的设计

1. **配置缺失 = 退出 2，不是静默通过。** 三个字段（`fail_under` / `min_statements` / `exclude`）都必填；不排除任何文件也要显式写 `exclude = []`。一个「配置写错了就当通过」的门禁比没有门禁更危险——它会让人以为有保护。
2. **`exclude` 里每条路径都会验证真实存在。** 写错的排除等于没写，但它看起来写了——这是最坏的假安全感。
3. **失败输出按百分比升序**，最烂的排第一，并带上缺失行号区间，让人能立刻跳过去看。
4. **参与判定的文件数为 0 = 退出 2，不是静默通过。** 产物结构不合法（缺 `summary`、缺 `num_statements` / `percent_covered`）同样 fail-closed 到退出码 2。

## 安装

    pip install -e .                # 本地开发（PyPI 暂未发布）
    pip install git+https://github.com/lefan17/perfile-gate.git   # 直接从 GitHub 安装

零第三方依赖，Python ≥ 3.11（用到标准库 `tomllib`）。

## 用法

    # 先生成覆盖率 JSON（已有 --cov-report=json 的话跳过）
    pytest -m api --cov=. --cov-report=json:.coverage.json

    # 文本输出
    python -m perfile_gate --report .coverage.json --pyproject pyproject.toml

    # 机器可读（CI / AI coding agents）
    python -m perfile_gate --json

    # 直接当命令行入口（pip install 后）
    perfile-gate --report .coverage.json

## 配置

配置住在 `pyproject.toml` 的自定义表里（coverage 不读它，只有本工具读）：

    [tool.coverage.perfile]
    fail_under = 55          # 每个入选文件的百分比下限（棘轮，不是目标）
    min_statements = 20      # 语句数低于此的文件不参与
    exclude = [
      "testcases/",          # 结尾带 / = 前缀，排除整个目录
      "mes_web/",            # 该口径下恒为 0%（只被别的测试层走到）
    ]

三个字段都必填；不排除任何文件也要显式写 `exclude = []`。`exclude` 支持两种形式：结尾带 `/` 的按目录前缀匹配，否则按精确文件匹配。

## 退出码

| 码 | 含义 |
|---|---|
| 0 | 所有参与判定的文件都不低于 `fail_under` |
| 1 | 有文件低于门槛 |
| 2 | 配置 / 产物错误（配置表或字段缺失、exclude 路径不存在、JSON 不合法、产物缺失、产物结构不合法、参与判定文件数为 0） |

与 `scripts/check_coverage.py` 的差异：原脚本把「配置错误」和「不达标」都返回 1；本工具把配置错误单独拆成 2，CI 可以据此区分「去修配置」还是「去补测试」。0 / 非 0 的通过与否结论与原脚本一致（见下方实测）。

## JSON 输出

`--json` 时 stdout 输出一个固定 schema 的对象（配置错误时也输出，`config_error` 非空）：

```json
{
  "tool": "perfile-gate",
  "version": "0.1.0",
  "ok": false,
  "exit_code": 1,
  "config_error": null,
  "thresholds": {"fail_under": 55.0, "min_statements": 20, "exclude": ["testcases/"]},
  "considered": 42,
  "failures": [
    {"path": "mes_web/app.py", "percent": 41.2, "statements": 147, "missing": "10-20, 30"}
  ]
}
```

## 与现有工具的关系

- coverage.py：只有全局 `fail_under`，本工具补 per-file 层；
- 测试结果门禁（如 ai-quality-gate、PyGate）：读的是测试报告，本工具读的是覆盖率产物，可叠加；
- 本工具的来源是 fullstack-test-framework 的 `scripts/check_coverage.py`，抽离时去掉了业务耦合。

## 开发与测试

    python -m pytest tests -q

## 实测证据

2026-12-30，Windows，Python 3.12.10，coverage 7.16.2，pytest 9.1.1。

1. **单元测试**：`python -m pytest tests -q` → `22 passed in 0.57s`。
2. **真实项目产物对比**：在 fullstack-test-framework 上用 CI 同口径命令（`pytest -m api -n 4 --dist loadfile --cov=. --cov-report=json`）跑出 `132 passed, 1 warning in 38.21s`，总覆盖率 59.48%（3880 语句 / 1572 未覆盖）。同一份 coverage.json 上：

       原脚本: [coverage-perfile] 门槛 55%（分支口径）· 参与 22 个文件（语句数 ≥ 20）· 排除 7 项 → 通过，exit=0
       新工具: [perfile-gate] 门槛 55% · 参与 22 个文件（语句数 ≥ 20）· 排除 7 项 → 通过，exit=0

3. **失败口径对比**（合成产物：`apis/a.py` 100 语句、40.0%、缺失行 1-3、10）：两个工具都判 `未通过：1 个文件低于 55%`，行号摘要同为 `1-3, 10`，`exit=1`。
4. **已实测的 API 事实**：`[a for a in dir(CoverageConfig()) if 'fail' in a.lower()]` → `['fail_under']`（coverage 7.16.2）。

## 在 CI 中使用

```yaml
- name: coverage (global)
  run: pytest -m api --cov=. --cov-report=json:.coverage.json --cov-fail-under=58
- name: coverage (per-file)
  run: python -m perfile_gate --report .coverage.json --json
```

## License

MIT
