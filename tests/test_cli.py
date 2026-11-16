import json
import logging
import signal
import sys
from contextlib import contextmanager

import pytest
import yaml

from pbi_interaction import PbiError, cli, main
from pbi_interaction.commands import COMMANDS, export
from pbi_interaction.commands.list_ import _print_slicers, slicer_stub, visual_stub

CONFIG = """
page: P
visual: V
runs:
  - label: a
  - label: b
workbooks:
  - name: w
    sheets:
      - name: S
        runs: ["a"]
"""

ARGV = {
    "probe": ["probe"],
    "list": ["list"],
    "export": ["export", "--dry-run"],
    "build-xlsx": ["build-xlsx", "--batch", "x"],
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no stray .env
    monkeypatch.setenv("PBI_SITE_URL", "https://example.test")
    monkeypatch.setenv("PBI_USERNAME", "u")
    monkeypatch.setenv("PBI_OUT_DIR", str(tmp_path / "out"))
    (tmp_path / "config.yaml").write_text(CONFIG)
    return tmp_path


@pytest.fixture
def fake_session(monkeypatch):
    class Fake:
        def __init__(self, *args, **kwargs):
            pass

        @contextmanager
        def open(self):
            yield self

        def track_runs(self, runs):
            pass

    monkeypatch.setattr("pbi_interaction.context.PbiSession", Fake)


def test_registry_unique_and_complete():
    names = [c.name for c in COMMANDS]
    assert len(set(names)) == len(names)
    assert set(names) == set(ARGV)


@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: c.name)
def test_parser_maps_each_command(command):
    args = cli.build_parser().parse_args(ARGV[command.name])
    assert args.cmd == command.name
    assert args.run is command.run


def test_export_dry_run_needs_no_browser(env, capsys):
    with pytest.raises(SystemExit) as e:
        main(["export", "--dry-run"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "2 runs" in out and "workbook w" in out


def test_missing_config_exits_1(env, capsys):
    with pytest.raises(SystemExit) as e:
        main(["--config", "nope.yaml", "export", "--dry-run"])
    assert e.value.code == 1
    assert "error: config file not found" in capsys.readouterr().err


def test_pbi_error_exits_1(env, capsys, monkeypatch):
    def boom(ctx, args):
        raise PbiError("boom")

    monkeypatch.setattr(export, "_validate", boom)
    with pytest.raises(SystemExit) as e:
        main(["export"])
    assert e.value.code == 1
    assert "error: boom" in capsys.readouterr().err


def test_failed_batch_exits_1(env, fake_session, monkeypatch, capsys):
    monkeypatch.setattr(export, "run_batch", lambda *a, **k: 1)
    with pytest.raises(SystemExit) as e:
        main(["export"])
    assert e.value.code == 1
    assert "1/2 ok" in capsys.readouterr().out


def test_successful_batch_exits_0(env, fake_session, monkeypatch):
    monkeypatch.setattr(export, "run_batch", lambda *a, **k: 0)
    with pytest.raises(SystemExit) as e:
        main(["export"])
    assert e.value.code == 0


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["export", "--clean"], "--clean needs --format xlsx"),
        (["export", "--clean", "--format", "xlsx", "--only", "a"], "--clean cannot be combined with --only"),
        (["build-xlsx", "--batch", "x", "--clean", "--workbook", "w"], "--clean cannot be combined with --workbook"),
        (["export", "--workbook", "w", "--format", "csv"], "--workbook needs --format xlsx"),
        (["export", "--workbook", "nope"], "unknown workbook 'nope'"),
        (["export", "--workbook", "w", "--only", "a", "--dry-run"], "--workbook cannot be combined with --only"),
        (["export", "--workbook", "w", "--clean"], "--clean cannot be combined with --workbook"),
    ],
)
def test_clean_refusals(env, capsys, argv, message):
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 1
    assert message in capsys.readouterr().err


