"""`export`: run every export in the config's `runs` tree and save cleaned CSVs (optionally workbooks)."""

import argparse
from datetime import datetime

from ..batch import run_batch
from ..context import Context
from ..runs import Run, expand, in_scope
from ..settings import RunConfig, WorkbookSpec
from ..workbook import plan_workbook
from .base import Command, add_batch_arg, add_clean_arg, add_only_arg
from .build_xlsx import build


def add_arguments(parser: argparse.ArgumentParser) -> None:
    add_batch_arg(parser, help="batch name (output folder); reuse a name to resume it. Default: timestamp")
    add_only_arg(
        parser, help="only run labels starting with this prefix, e.g. retail/; repeat for several; xlsx is then partial"
    )
    parser.add_argument("--force", action="store_true", help="rerun runs already marked ok in the manifest")
    parser.add_argument("--dry-run", action="store_true", help="print the expanded runs and exit (no browser)")
    parser.add_argument("--format", choices=["csv", "xlsx"], help="xlsx also builds the workbooks (default: csv)")
    parser.add_argument(
        "--workbook",
        help="only run what this workbook needs and build it in full (implies --format xlsx; not with --only)",
    )
    add_clean_arg(parser)


def _workbooks(args: argparse.Namespace, cfg: RunConfig) -> list[WorkbookSpec]:
    """The workbooks to build: the one named by --workbook, else all of them."""
    if not args.workbook:
        return cfg.workbooks
    chosen = [w for w in cfg.workbooks if w.name == args.workbook]
    if not chosen:
        raise ValueError(f"unknown workbook '{args.workbook}'; configured: {[w.name for w in cfg.workbooks]}")
    return chosen


def _validate(args: argparse.Namespace, cfg: RunConfig) -> None:
    if args.workbook and args.only:
        raise ValueError("--workbook cannot be combined with --only: the workbook is built in full from its own runs")
    if args.workbook and args.format == "csv":
        raise ValueError("--workbook needs --format xlsx")
    if args.clean and args.format != "xlsx":
        raise ValueError("--clean needs --format xlsx")
    if args.clean and args.only:
        raise ValueError("--clean cannot be combined with --only: CSVs of runs outside the filter would be lost")
    if args.clean and args.workbook:
        raise ValueError("--clean cannot be combined with --workbook: CSVs of unbuilt workbooks would be lost")
    specs = _workbooks(args, cfg)
    if args.format == "xlsx" and not cfg.workbooks:
        raise ValueError("--format xlsx needs a `workbooks` section in the config")
    if args.format == "xlsx":
        labels = [r.label for r in expand(cfg)]
        for spec in specs:
            plan_workbook(spec, labels)


def _workbook_labels(spec: WorkbookSpec, labels: list[str]) -> set[str]:
    return {lb for plan in plan_workbook(spec, labels) for lb in plan.labels}


def _slicer_summary(run: Run) -> str:
    def describe(s) -> str:
        shown = "raw" if s.raw is not None else f"reset({s.default})" if s.reset else s.values
        return f"{s.ref}[{s.id}]={shown}" if s.id else f"{s.ref}={shown}"

    return f", {len(run.slicers)} slicers: " + ", ".join(describe(s) for s in run.slicers) if run.slicers else ""


def _visual_summary(run: Run) -> str:
    return f"{run.visual_name}[{run.visual}]" if run.visual_name else run.visual


def _print_dry_run(runs: list[Run], specs: list[WorkbookSpec], only: list[str] | None) -> None:
    for r in runs:
        print(f"{r.label:40} {r.page} / {_visual_summary(r)}  [{len(r.filters)} filters]{_slicer_summary(r)}")
    print(f"{len(runs)} runs")
    for wb in specs:
        plans = plan_workbook(wb, [r.label for r in runs], partial=only is not None)
        suffix = ".partial" if only else ""
        print(f"workbook {wb.name}{suffix}: " + ", ".join(f"{p.name} ({len(p.labels)})" for p in plans))


def run(ctx: Context, args: argparse.Namespace) -> int:
    cfg = ctx.cfg
    args.format = args.format or ("xlsx" if args.workbook else "csv")
    _validate(args, cfg)
    specs = _workbooks(args, cfg)
    all_runs = expand(cfg)
    needed = _workbook_labels(specs[0], [r.label for r in all_runs]) if args.workbook else None
    runs = [r for r in all_runs if (needed is None or r.label in needed) and in_scope(r.label, args.only)]
    if args.dry_run:
        _print_dry_run(runs, specs, args.only)
        return 0
    batch_dir = ctx.settings.out_dir / (args.batch or datetime.now().strftime("%Y%m%d_%H%M%S"))
    with ctx.session() as s:
        s.track_runs(all_runs)  # --only must not change which visuals stay visible
        if cfg.slicer_names or any(r.slicers for r in runs):
            s.validate_slicers(runs)
        failed = run_batch(s, runs, batch_dir, force=args.force)
    if args.format == "xlsx":
        build(cfg, batch_dir, workbook=args.workbook, only=args.only, clean=args.clean and not failed)
    print(f"{len(runs) - failed}/{len(runs)} ok -> {batch_dir}")
    return 1 if failed else 0


COMMAND = Command(
    "export", "run the exports in the config `runs` tree (or one workbook's) and save cleaned CSVs", run, add_arguments
)
