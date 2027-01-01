"""Live verification of codapact-atlassian against an Atlassian Cloud site.

Run by hand by the site owner, never in CI. It uses a profile you are already signed in
with (``codapact-atlassian auth login`` first); it never signs in, reads, stores or types
a secret.

Read-only by default. Every call then runs with ``--read-only``, so the CLI itself
refuses any command that would change data: safe on a site you do not own.

    python scripts/live_verify.py --site https://TEAM.atlassian.net \\
        [--project KEY] [--space-id ID] [--org-id ORG] [--profile NAME] [--cli "uvx ..."]

Writes run only when you confirm them, on a site you may change:

    ... --project SAM1 --space-id 4194309 --writes             # asks you to type SAM1
    ... --project SAM1 --space-id 4194309 --confirm-writes SAM1  # unattended

Before anything runs, it prints the site and every item it will create and delete.
Everything it creates is named "codapact-atlassian live verify <time>", and cleanup
deletes only the IDs it recorded, even when a check fails.

The report (check names, exit codes, outcomes; no content, no error text) goes to
.live/verify-<time>.md. Exit 0 if every check passed, 1 if one failed, 130 if interrupted.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
STAMP = time.strftime("%Y%m%d%H%M%S")
TAG = f"codapact-atlassian live verify {STAMP}"
TIMEOUT = 180
MARKDOWN = (
    "> [!NOTE]\n> Created by the live verifier.\n\n"
    "- [ ] task item\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\n```python\nprint('ok')\n```\n"
)


@dataclass
class Run:
    code: int
    out: str
    err: str

    def json(self) -> Any:
        return json.loads(self.out) if self.out.strip() else None


@dataclass
class Verifier:
    options: argparse.Namespace
    writes: bool
    results: list[tuple[str, str]] = field(default_factory=list)
    cleanup: list[tuple[str, list[str]]] = field(default_factory=list)

    def cli(self, *words: str, write: bool = False) -> Run:
        """Run the CLI; anything not marked ``write`` runs with ``--read-only``."""
        if write and not self.writes:  # pragma: no cover - a bug in this script
            raise RuntimeError("a write was attempted without confirmation")
        argv = [*shlex.split(self.options.cli), "--persona", "all", "-o", "json"]
        argv += [] if write else ["--read-only"]
        if self.options.profile:
            argv += ["--profile", self.options.profile]
        environ = {
            k: v for k, v in os.environ.items() if not k.startswith("ATLASSIAN_")
        }
        environ["ATLASSIAN_BASE_URL"] = self.options.site
        done = subprocess.run(
            [*argv, *words],
            env=environ,
            stdin=subprocess.DEVNULL,  # never wait on a prompt the person cannot see
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
            check=False,
        )
        return Run(done.returncode, done.stdout, done.stderr)

    def check(self, name: str, body: Callable[[], str | None]) -> None:
        try:
            outcome = body() or "ok"
        except AssertionError as error:
            outcome = f"FAIL: {error}"
        except Exception as error:  # noqa: BLE001 - report and continue
            outcome = f"FAIL: {type(error).__name__}"
        self.results.append((name, outcome))
        print(f"  {'FAIL' if outcome.startswith('FAIL') else 'ok  '} {name}: {outcome}")

    def remember(self, label: str, *delete: str) -> None:
        self.cleanup.append((label, list(delete)))

    def clean(self) -> None:
        for label, words in reversed(self.cleanup):
            run = self.cli(*words, "--yes", write=True)  # the CLI asks before deletes
            gone = run.code == 0 or "404" in run.err
            self.results.append(
                (f"cleanup {label}", "ok" if gone else f"FAIL: exit {run.code}")
            )
            reason = "" if gone else f" (exit {run.code}: {_last_line(run.err)})"
            print(f"  {'ok  ' if gone else 'FAIL'} cleanup {label}{reason}")
            if not gone:
                print(f"       left behind: delete it with {' '.join(words)} --yes")
        self.cleanup.clear()


def _last_line(text: str) -> str:
    lines_ = [line for line in text.splitlines() if line.strip()]
    return lines_[-1][:200] if lines_ else "no message"


def expect(run: Run, code: int = 0) -> Run:
    assert run.code == code, f"exit {run.code}, expected {code}"
    return run


def lines(run: Run) -> list[Any]:
    return [json.loads(line) for line in run.out.splitlines() if line.strip()]


# ------------------------------------------------------------------ read-only checks


def read_checks(v: Verifier) -> None:
    o = v.options
    v.check("doctor", lambda: expect(v.cli("doctor")) and None)
    v.check(
        "jira myself",
        lambda: expect(v.cli("jira", "myself", "get-current-user")) and None,
    )
    if o.project:
        jql = f"project = {o.project} ORDER BY created DESC"
        v.check(
            "jira search, --pick",
            lambda: (
                expect(
                    v.cli(
                        "jira",
                        "issue-search",
                        "search-issues",
                        "--jql",
                        jql,
                        "--max-results",
                        "2",
                        "--fields",
                        "summary",
                        "--pick",
                        "issues",
                    )
                )
                and None
            ),
        )

    def agile_boards() -> str:
        run = expect(
            v.cli(
                "agile",
                "board",
                "list-all-boards",
                "--all",
                "--max-items",
                "5",
                "-o",
                "jsonl",
            )
        )
        return f"{len(lines(run))} boards"

    v.check("agile boards --all", agile_boards)

    def spaces() -> str:
        run = expect(
            v.cli(
                "confluence",
                "space",
                "list-spaces",
                "--limit",
                "1",
                "--all",
                "--max-items",
                "3",
                "-o",
                "jsonl",
            )
        )
        _no_warnings(run)
        return f"{len(lines(run))} spaces (one per page)"

    v.check("confluence spaces --all (link cursor)", spaces)
    if o.space_id:
        v.check(
            "confluence pages, no contract warnings",
            lambda: _no_warnings(
                expect(
                    v.cli(
                        "confluence",
                        "page",
                        "list-pages",
                        "--space-id",
                        o.space_id,
                        "--limit",
                        "5",
                    )
                )
            ),
        )

    def service_desks() -> str:
        run = v.cli("service-desk", "servicedesk", "list-service-desks")
        if run.code == 3:
            return (
                "no access (exit 3): check JSM agent access or use an API token profile"
            )
        expect(run)
        return "ok"

    v.check("service desk list", service_desks)
    if o.org_id:
        v.check(
            "teams query",
            lambda: (
                expect(v.cli("teams", "teams", "query", "--org-id", o.org_id)) and None
            ),
        )
    else:
        v.results.append(("teams query", "skipped: no --org-id"))
        print("  skip teams query: no --org-id")

    def guard() -> None:
        run = v.cli(
            "jira", "issues", "delete", "--issue-id-or-key", "NONE-1"
        )  # never sent
        assert run.code == 2 and "read-only mode is on" in run.err, (
            "write was not refused"
        )

    v.check("--read-only refuses a delete", guard)
    if o.project:

        def missing() -> None:
            run = v.cli(
                "jira", "issues", "get", "--issue-id-or-key", f"{o.project}-999999999"
            )
            assert run.code != 0 and len(run.err.splitlines()) > 1, (
                "no server reason shown"
            )

        v.check("404 shows the server's reason", missing)


def _no_warnings(run: Run) -> None:
    assert "does not match the contract" not in run.err, "contract warning on stderr"


# ------------------------------------------------------------------ write checks


def write_checks(v: Verifier) -> None:
    o = v.options

    def jira_issue() -> None:
        fields = {
            "project": {"key": o.project},
            "summary": TAG,
            "issuetype": {"name": o.issue_type},
        }
        made = expect(
            v.cli(
                "jira",
                "issues",
                "create",
                "--fields",
                json.dumps(fields),
                "--markdown",
                MARKDOWN,
                write=True,
            )
        ).json()
        key = made["key"]
        v.remember(f"issue {key}", "jira", "issues", "delete", "--issue-id-or-key", key)
        back = expect(
            v.cli(
                "jira",
                "issues",
                "get",
                "--issue-id-or-key",
                key,
                "--fields",
                "description",
                "--extract",
                "fields.description",
            )
        ).json()
        assert "print('ok')" in str(back) and "| a | b |" in str(back), (
            "Markdown changed"
        )
        expect(
            v.cli(
                "jira",
                "issue-comments",
                "add-comment",
                "--issue-id-or-key",
                key,
                "--markdown",
                "comment from the live verifier",
                write=True,
            )
        )

    def confluence_page() -> None:
        made = expect(
            v.cli(
                "confluence",
                "page",
                "create",
                "--space-id",
                o.space_id,
                "--title",
                TAG,
                "--markdown",
                MARKDOWN,
                write=True,
            )
        ).json()
        page = str(made["id"])
        v.remember(
            f"page {page} (purge)",
            "confluence",
            "page",
            "delete",
            "--id",
            page,
            "--purge",
        )
        v.remember(f"page {page}", "confluence", "page", "delete", "--id", page)
        back = expect(
            v.cli(
                "confluence",
                "page",
                "get",
                "--id",
                page,
                "--body-format",
                "atlas_doc_format",
                "--extract",
                "body.markdown.value",
            )
        ).json()
        assert "print('ok')" in str(back) and "| a | b |" in str(back), (
            "Markdown changed"
        )

    def sprints() -> str:
        jql = f"project = {o.project} ORDER BY Rank ASC"
        made = expect(
            v.cli("jira", "filters", "create", "--name", TAG, "--jql", jql, write=True)
        ).json()
        filter_id = str(made["id"])
        v.remember(
            f"filter {filter_id}", "jira", "filters", "delete", "--id", filter_id
        )
        board = expect(
            v.cli(
                "agile",
                "board",
                "create",
                "--name",
                TAG,
                "--type",
                "scrum",
                "--filter-id",
                filter_id,
                write=True,
            )
        ).json()
        board_id = str(board["id"])
        v.remember(
            f"board {board_id}", "agile", "board", "delete", "--board-id", board_id
        )
        for n in (1, 2):
            sprint = expect(
                v.cli(
                    "agile",
                    "sprint",
                    "create",
                    "--name",
                    f"{TAG} {n}",
                    "--origin-board-id",
                    board_id,
                    write=True,
                )
            ).json()
            v.remember(
                f"sprint {sprint['id']}",
                "agile",
                "sprint",
                "delete",
                "--sprint-id",
                str(sprint["id"]),
            )
        future = lines(
            expect(
                v.cli(
                    "agile",
                    "board",
                    "list-all-sprints",
                    "--board-id",
                    board_id,
                    "--state",
                    "future",
                    "--max-results",
                    "1",
                    "--all",
                    "-o",
                    "jsonl",
                )
            )
        )
        assert len(future) == 2, f"{len(future)} future sprints, expected 2"
        return "2 sprints over 2 pages"

    v.check("jira issue: Markdown round trip, comment", jira_issue)
    v.check("confluence page: Markdown round trip", confluence_page)
    v.check("agile sprints: --state, --all", sprints)


# ------------------------------------------------------------------ main


def banner(o: argparse.Namespace, writes: bool) -> None:
    print(f"codapact-atlassian live verify {STAMP}\n  site: {o.site}\n  cli:  {o.cli}")
    if not writes:
        print(
            "  mode: READ-ONLY (every call runs with --read-only; nothing is changed)\n"
        )
        return
    print(
        "  mode: WRITES. These are created, then deleted at the end (named "
        f'"{TAG}"):\n'
        f"    Jira project {o.project}: one issue (+ a comment); one filter, one scrum board,\n"
        "      two sprints on it\n"
        f"    Confluence space {o.space_id}: one page (deleted, then purged from the trash)\n"
    )


def confirmed(o: argparse.Namespace) -> bool:
    if o.confirm_writes is not None:
        if o.confirm_writes != o.project:
            sys.exit(
                f"--confirm-writes {o.confirm_writes} does not match --project {o.project}"
            )
        return True
    if not o.writes:
        return False
    if not sys.stdin.isatty():
        sys.exit(
            "--writes needs a terminal to confirm; use --confirm-writes KEY instead"
        )
    typed = input(f"Type the project key {o.project} to allow these writes: ").strip()
    if typed != o.project:
        sys.exit("not confirmed; nothing was changed")
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--site", required=True, help="https://TEAM.atlassian.net")
    parser.add_argument("--project", help="Jira project key for searches (and writes)")
    parser.add_argument(
        "--space-id", help="Confluence space ID for page checks (and writes)"
    )
    parser.add_argument(
        "--org-id", help="Atlassian organization ID for the Teams check"
    )
    parser.add_argument(
        "--profile", help="saved profile to use (default: the default one)"
    )
    parser.add_argument("--issue-type", default="Task")
    parser.add_argument(
        "--cli", default="uvx codapact-atlassian", help="how to run the CLI"
    )
    parser.add_argument("--writes", action="store_true", help="also run write checks")
    parser.add_argument(
        "--confirm-writes", metavar="KEY", help="unattended --writes for KEY"
    )
    o = parser.parse_args(argv)
    if (o.writes or o.confirm_writes is not None) and not (o.project and o.space_id):
        parser.error("write checks need --project and --space-id")
    wants = o.writes or o.confirm_writes is not None
    banner(o, wants)
    v = Verifier(o, writes=confirmed(o))
    try:
        read_checks(v)
        if v.writes:
            write_checks(v)
    except KeyboardInterrupt:
        print("\ninterrupted; cleaning up")
        v.clean()
        return 130
    finally:
        v.clean()
    failed = [n for n, outcome in v.results if outcome.startswith("FAIL")]
    report = ROOT / ".live" / f"verify-{STAMP}.md"
    report.parent.mkdir(exist_ok=True)
    rows = "\n".join(f"| {n} | {outcome} |" for n, outcome in v.results)
    mode = "writes" if v.writes else "read-only"
    report.write_text(
        f"# Live verify {STAMP} ({mode})\n\n| check | outcome |\n| - | - |\n{rows}\n"
    )
    print(
        f"\n{len(v.results) - len(failed)} passed, {len(failed)} failed; report: {report}"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