def test_clean_skipped_when_run_failed(env, fake_session, monkeypatch):
    built = []
    monkeypatch.setattr(export, "run_batch", lambda *a, **k: 1)
    monkeypatch.setattr(export, "build", lambda cfg, batch_dir, **k: built.append(k))
    with pytest.raises(SystemExit):
        main(["export", "--format", "xlsx", "--clean"])
    assert built == [{"workbook": None, "only": None, "clean": False}]


def test_build_xlsx_only_wiring(env, monkeypatch):
    seen = []
    monkeypatch.setattr("pbi_interaction.commands.build_xlsx.build", lambda cfg, d, **k: seen.append(k))
    with pytest.raises(SystemExit):
        main(["build-xlsx", "--batch", "x", "--only", "a"])
    assert seen == [{"workbook": None, "only": ["a"], "clean": False}]


@pytest.mark.parametrize(("only", "count"), [(["a"], 1), (["a", "b"], 2), (["a", "zzz"], 1)])
def test_export_only_is_repeatable(env, capsys, only, count):
    argv = ["export", "--dry-run", *(arg for prefix in only for arg in ("--only", prefix))]
    with pytest.raises(SystemExit):
        main(argv)
    assert f"{count} runs" in capsys.readouterr().out


def test_build_xlsx_only_repeats(env, monkeypatch):
    seen = []
    monkeypatch.setattr("pbi_interaction.commands.build_xlsx.build", lambda cfg, d, **k: seen.append(k))
    with pytest.raises(SystemExit):
        main(["build-xlsx", "--batch", "x", "--only", "a", "--only", "b"])
    assert seen[0]["only"] == ["a", "b"]


def test_build_xlsx_clean_refused_with_only(env, capsys):
    with pytest.raises(SystemExit):
        main(["build-xlsx", "--batch", "x", "--only", "a", "--clean"])
    assert "--clean cannot be combined with --only" in capsys.readouterr().err


def test_export_dry_run_shows_partial_sheets(env, capsys):
    with pytest.raises(SystemExit):
        main(["export", "--dry-run", "--format", "xlsx", "--only", "b"])
    assert "workbook w.partial: " in capsys.readouterr().out


def _slicer(page="P", title="Region", name="v1", filter_type=1, values=("N",), column="Region"):
    return {
        "page": page, "pageName": page, "name": name, "title": title, "type": "slicer",
        "filterType": filter_type, "targets": [{"table": "T", "column": column}], "values": list(values),
    }  # fmt: skip


def test_slicer_stub_slugs_collisions_and_defaults():
    rows = [
        _slicer(title="Sales Region!", name="a"),
        _slicer(page="Other Page", title="Sales Region!", name="b", values=()),
        _slicer(page="Other Page", title="Sales Region!", name="c"),
        _slicer(title="", name="d", column="Year"),
        _slicer(title="Date", name="e", filter_type=4, values=()),
        _slicer(title="Store", name="f", filter_type=None, values=()),
    ]
    stub = slicer_stub(rows)
    assert "  sales_region: {id: \"a\", page: \"P\", filter_type: 1, default: [\"N\"]}  # " in stub
    assert "'Sales Region!' slicer -> T.Region" in stub
    assert "sales_region_other_page: {id: \"b\", page: \"Other Page\", filter_type: 1, default: []}" in stub
    assert "sales_region_other_page_2: {id: \"c\"" in stub
    assert "year_slicer: {id: \"d\"" in stub
    date = next(line for line in stub.splitlines() if line.strip().startswith("date:"))
    assert "default" not in date.split("#")[0] and "set via raw" in date
    assert "store: {id: \"f\", page: \"P\", filter_type: 1, default: []}  # " in stub
    assert "nothing selected: assumed Basic" in stub
    assert yaml.safe_load(stub)["slicer_names"]["sales_region"]["default"] == ["N"]


