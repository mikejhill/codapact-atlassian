"""Markdown in, Markdown out for every Atlassian product the coda covers.

Jira and Confluence store rich text as Atlassian Document Format (ADF). With
``--doc-format markdown`` (the default; ``ATLASSIAN_DOC_FORMAT`` sets it too):

* Jira (``jira``, ``agile`` and ``service-desk`` commands): a Markdown string in an issue's
  rich-text fields, a comment ``body`` or a worklog ``comment`` is sent as ADF; every ADF
  document in a response comes back as Markdown (adflux's Jira profile).
* Confluence (``confluence`` commands): a ``body`` given as a Markdown string, or as
  ``{"representation": "markdown", "value": ...}``, is sent as ``atlas_doc_format``;
  commands that take ``--body-format`` ask for ADF unless told otherwise; ADF bodies in a
  response come back as ``{"representation": "markdown", "value": ...}`` under
  ``markdown`` (adflux's Confluence profile: macros, emoticons, layouts).

``--markdown TEXT|@FILE|@-`` sets the rich text of the command: a Jira issue description,
comment or worklog, or a Confluence page, blog post or comment body. ``--doc-format adf``
sends and returns ADF unchanged. ``uvx adflux syntax`` documents the dialect.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any

from adflux import AdfluxError, to_markdown
from adflux import to_adf as _to_adf
from codapact.runtime.errors import ValidationError

JIRA = "jira"
CONFLUENCE = "confluence"
ADF = "atlas_doc_format"
CHOICES = ("markdown", "adf")


def to_adf(markdown: str, profile: str) -> dict[str, Any]:
    """Markdown to ADF; Markdown adflux cannot read is a usage error, not a crash."""
    try:
        return _to_adf(markdown, profile)
    except AdfluxError as error:
        raise usage(f"cannot convert the Markdown: {error}") from None


def _markdown(value: Any, profile: str) -> Any:
    """ADF (a document or its JSON text) to Markdown; ``value`` back if it is not ADF."""
    try:
        return to_markdown(value, profile)
    except AdfluxError:
        return value  # doc-shaped JSON that is not ADF (an entity property, say)


def _bare_adf(value: Any) -> bool:
    return isinstance(value, dict) and value.get("type") == "doc" and isinstance(value.get("content"), list)


def usage(message: str) -> ValidationError:
    """An input error the CLI reports as a usage error (exit 2, structured with JSON)."""
    return ValidationError("--markdown", message)


# ---------------------------------------------------------------- Jira


def is_adf(value: Any) -> bool:
    """Whether ``value`` is an ADF document."""
    return (
        isinstance(value, dict)
        and value.get("type") == "doc"
        and isinstance(value.get("content"), list)
        and "version" in value
    )


def to_wire(value: Any, path: tuple[str, ...]) -> Any:
    """Convert the Markdown string at ``path`` (``*``: each list item) to ADF.

    Only that exact place changes; a value already ADF, or not a string, is left alone.
    """
    if not path:
        return to_adf(value, JIRA) if isinstance(value, str) else value
    key, rest = path[0], path[1:]
    if key == "*":
        return [to_wire(v, rest) for v in value] if isinstance(value, list) else value
    if isinstance(value, dict) and key in value:
        return {**value, key: to_wire(value[key], rest)}
    return value


def from_wire(value: Any) -> Any:
    """Convert every ADF document in ``value`` to Markdown, recursively."""
    if is_adf(value):
        return _markdown(value, JIRA)
    if isinstance(value, dict):
        return {k: from_wire(v) for k, v in value.items()}
    if isinstance(value, list):
        return [from_wire(v) for v in value]
    return value


# Operations whose request bodies carry ADF. Elsewhere ``description`` and friends are
# plain strings (project, field and scheme descriptions), so they are left alone.
SLOTS: dict[str, tuple[str, ...]] = {
    "create_issue": ("fields", "description"),
    "edit_issue": ("fields", "description"),
    "add_comment": ("body",),
    "update_comment": ("body",),
    "add_worklog": ("comment",),
    "update_worklog": ("comment",),
}
# Where each operation's request body carries ADF (paths below ``body``; ``*`` is each
# item of a list). ``fields`` and ``update`` are free-form maps keyed by Jira field id.
ISSUE_PATHS: tuple[tuple[str, ...], ...] = (
    ("fields", "description"),
    ("fields", "environment"),
    ("update", "description", "*", "set"),
    ("update", "environment", "*", "set"),
    ("update", "comment", "*", "add", "body"),
    ("update", "worklog", "*", "add", "comment"),
)
RICH_TEXT: dict[str, tuple[tuple[str, ...], ...]] = {
    "create_issue": ISSUE_PATHS,
    "edit_issue": ISSUE_PATHS,
    "do_transition": ISSUE_PATHS,
    # the Python field name or Jira's own: the hook runs before the body is encoded
    "create_issues": tuple(
        (name, "*", *path) for name in ("issue_updates", "issueUpdates") for path in ISSUE_PATHS
    ),
    "add_comment": (("body",),),
    "update_comment": (("body",),),
    "add_worklog": (("comment",),),
    "update_worklog": (("comment",),),
    "link_issues": (("comment", "body"),),
}




# ---------------------------------------------------------------- Confluence


def _confluence_body(markdown: str) -> dict[str, str]:
    return {"representation": ADF, "value": json.dumps(to_adf(markdown, CONFLUENCE), ensure_ascii=False)}


def confluence_to_wire(value: Any, key: str | None = None) -> Any:
    """Convert Markdown bodies to ADF bodies, recursively."""
    if key == "body" and isinstance(value, str):
        return _confluence_body(value)
    if isinstance(value, dict):
        if value.get("representation") == "markdown" and isinstance(value.get("value"), str):
            return _confluence_body(value["value"])
        return {k: confluence_to_wire(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [confluence_to_wire(v, key) for v in value]
    return value


def confluence_from_wire(value: Any) -> Any:
    """Convert ADF bodies (and bare ADF documents) in ``value`` to Markdown, recursively."""
    if _bare_adf(value):
        return _markdown(value, CONFLUENCE)
    if isinstance(value, dict):
        if value.get("representation") == ADF and isinstance(value.get("value"), str) and value["value"]:
            return {**value, "representation": "markdown", "value": _markdown(value["value"], CONFLUENCE)}
        out: dict[str, Any] = {}
        for k, v in value.items():
            converted = confluence_from_wire(v)
            if k == ADF and isinstance(converted, dict) and converted.get("representation") == "markdown":
                out["markdown"] = converted
            else:
                out[k] = converted
        return out
    if isinstance(value, list):
        return [confluence_from_wire(v) for v in value]
    return value


# ---------------------------------------------------------------- dispatch


def product(operation: Any) -> str:
    """``confluence`` for Confluence commands, ``jira`` for the rest (Jira, Agile, JSM)."""
    namespace = tuple(getattr(operation, "namespace", ()) or ())
    return CONFLUENCE if namespace[:1] == (CONFLUENCE,) else JIRA


def jira_name(operation: Any) -> str:
    """The operation's Jira name (a name Confluence also has is ``jira_``-prefixed)."""
    return str(getattr(operation, "name", "")).removeprefix("jira_")


