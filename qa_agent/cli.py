"""Command-line entrypoint for the QA testing agent."""
from __future__ import annotations

import argparse
import sys

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .agent import TestingAgent
from .config import AgentConfig
from .models import Status

console = Console()

_VERDICT_STYLE = {
    "PASS": "bold green",
    "PASS WITH WARNINGS": "bold yellow",
    "NEEDS ATTENTION": "bold yellow",
    "BLOCK": "bold red",
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="qa-agent",
        description="AI-powered automated testing agent for a deployed website feature.",
    )
    p.add_argument("url", nargs="?", help="URL of the deployed feature/page to test.")
    p.add_argument("-f", "--feature", default="", help="Natural-language description of the deployed feature.")
    p.add_argument("-c", "--context", default="", help="Extra context (PR summary, ticket, diff notes).")
    p.add_argument("--max-pages", type=int, default=5, help="Max pages to crawl (default 5).")
    p.add_argument("--depth", type=int, default=1, help="Crawl depth (default 1).")
    p.add_argument("--max-links", type=int, default=40, help="Max links to check (default 40).")
    p.add_argument("--max-ai-tests", type=int, default=12, help="Max AI functional tests (default 12).")
    p.add_argument("--retries", type=int, default=2,
                   help="Extra attempts for flaky functional/form tests (default 2, 0 disables).")
    p.add_argument("--repeat-runs", type=int, default=3,
                   help="Runs used by stability/consistency to measure variance (default 3).")
    p.add_argument("--max-buttons", type=int, default=25,
                   help="Max buttons to click in the button sweep (default 25).")
    p.add_argument("--stress-requests", type=int, default=40,
                   help="Total requests for the stress test (default 40).")
    p.add_argument("--stress-concurrency", type=int, default=10,
                   help="Concurrent requests for the stress test (default 10).")
    p.add_argument("--allow-cross-origin", action="store_true", help="Follow/check links to other origins.")
    p.add_argument("--headed", action="store_true", help="Run with a visible browser window.")
    p.add_argument("--no-ai", action="store_true", help="Disable AI planning even if a key is set.")
    p.add_argument("--no-accessibility", action="store_true")
    p.add_argument("--no-performance", action="store_true")
    p.add_argument("--no-links", action="store_true")
    p.add_argument("--no-forms", action="store_true")
    p.add_argument("--no-logging", action="store_true", help="Disable the consolidated log audit.")
    p.add_argument("--no-buttons", action="store_true", help="Disable the button-click sweep.")
    p.add_argument("--no-stability", action="store_true", help="Disable run-to-run stability checks.")
    p.add_argument("--no-consistency", action="store_true", help="Disable run-to-run consistency checks.")
    p.add_argument("--no-stress", action="store_true", help="Disable the concurrent stress test.")
    p.add_argument("--no-suggestions", action="store_true", help="Disable new-feature suggestions.")
    p.add_argument("--show-team", action="store_true",
                   help="Print the QA agent team roster and exit.")
    p.add_argument("--live", action="store_true",
                   help="Live companion mode: attach to your own Chrome and passively audit as you browse.")
    p.add_argument("--cdp-url", default="http://127.0.0.1:9222",
                   help="Chrome DevTools endpoint for --live (default http://127.0.0.1:9222).")
    p.add_argument("-o", "--output", default="reports", help="Output directory (default ./reports).")
    return p