@pytest.fixture
def slicer_session(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, *args, **kwargs):
            pass

        @contextmanager
        def open(self):
            yield self

        def list_slicers(self, page=None):
            calls.append(("list_slicers", page))
            return [_slicer()]

        def track_runs(self, runs):
            pass

        def validate_slicers(self, runs):
            calls.append(("validate", len(runs)))

    monkeypatch.setattr("pbi_interaction.context.PbiSession", Fake)
    return calls


def test_list_slicers_output(env, slicer_session, capsys):
    with pytest.raises(SystemExit):
        main(["list", "--slicers", "--page", "P"])
    out = capsys.readouterr().out
    assert "T.Region" in out and "v1" in out and "['N']" in out
    assert slicer_session == [("list_slicers", "P")]


def test_list_stub_output(env, slicer_session, capsys):
    with pytest.raises(SystemExit):
        main(["list", "--stub"])
    assert capsys.readouterr().out.startswith("slicer_names:\n  region: {id: \"v1\"")


SLICER_CONFIG = """
page: P
visual: V
slicer_names:
  region: {id: v1, page: P, default: [All]}
runs:
  - label: a
    slicers: {region: [North, South]}
  - label: b
    slicers: {region: null}
"""


def test_dry_run_shows_slicers(env, capsys):
    (env / "config.yaml").write_text(SLICER_CONFIG)
    with pytest.raises(SystemExit):
        main(["export", "--dry-run"])
    out = capsys.readouterr().out
    assert "[0 filters], 1 slicers: region[v1]=['North', 'South']" in out
    assert "region[v1]=reset(['All'])" in out


def test_dry_run_legacy_config_unchanged(env, capsys):
    with pytest.raises(SystemExit):
        main(["export", "--dry-run"])
    assert "[0 filters]\n" in capsys.readouterr().out


@pytest.mark.parametrize(("config", "expected"), [(SLICER_CONFIG, [("validate", 2)]), (CONFIG, [])])
def test_validate_slicers_only_when_configured(env, slicer_session, monkeypatch, config, expected):
    (env / "config.yaml").write_text(config)
    monkeypatch.setattr(export, "run_batch", lambda *a, **k: 0)
    with pytest.raises(SystemExit):
        main(["export"])
    assert slicer_session == expected


def test_slicer_stub_comments_out_unreadable_slicers():
    row = {**_slicer(name="bad"), "filterType": None, "values": None, "stateError": "no state"}
    stub = slicer_stub([_slicer(name="ok"), row])
    assert list(yaml.safe_load(stub)["slicer_names"]) == ["region"]
    assert "bad on 'P' skipped: no state" in stub


def test_print_slicers_shows_state_error(capsys):
    row = {**_slicer(name="bad"), "filterType": None, "values": None, "stateError": "visual config not initialized"}
    _print_slicers([row])
    assert "state unreadable: visual config not initialized" in capsys.readouterr().out


def _visual(page="P", title="Sales", name="v1", type_="barChart"):
    return {"page": page, "pageName": page, "name": name, "title": title, "type": type_}


def test_visual_stub_names_and_excludes_slicers():
    stub = visual_stub([
        _visual(),
        _visual(page="Other Page", name="v2"),
        _visual(title="", name="v3", type_="lineChart"),
        _visual(title="Region", name="s1", type_="chicletSlicer"),
    ])
    assert "  sales: {id: \"v1\", page: \"P\"}  # 'Sales' barChart" in stub
    parsed = yaml.safe_load(stub)["visual_names"]
    assert parsed == {
        "sales": {"id": "v1", "page": "P"},
        "sales_other_page": {"id": "v2", "page": "Other Page"},
        "linechart_visual": {"id": "v3", "page": "P"},
    }


@pytest.fixture
def visual_session(monkeypatch):
    calls = []

    class Fake:
        def __init__(self, *args, **kwargs):
            pass

        @contextmanager
        def open(self):
            yield self

        def list_visuals(self, page=None):
            calls.append(page)
            return [_visual()]

    monkeypatch.setattr("pbi_interaction.context.PbiSession", Fake)
    return calls


