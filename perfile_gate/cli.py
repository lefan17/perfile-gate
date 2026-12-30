"""perfile-gate：per-file 覆盖率门禁，读 coverage.py 的 JSON 产物。

coverage.py 的 ``fail_under`` 只有全局一个：一个模块整体掉到 0%，只要仓库总量
还高于门槛，CI 就是绿的；反过来，把某个大模块从 90% 拉到 98%，也能把另一个
模块的崩塌补回来。本工具不重跑测试，只读 ``coverage json`` /
``pytest --cov-report=json`` 已经产出的 JSON，口径与那次运行逐字一致。

设计来源：fullstack-test-framework 的 ``scripts/check_coverage.py``，抽离成
与业务无关、零第三方依赖的独立 CLI。
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

__version__ = "0.1.0"

DEFAULT_REPORT = ".coverage.json"
DEFAULT_PYPROJECT = "pyproject.toml"

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_CONFIG = 2


class ConfigError(RuntimeError):
    """配置或产物本身有问题 —— 与「覆盖率不达标」是两种性质的失败。"""


@dataclass(frozen=True)
class PerfileConfig:
    fail_under: float
    min_statements: int
    exclude: tuple[str, ...]


@dataclass(frozen=True)
class Failure:
    path: str
    percent: float
    statements: int
    missing: str


@dataclass(frozen=True)
class GateReport:
    ok: bool
    exit_code: int
    config_error: str | None
    fail_under: float | None
    min_statements: int | None
    exclude: tuple[str, ...]
    considered: int
    failures: tuple[Failure, ...]


def _norm(path: str | Path) -> str:
    """把路径统一成 ``a/b/c.py`` 形式。

    coverage JSON 在 Windows 上写的是反斜杠，配置里人写的是正斜杠。不归一化
    就会出现「配置里排除了这个文件，但比对时字符串不相等」的静默失效。
    """
    return str(path).replace("\\", "/").lstrip("./")


def _force_utf8_stdio() -> None:
    """让输出在所有平台上都是 UTF-8。

    输出里有中文文件名与 ``✗``/``→`` 一类符号，Windows 控制台默认 GBK 会直接
    ``UnicodeEncodeError`` —— 检查还没开始判定就先崩了。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (ValueError, OSError):  # 已被重定向成不可重配置的对象
                pass