def config_from_args(args: argparse.Namespace) -> AgentConfig:
    cfg = AgentConfig(
        url=args.url,
        feature=args.feature,
        context=args.context,
        max_pages=args.max_pages,
        crawl_depth=args.depth,
        max_links_checked=args.max_links,
        max_ai_tests=args.max_ai_tests,
        functional_retries=args.retries,
        repeat_runs=args.repeat_runs,
        max_buttons_checked=args.max_buttons,
        stress_requests=args.stress_requests,
        stress_concurrency=args.stress_concurrency,
        same_origin_only=not args.allow_cross_origin,
        headless=not args.headed,
        run_accessibility=not args.no_accessibility,
        run_performance=not args.no_performance,
        run_links=not args.no_links,
        run_forms=not args.no_forms,
        run_logging=not args.no_logging,
        run_button_sweep=not args.no_buttons,
        run_stability=not args.no_stability,
        run_consistency=not args.no_consistency,
        run_stress=not args.no_stress,
        run_feature_suggestions=not args.no_suggestions,
        output_dir=args.output,
    )
    if args.no_ai:
        cfg.openai_api_key = ""
        cfg.run_ai_functional = False
    return cfg


def _print_team(cfg: AgentConfig) -> None:
    from .agents.master import QALeadAgent

    lead = QALeadAgent(cfg)
    table = Table(title="QA Agent Team", show_lines=True)
    table.add_column("Member", style="bold cyan", no_wrap=True)
    table.add_column("Role", style="magenta")
    table.add_column("Responsibilities", style="white")
    for member in lead.roster():
        table.add_row(member["name"], member["role"], "\n".join(f"- {r}" for r in member["responsibilities"]))
    console.print(table)


def _run_live(args) -> int:
    import os
    from datetime import datetime

    from .live import LiveCompanion

    cfg = config_from_args(args)
    cfg.url = cfg.url or "(live)"
    run_dir = os.path.join(args.output, datetime.now().strftime("%Y%m%d-%H%M%S"))
    os.makedirs(run_dir, exist_ok=True)

    console.print(Panel.fit(
        "[bold]Live Companion[/bold] — passive co-testing\n"
        f"Attaching to Chrome at [cyan]{args.cdp_url}[/cyan]\n\n"
        "If Chrome isn't already running with a debug port, start it first:\n"
        "  [dim]\"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome\" \\\n"
        "    --remote-debugging-port=9222 --user-data-dir=\"$HOME/.rebulk-qa-chrome\"[/dim]\n\n"
        "Then log in and walk through the site. Press [bold]Ctrl-C[/bold] to stop and write the report.",
        border_style="magenta"))

    def progress(msg: str):
        console.log(msg)

    try:
        report = LiveCompanion(args.cdp_url, cfg, progress=progress).run(run_dir)
    except Exception as exc:  # noqa: BLE001
        console.print(f"[bold red]Live session failed:[/bold red] {exc}")
        console.print("[yellow]Is Chrome running with --remote-debugging-port=9222? See the steps above.[/yellow]")
        return 2

    _print_summary(report)
    verdict = report.verdict()
    return 0 if verdict in ("PASS", "PASS WITH WARNINGS") else 1


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.show_team:
        _print_team(config_from_args(args))
        return 0

    if args.live:
        return _run_live(args)

    if not args.url:
        parser.error("the following arguments are required: url (or pass --show-team / --live)")

    cfg = config_from_args(args)

    console.print(Panel.fit(
        f"[bold]Automated Testing Agent[/bold]\n[cyan]{cfg.url}[/cyan]"
        + (f"\nFeature: {cfg.feature}" if cfg.feature else ""),
        border_style="magenta",
    ))

    with console.status("[bold magenta]Running...[/bold magenta]", spinner="dots") as status:
        def progress(msg: str):
            status.update(f"[bold magenta]{msg}[/bold magenta]")
            console.log(msg)

        try:
            report = TestingAgent(cfg, progress=progress).run()
        except Exception as exc:  # noqa: BLE001
            console.print(f"[bold red]Run failed:[/bold red] {exc}")
            return 2

    _print_summary(report)
    verdict = report.verdict()
    return 0 if verdict in ("PASS", "PASS WITH WARNINGS") else 1