@pytest.mark.parametrize(("argv", "page"), [
    (["list", "--visual-stub"], None),  # every page, not just the config's `page`
    (["list", "--visual-stub", "--page", "Q"], "Q"),
    (["list"], "P"),
])
def test_list_visuals_page_scope(env, visual_session, argv, page):
    with pytest.raises(SystemExit):
        main(argv)
    assert visual_session == [page]


def test_dry_run_shows_visual_name(env, capsys):
    (env / "config.yaml").write_text("""
page: P
visual: sales
visual_names:
  sales: {id: v1, page: P}
""")
    with pytest.raises(SystemExit):
        main(["export", "--dry-run"])
    out = capsys.readouterr().out
    assert out.startswith("sales ") and "P / sales[v1]  [0 filters]" in out


def test_json_log_format(env, capsys):
    with pytest.raises(SystemExit):
        main(["--log-format", "json", "--config", "nope.yaml", "export", "--dry-run"])
    entry = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert entry["level"] == "ERROR"
    assert entry["logger"] == "pbi_interaction"
    assert entry["msg"].startswith("error: config file not found")
    assert entry["ts"]


def test_json_formatter_includes_exception():
    try:
        raise RuntimeError("bad")
    except RuntimeError:
        record = logging.LogRecord("x", logging.WARNING, __file__, 1, "m %s", ("a",), sys.exc_info())
    entry = json.loads(cli.JsonFormatter().format(record))
    assert entry["msg"] == "m a" and "RuntimeError: bad" in entry["exc"]


def test_interrupt_exits_130(env, monkeypatch, capsys):
    def interrupted(ctx, args):
        raise KeyboardInterrupt

    monkeypatch.setattr(export, "_validate", interrupted)
    with pytest.raises(SystemExit) as e:
        main(["export"])
    assert e.value.code == 130
    assert "interrupted" in capsys.readouterr().err


def test_sigterm_becomes_keyboard_interrupt(env, monkeypatch):
    seen = []
    monkeypatch.setattr(export, "_validate", lambda ctx, args: seen.append(signal.getsignal(signal.SIGTERM)))
    monkeypatch.setattr(export, "run_batch", lambda *a, **k: 0)
    old = signal.getsignal(signal.SIGTERM)
    try:
        with pytest.raises(SystemExit):
            main(["export", "--dry-run"])
        with pytest.raises(KeyboardInterrupt):
            seen[0](signal.SIGTERM, None)
    finally:
        signal.signal(signal.SIGTERM, old)


TWO_WORKBOOKS = """
page: P
visual: V
runs:
  - label: a
  - label: b
  - label: c
workbooks:
  - name: wa
    unassigned: ignore
    sheets:
      - {name: A, runs: ["a"]}
  - name: wbc
    unassigned: ignore
    sheets:
      - {name: B, runs: ["b"]}
      - {name: C, runs: ["c"]}
"""


def test_export_workbook_runs_only_its_runs(env, capsys):
    (env / "config.yaml").write_text(TWO_WORKBOOKS)
    with pytest.raises(SystemExit):
        main(["export", "--dry-run", "--workbook", "wbc"])
    out = capsys.readouterr().out
    assert "2 runs" in out and "workbook wbc:" in out and "workbook wa" not in out


def test_export_workbook_wiring(env, fake_session, monkeypatch):
    (env / "config.yaml").write_text(TWO_WORKBOOKS)
    ran, built = [], []
    monkeypatch.setattr(export, "run_batch", lambda s, runs, *a, **k: ran.append([r.label for r in runs]) or 0)
    monkeypatch.setattr(export, "build", lambda cfg, batch_dir, **k: built.append(k))
    with pytest.raises(SystemExit):
        main(["export", "--workbook", "wa"])
    assert ran == [["a"]]
    assert built == [{"workbook": "wa", "only": None, "clean": False}]