class MarkdownHook:
    """Call hook that converts rich text between Markdown and ADF."""

    def __init__(self, markdown: str | None = None) -> None:
        self.markdown = markdown

    def before(self, operation: Any, arguments: dict[str, Any]) -> dict[str, Any]:
        if product(operation) == CONFLUENCE:
            return self._confluence(operation, arguments)
        return self._jira(operation, arguments)

    def _jira(self, operation: Any, arguments: dict[str, Any]) -> dict[str, Any]:
        name = jira_name(operation)
        if self.markdown is not None:
            path = SLOTS.get(name) if tuple(getattr(operation, "namespace", ()))[:1] == ("jira",) else None
            if path is None:
                raise usage(
                    "is for Jira issues, comments and worklogs, and Confluence pages, blog posts and comments"
                )
            body = arguments.get("body")
            if body is not None and not isinstance(body, dict):
                raise usage("needs a JSON object body")
            request = dict(body or {})
            target = request
            for key in path[:-1]:
                inner = target.get(key)
                if inner is not None and not isinstance(inner, dict):
                    raise usage(f"needs --{key.replace('_', '-')} to be a JSON object")
                target[key] = dict(inner or {})
                target = target[key]
            target[path[-1]] = self.markdown
            arguments = {**arguments, "body": request}
        paths = RICH_TEXT.get(name, ()) if tuple(getattr(operation, "namespace", ()))[:1] == ("jira",) else ()
        body = arguments.get("body")
        if not paths or not isinstance(body, dict):
            return arguments
        for path in paths:
            body = to_wire(body, path)
        return {**arguments, "body": body}

    def _confluence(self, operation: Any, arguments: dict[str, Any]) -> dict[str, Any]:
        if self.markdown is not None:
            request = arguments.get("body")
            if not isinstance(request, dict):
                raise usage("is for commands that send a page, blog post or comment body")
            arguments = {**arguments, "body": {**request, "body": self.markdown}}
        out = {k: confluence_to_wire(v) if isinstance(v, dict | list) else v for k, v in arguments.items()}
        names = {p.name for p in getattr(operation, "params", ())}
        if "body_format" in names and out.get("body_format") is None:
            out["body_format"] = ADF
        return out

    def after(self, operation: Any, result: Any) -> Any:
        if product(operation) == CONFLUENCE:
            return confluence_from_wire(result)
        return from_wire(result)