def _print_summary(report) -> None:
    counts = report.counts()
    table = Table(title="2) Feature Testing — all checks by category", show_lines=False)
    table.add_column("Check", style="white", no_wrap=False)
    table.add_column("Category", style="cyan")
    table.add_column("Sev", style="magenta")
    table.add_column("Status")
    style = {
        Status.PASSED.value: "green", Status.FAILED.value: "red",
        Status.WARNING.value: "yellow", Status.SKIPPED.value: "dim",
        Status.ERROR.value: "bold red",
    }
    for r in report.results:
        s = r.status.value
        status_cell = f"[{style.get(s,'white')}]{s.upper()}[/]"
        if r.flaky:
            status_cell += " [yellow](flaky)[/]"
        table.add_row(r.case.title[:58], r.case.category.value, r.case.severity.value, status_cell)
    console.print(table)

    if report.ai_summary:
        console.print(Panel(report.ai_summary, title="Executive Summary", border_style="blue"))

    _print_bugs_by_type(report)
    _print_stress(report)
    _print_suggestions(report)

    verdict = report.verdict()
    flaky = report.flaky_count()
    console.print(Panel.fit(
        f"[{_VERDICT_STYLE.get(verdict,'bold')}]{verdict}[/]  "
        f"passed={counts['passed']} failed={counts['failed']} "
        f"warnings={counts['warning']} errors={counts['error']} skipped={counts['skipped']}"
        + (f" [yellow]flaky={flaky}[/]" if flaky else ""),
        title="Verdict", border_style="magenta",
    ))
    paths = report.config.get("report_paths", {})
    if paths:
        console.print(f"[bold]HTML report:[/bold] {paths.get('html')}")
        console.print(f"[bold]JSON report:[/bold] {paths.get('json')}")


def _print_bugs_by_type(report) -> None:
    from .models import Category

    groups = report.bugs_by_category()
    # Stress is shown in its own section below.
    groups = {k: v for k, v in groups.items() if k != Category.STRESS.value}
    if not groups:
        console.print(Panel.fit("[green]No bugs found across any category.[/green]",
                                 title="1) Bugs by Type", border_style="green"))
        return
    table = Table(title="1) Bugs by Type", show_lines=False)
    table.add_column("Type", style="cyan", no_wrap=True)
    table.add_column("#", justify="right")
    table.add_column("Worst Sev", style="magenta")
    table.add_column("Example finding", style="white")
    sev_rank = {"critical": 0, "high": 1, "medium": 2, "low": 3, "info": 4}
    for cat, results in groups.items():
        worst = min((r.case.severity.value for r in results), key=lambda s: sev_rank.get(s, 9))
        table.add_row(cat, str(len(results)), worst, results[0].message[:60])
    console.print(table)


def _print_stress(report) -> None:
    from .models import Category

    stress = [r for r in report.results if r.case.category == Category.STRESS]
    if not stress:
        return
    r = stress[0]
    m = (r.details or {}).get("metrics", {})
    lat = m.get("latency_ms", {})
    body = (f"[bold]{r.status.value.upper()}[/] — {r.message}\n"
            f"requests={m.get('requests')} concurrency={m.get('concurrency')} "
            f"ok={m.get('ok')} failed={m.get('failed')} "
            f"error_rate={m.get('error_rate')}\n"
            f"latency p50={lat.get('p50')}ms p95={lat.get('p95')}ms max={lat.get('max')}ms "
            f"throughput={m.get('throughput_rps')} req/s")
    console.print(Panel(body, title="3) Stress Testing", border_style="magenta"))


def _print_suggestions(report) -> None:
    if not report.feature_suggestions:
        return
    table = Table(title="4) Suggested New Features", show_lines=True)
    table.add_column("Feature", style="bold cyan")
    table.add_column("Impact", style="green")
    table.add_column("Effort", style="yellow")
    table.add_column("Why", style="white")
    for s in report.feature_suggestions:
        table.add_row(s.get("title", ""), s.get("impact", ""), s.get("effort", ""),
                      (s.get("rationale", "") or "")[:80])
    console.print(table)


if __name__ == "__main__":
    sys.exit(main())
