"""Rendering: the summary table, the validate report and the serve banner."""

from __future__ import annotations

import pathlib
import re

from openapi_mock import colors
from openapi_mock.cli import _banner
from openapi_mock.loader import load_spec
from openapi_mock.report import summary_report, table, validate_report
from openapi_mock.requests import Violation
from openapi_mock.server import ServerConfig

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def plain(text: str) -> str:
    return ANSI_RE.sub("", text)


def test_table_measures_columns_on_the_plain_text() -> None:
    rows = [["GET", "/a"], ["DELETE", "/a/longer-path"]]
    colors.configure(mode="always")
    try:
        styled = table(["METHOD", "PATH"], rows, styles={(0, 0): colors.green("GET")})
    finally:
        colors.configure(mode="never")
    assert plain(styled) == table(["METHOD", "PATH"], rows)
    assert "\x1b[32mGET\x1b[0m     /a" in styled


def test_table_separator_uses_box_rule() -> None:
    rendered = table(["A", "B"], [["x", "y"]])
    lines = rendered.splitlines()
    assert lines[0].strip() == "A  B"
    assert lines[1].strip() == "─  ─"
    assert lines[2].strip() == "x  y"


def test_summary_marks_deprecated_operations_and_explains_the_star(
    petstore: pathlib.Path,
) -> None:
    colors.configure(mode="never")
    text, deprecated = summary_report(load_spec(petstore))
    assert deprecated == 1
    assert "deletePet *" in text
    assert "* the spec marks 1 operation(s) deprecated" in text
    assert "listPets *" not in text


def test_summary_stat_strip_is_plain_without_colour(petstore: pathlib.Path) -> None:
    colors.configure(mode="never")
    text, _ = summary_report(load_spec(petstore))
    assert (
        "17 operations  ·  15 need auth  ·  1 deprecated  ·  2 security schemes"
        "  ·  total complexity 1517" in text
    )


def test_summary_colours_methods_deprecations_and_hot_endpoints(petstore: pathlib.Path) -> None:
    colors.configure(mode="always")
    try:
        text, _ = summary_report(load_spec(petstore))
    finally:
        colors.configure(mode="never")
    assert "\x1b[32mGET\x1b[0m" in text
    assert "\x1b[33mdeletePet *\x1b[0m" in text
    assert "\x1b[33m177\x1b[0m" in text  # listPets is above the hot threshold
    assert "\x1b[33m76\x1b[0m" not in text  # listCustomers stays plain


def test_validate_report_summarises_clean_and_failing(petstore: pathlib.Path) -> None:
    colors.configure(mode="never")
    results = [
        (1, "GET", "/health", []),
        (2, "GET", "/pets", [Violation(2, "GET", "/pets", "query", "query.limit: must be <= 100")]),
        (
            3,
            "POST",
            "/customers",
            [
                Violation(3, "POST", "/customers", "body", "body.email: is not a valid email"),
                Violation(3, "POST", "/customers", "body", "body.name: shorter than minLength 2"),
            ],
        ),
    ]
    text, code = validate_report(results)
    assert code == 1
    assert "3 requests, 3 contract violations" in text
    assert "1 clean" in text
    assert "2 failing" in text
    assert "────" in text
    assert "query.limit: must be <= 100" in text


def test_validate_report_is_green_when_everything_passes() -> None:
    colors.configure(mode="never")
    text, code = validate_report([(1, "GET", "/health", []), (2, "GET", "/pets", [])])
    assert code == 0
    assert "2 requests, 0 contract violations" in text
    assert "2 clean" in text
    assert "failing" not in text


def test_banner_prints_both_urls_and_the_active_flags(petstore: pathlib.Path, capsys) -> None:
    colors.configure(mode="never")
    spec = load_spec(petstore)
    config = ServerConfig(spec=spec, seed=42, stateful=True, verbose=False)
    _banner(spec, config, "http://127.0.0.1:8787")
    out = capsys.readouterr().out
    assert "Petstore Orders API v1.4.0" in out
    assert "OpenAPI 3.0.3" in out
    assert "17 operations from " in out
    assert "seed 42  ·  stateful" in out
    assert "mock     http://127.0.0.1:8787" in out
    assert "console  http://127.0.0.1:8787/__mock" in out
    assert "GET    http://127.0.0.1:8787/customers  -> listCustomers" in out
    assert "... 11 more" in out
    assert "ctrl-c to stop" in out