class Extension:
    """``cli.extensions`` entry: the ``--doc-format`` option."""

    def __init__(self, runtime: Any) -> None:
        self.prefix = getattr(runtime, "env_prefix", "ATLASSIAN")

    def add_options(self, group: argparse._ArgumentGroup, hidden: bool) -> None:
        group.add_argument(
            "--doc-format",
            choices=CHOICES,
            default=argparse.SUPPRESS,
            help=argparse.SUPPRESS
            if hidden
            else f"rich text as markdown (default) or raw adf JSON (env {self.prefix}_DOC_FORMAT)",
        )
        group.add_argument(
            "--markdown",
            metavar="TEXT|@FILE|@-",
            default=argparse.SUPPRESS,
            help=argparse.SUPPRESS
            if hidden
            else "rich text to send as Markdown (text, @file, @- for stdin): a Jira issue description, "
            "comment or worklog, or a Confluence page, blog post or comment body",
        )

    def format(self, args: argparse.Namespace) -> str:
        chosen = getattr(args, "doc_format", None) or os.environ.get(f"{self.prefix}_DOC_FORMAT") or "markdown"
        if chosen not in CHOICES:
            raise ValidationError("--doc-format", f"{self.prefix}_DOC_FORMAT must be markdown or adf")
        return chosen

    def hooks(self, args: argparse.Namespace) -> list[Any]:
        markdown = _read(getattr(args, "markdown", None))
        if self.format(args) != "markdown":
            if markdown is not None:
                raise usage("needs --doc-format markdown")
            return []
        return [MarkdownHook(markdown)]

    def notes(self) -> list[str]:
        return [
            (
                "Rich text is Markdown in and out: Jira issue descriptions, comments and "
                "worklogs, and Confluence bodies (returned as body.markdown.value). "
                "--markdown TEXT|@file|@- sets it; --doc-format adf sends and returns ADF JSON. "
                "Dialect: uvx adflux syntax; Confluence macros: uvx adflux macros NAME."
            ),
        ]


def _read(value: str | None) -> str | None:
    if value is None:
        return None
    if value == "@-":
        import sys

        try:  # UTF-8 like @file, whatever the console's code page
            return sys.stdin.buffer.read().decode("utf-8")
        except UnicodeError as error:
            raise usage(f"stdin is not UTF-8: {error}") from None
    if value.startswith("@"):
        from pathlib import Path

        try:
            return Path(value[1:]).read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            raise usage(f"cannot read {value[1:]}: {getattr(error, 'strerror', None) or error}") from None
    return value


def extension(runtime: Any) -> Extension:
    """Factory named in ``cli.extensions``."""
    return Extension(runtime)