def _as_float(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ConfigError(f"[tool.coverage.perfile] {field_name} 必须是数字")
    return float(value)


def _as_int(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"[tool.coverage.perfile] {field_name} 必须是整数")
    return int(value)


def load_config(pyproject: Path) -> PerfileConfig:
    """读出 ``[tool.coverage.perfile]``，缺任何字段都算配置错误。"""
    if not pyproject.is_file():
        raise ConfigError(f"找不到 {pyproject}")
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{pyproject} 不是合法 TOML：{exc}") from exc
    tool = data.get("tool")
    coverage = tool.get("coverage") if isinstance(tool, dict) else None
    table = coverage.get("perfile") if isinstance(coverage, dict) else None
    if not isinstance(table, dict):
        raise ConfigError(
            f"{pyproject} 里没有 [tool.coverage.perfile] 表。"
            "这个门禁没有配置就不该当作通过 —— 请补上 fail_under / min_statements / exclude。"
        )

    try:
        fail_under = _as_float(table["fail_under"], "fail_under")
    except KeyError as exc:
        raise ConfigError("[tool.coverage.perfile] 缺 fail_under") from exc
    try:
        min_statements = _as_int(table["min_statements"], "min_statements")
    except KeyError as exc:
        raise ConfigError("[tool.coverage.perfile] 缺 min_statements") from exc

    try:
        raw_exclude = table["exclude"]
    except KeyError as exc:
        raise ConfigError(
            "[tool.coverage.perfile] 缺 exclude（不排除任何文件也要显式写 exclude = []）"
        ) from exc
    if not isinstance(raw_exclude, list) or not all(isinstance(x, str) for x in raw_exclude):
        raise ConfigError("[tool.coverage.perfile] exclude 必须是字符串数组")

    return PerfileConfig(
        fail_under=fail_under,
        min_statements=min_statements,
        exclude=tuple(_norm(x) for x in raw_exclude),
    )


def verify_excludes(config: PerfileConfig, root: Path) -> list[str]:
    """确认每个排除项在仓库里真实存在，返回不存在的那几个。

    写错的排除项不会报错（它只是匹配不到任何文件），于是门禁会带着一条
    「以为排除了、其实没排除」的配置长期运行 —— 这正是最坏的假安全感。
    """
    missing: list[str] = []
    for entry in config.exclude:
        target = root / entry
        # 结尾带 / 的当作目录前缀；否则当作精确文件
        exists = target.is_dir() if entry.endswith("/") else target.is_file()
        if not exists:
            missing.append(entry)
    return missing


def is_excluded(rel_path: str, excludes: tuple[str, ...]) -> bool:
    """前缀（结尾带 /）或精确路径匹配。"""
    for entry in excludes:
        if entry.endswith("/"):
            if rel_path.startswith(entry):
                return True
        elif rel_path == entry:
            return True
    return False


def load_report(report: Path) -> dict:
    if not report.is_file():
        raise ConfigError(
            f"找不到覆盖率产物 {report}。"
            f"生成方式：pytest ... --cov-report=json:{report.name}"
        )
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{report} 不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        raise ConfigError(f"{report} 里没有 files 字段，可能不是 coverage json 的产物")
    return data


def summarize_lines(missing: list[int], limit: int = 4) -> str:
    """把缺失行号压成 ``10-188, 190`` 这种短串，最多列 limit 段。"""
    if not missing:
        return "—"
    nums = sorted(int(n) for n in missing)
    spans: list[tuple[int, int]] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        spans.append((start, prev))
        start = prev = n
    spans.append((start, prev))

    parts = [f"{a}" if a == b else f"{a}-{b}" for a, b in spans[:limit]]
    if len(spans) > limit:
        parts.append(f"…共 {len(spans)} 段")
    return ", ".join(parts)


def collect(data: dict, config: PerfileConfig) -> tuple[list[Failure], int]:
    """返回 (低于门槛的文件, 参与判定的文件数)。

    产物结构不合法一律抛 ConfigError（fail-closed）：缺 summary、缺
    num_statements / percent_covered 的条目不能被静默跳过 —— 那会让一份
    坏产物看起来像「全部通过」。
    """
    failures: list[Failure] = []
    considered = 0
    files = data.get("files")
    if not isinstance(files, dict):
        raise ConfigError("coverage JSON 的 files 字段不是对象")

    for raw_path, info in files.items():
        rel = _norm(raw_path)
        if is_excluded(rel, config.exclude):
            continue
        if not isinstance(info, dict):
            raise ConfigError(f"coverage JSON 里 {rel} 的条目不是对象")

        summary = info.get("summary")
        if not isinstance(summary, dict):
            raise ConfigError(f"coverage JSON 里 {rel} 缺 summary 字段")
        if "num_statements" not in summary or "percent_covered" not in summary:
            raise ConfigError(
                f"coverage JSON 里 {rel} 的 summary 缺 num_statements 或 percent_covered"
            )
        stmts_raw = summary["num_statements"]
        pct_raw = summary["percent_covered"]
        if isinstance(stmts_raw, bool) or not isinstance(stmts_raw, (int, float)):
            raise ConfigError(f"coverage JSON 里 {rel} 的 num_statements 不是数字")
        if isinstance(pct_raw, bool) or not isinstance(pct_raw, (int, float)):
            raise ConfigError(f"coverage JSON 里 {rel} 的 percent_covered 不是数字")

        stmts = int(stmts_raw)
        if stmts < config.min_statements:
            continue

        considered += 1
        pct = float(pct_raw)
        if pct < config.fail_under:
            # 注意：summary["missing_lines"] 是数量，不是行号列表 ——
            # 行号列表在文件对象的顶层（files[path]["missing_lines"]）。
            missing_lines = info.get("missing_lines") or []
            if not isinstance(missing_lines, list):
                missing_lines = []
            failures.append(Failure(rel, pct, stmts, summarize_lines(missing_lines)))

    failures.sort(key=lambda f: (f.percent, f.path))
    return failures, considered


def _config_error(exc: ConfigError, config: PerfileConfig | None = None) -> GateReport:
    return GateReport(
        ok=False,
        exit_code=EXIT_CONFIG,
        config_error=str(exc),
        fail_under=config.fail_under if config else None,
        min_statements=config.min_statements if config else None,
        exclude=config.exclude if config else (),
        considered=0,
        failures=(),
    )


def evaluate(report_path: Path, pyproject_path: Path, root: Path | None = None) -> GateReport:
    """读配置与产物，产出一次完整判定。任何配置问题都 fail-closed 到退出码 2。"""
    if root is None:
        root = pyproject_path.resolve().parent
    try:
        config = load_config(pyproject_path)
    except ConfigError as exc:
        return _config_error(exc)

    missing_excludes = verify_excludes(config, root)
    if missing_excludes:
        detail = "; ".join(missing_excludes)
        return _config_error(
            ConfigError(
                f"这些 exclude 路径在仓库里不存在：{detail}。"
                "写错的排除等于没写，但它看起来写了 —— 请修正路径或删掉该行。"
            ),
            config,
        )

    try:
        data = load_report(report_path)
    except ConfigError as exc:
        return _config_error(exc, config)

    try:
        failures, considered = collect(data, config)
    except ConfigError as exc:
        return _config_error(exc, config)

    if considered == 0:
        return _config_error(
            ConfigError(
                "没有任何文件参与判定（considered=0）：检查 coverage.json 的 files、"
                "exclude 配置与 min_statements 是否把所有文件都排除了"
            ),
            config,
        )

    ok = not failures
    return GateReport(
        ok=ok,
        exit_code=EXIT_PASS if ok else EXIT_FAIL,
        config_error=None,
        fail_under=config.fail_under,
        min_statements=config.min_statements,
        exclude=config.exclude,
        considered=considered,
        failures=tuple(failures),
    )


def render_text(report: GateReport) -> str:
    if report.config_error:
        return f"[perfile-gate] 配置错误：{report.config_error}"
    lines = [
        f"[perfile-gate] 门槛 {report.fail_under:g}% · 参与 {report.considered} 个文件"
        f"（语句数 ≥ {report.min_statements}）· 排除 {len(report.exclude)} 项"
    ]
    if report.ok:
        lines.append(f"[perfile-gate] 通过：所有参与判定的文件都不低于 {report.fail_under:g}%")
        return "\n".join(lines)
    lines.append(f"[perfile-gate] 未通过：{len(report.failures)} 个文件低于 {report.fail_under:g}%")
    width = max(len(f.path) for f in report.failures)
    for f in report.failures:
        lines.append(f"  ✗ {f.path:<{width}}  {f.percent:5.1f}%  （{f.statements} 语句；缺失 {f.missing}）")
    return "\n".join(lines)


def to_dict(report: GateReport) -> dict:
    """机器可读输出（给 CI / AI coding agents 用）。"""
    return {
        "tool": "perfile-gate",
        "version": __version__,
        "ok": report.ok,
        "exit_code": report.exit_code,
        "config_error": report.config_error,
        "thresholds": {
            "fail_under": report.fail_under,
            "min_statements": report.min_statements,
            "exclude": list(report.exclude),
        },
        "considered": report.considered,
        "failures": [
            {
                "path": f.path,
                "percent": f.percent,
                "statements": f.statements,
                "missing": f.missing,
            }
            for f in report.failures
        ],
    }


def main(argv: list[str] | None = None) -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(
        prog="perfile-gate",
        description="per-file 覆盖率门禁：读 coverage.py 的 JSON 产物判定每个文件",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path(DEFAULT_REPORT),
        help=f"coverage json 产物（默认 {DEFAULT_REPORT}）",
    )
    parser.add_argument(
        "--pyproject",
        type=Path,
        default=Path(DEFAULT_PYPROJECT),
        help=f"配置来源（默认 {DEFAULT_PYPROJECT}）",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="仓库根（校验 exclude 路径是否存在；默认取 pyproject 所在目录）",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--version", action="version", version=f"perfile-gate {__version__}")
    args = parser.parse_args(argv)

    report = evaluate(args.report, args.pyproject, args.root)
    if args.json:
        print(json.dumps(to_dict(report), ensure_ascii=False, indent=2))
    else:
        print(render_text(report))
    return report.exit_code
