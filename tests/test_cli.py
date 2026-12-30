"""perfile_gate.cli 的单元测试：判定、配置校验、退出码、JSON 输出。

期望值一律用字面量（0/1/2），不从被测实现导入常量，避免常量与实现同步改错时
测试仍然通过。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from perfile_gate.cli import main, summarize_lines

PKG_ROOT = Path(__file__).resolve().parent.parent


def _coverage_json(files: dict[str, tuple[int, float, list[int]]]) -> dict:
    return {
        "files": {
            path: {
                "summary": {"num_statements": stmts, "percent_covered": pct},
                "missing_lines": missing,
            }
            for path, (stmts, pct, missing) in files.items()
        }
    }


def _write_report(repo: Path, files: dict[str, tuple[int, float, list[int]]]) -> Path:
    report = repo / ".coverage.json"
    report.write_text(json.dumps(_coverage_json(files)), encoding="utf-8")
    return report


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "testcases").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[tool.coverage.perfile]\n'
        "fail_under = 55\n"
        "min_statements = 20\n"
        'exclude = ["testcases/"]\n',
        encoding="utf-8",
    )
    return tmp_path


def _run(repo: Path, *extra: str) -> int:
    return main(
        [
            "--report",
            str(repo / ".coverage.json"),
            "--pyproject",
            str(repo / "pyproject.toml"),
            *extra,
        ]
    )


def test_pass_when_all_files_above_threshold(repo: Path) -> None:
    _write_report(repo, {"a.py": (100, 90.0, []), "b.py": (50, 60.0, [])})
    assert _run(repo) == 0


def test_pass_at_exact_boundaries(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # percent == fail_under(55) 与 num_statements == min_statements(20) 都属于「入选且通过」
    _write_report(
        repo,
        {
            "boundary_pct.py": (100, 55.0, []),
            "boundary_stmts.py": (20, 60.0, []),
            "below_stmts.py": (19, 0.0, [1]),
        },
    )
    assert _run(repo) == 0
    out = capsys.readouterr().out
    assert "参与 2 个文件" in out
    assert "below_stmts.py" not in out


def test_fail_just_below_threshold(repo: Path) -> None:
    _write_report(repo, {"a.py": (100, 54.99, [7])})
    assert _run(repo) == 1


def test_fail_lists_files_below_threshold_sorted(repo: Path) -> None:
    _write_report(repo, {"a.py": (100, 50.0, [7]), "b.py": (80, 30.0, [1, 2, 3, 10])})
    assert _run(repo) == 1


def test_small_file_skipped(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_report(repo, {"tiny.py": (5, 0.0, [1]), "big.py": (100, 90.0, [])})
    assert _run(repo) == 0
    out = capsys.readouterr().out
    assert "参与 1 个文件" in out
    assert "tiny.py" not in out


def test_exclude_prefix_and_exact_file(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "exact.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text(
        '[tool.coverage.perfile]\n'
        "fail_under = 55\n"
        "min_statements = 20\n"
        'exclude = ["testcases/", "exact.py"]\n',
        encoding="utf-8",
    )
    _write_report(
        repo,
        {
            "testcases/test_a.py": (100, 0.0, [1]),
            "exact.py": (100, 0.0, [1]),
            "keep.py": (100, 80.0, []),
        },
    )
    assert _run(repo) == 0
    out = capsys.readouterr().out
    assert "参与 1 个文件" in out
    assert "排除 2 项" in out


def test_missing_config_table_exit_2(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.coverage]\n", encoding="utf-8")
    report = tmp_path / ".coverage.json"
    report.write_text(json.dumps(_coverage_json({})), encoding="utf-8")
    assert _run(tmp_path) == 2


def test_missing_fail_under_exit_2(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.coverage.perfile]\nmin_statements = 20\nexclude = []\n", encoding="utf-8"
    )
    report = tmp_path / ".coverage.json"
    report.write_text(json.dumps(_coverage_json({})), encoding="utf-8")
    assert _run(tmp_path) == 2


def test_missing_exclude_exit_2(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / "pyproject.toml").write_text(
        "[tool.coverage.perfile]\nfail_under = 55\nmin_statements = 20\n", encoding="utf-8"
    )
    _write_report(repo, {"a.py": (100, 90.0, [])})
    assert _run(repo) == 2
    assert "缺 exclude" in capsys.readouterr().out


def test_exclude_path_not_exist_exit_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.coverage.perfile]\n'
        "fail_under = 55\n"
        "min_statements = 20\n"
        'exclude = ["missing_dir/"]\n',
        encoding="utf-8",
    )
    report = tmp_path / ".coverage.json"
    report.write_text(json.dumps(_coverage_json({})), encoding="utf-8")
    assert _run(tmp_path) == 2
    assert "missing_dir/" in capsys.readouterr().out


def test_missing_report_exit_2(repo: Path) -> None:
    assert _run(repo) == 2


def test_invalid_report_json_exit_2(repo: Path) -> None:
    (repo / ".coverage.json").write_text("{not json", encoding="utf-8")
    assert _run(repo) == 2


def test_empty_files_exit_2(repo: Path) -> None:
    _write_report(repo, {})
    assert _run(repo) == 2


def test_all_files_excluded_exit_2(repo: Path) -> None:
    _write_report(repo, {"testcases/test_a.py": (100, 90.0, [])})
    assert _run(repo) == 2


def test_entry_missing_summary_exit_2(repo: Path) -> None:
    (repo / ".coverage.json").write_text(
        json.dumps({"files": {"a.py": {"missing_lines": []}}}), encoding="utf-8"
    )
    assert _run(repo) == 2


def test_entry_summary_missing_fields_exit_2(repo: Path) -> None:
    (repo / ".coverage.json").write_text(
        json.dumps({"files": {"a.py": {"summary": {"num_statements": 100}}}}), encoding="utf-8"
    )
    assert _run(repo) == 2


def test_entry_not_object_exit_2(repo: Path) -> None:
    (repo / ".coverage.json").write_text(json.dumps({"files": {"a.py": "oops"}}), encoding="utf-8")
    assert _run(repo) == 2


def test_json_output_schema(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_report(repo, {"b.py": (100, 30.0, [1, 2, 3])})
    code = _run(repo, "--json")
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["tool"] == "perfile-gate"
    assert payload["ok"] is False
    assert payload["exit_code"] == 1
    assert payload["config_error"] is None
    assert payload["considered"] == 1
    assert payload["thresholds"]["fail_under"] == 55.0
    assert payload["thresholds"]["min_statements"] == 20
    assert payload["failures"] == [
        {"path": "b.py", "percent": 30.0, "statements": 100, "missing": "1-3"}
    ]


def test_json_output_config_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_report(repo, {})
    code = _run(repo, "--json")
    assert code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["exit_code"] == 2
    assert "considered=0" in payload["config_error"]


def test_text_output_lists_failures_sorted(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write_report(repo, {"a.py": (100, 50.0, [7]), "b.py": (80, 30.0, [1, 2, 3])})
    assert _run(repo) == 1
    out = capsys.readouterr().out
    assert "未通过" in out
    assert out.index("b.py") < out.index("a.py")


def test_summarize_lines() -> None:
    assert summarize_lines([]) == "—"
    assert summarize_lines([1, 2, 3, 10, 12, 13]) == "1-3, 10, 12-13"
    assert summarize_lines([1, 3, 5, 7, 9], limit=2) == "1, 3, …共 5 段"


def test_module_entry_exit_code(repo: Path) -> None:
    report = _write_report(repo, {"a.py": (100, 90.0, [])})
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "perfile_gate",
            "--report",
            str(report),
            "--pyproject",
            str(repo / "pyproject.toml"),
        ],
        cwd=str(PKG_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
