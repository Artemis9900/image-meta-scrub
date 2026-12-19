"""Command-line interface for image-meta-scrub."""
from __future__ import annotations

import json
from pathlib import Path

import click

from .core import ImageScrubError, inspect_image, render_text, scrub_path, write_report


@click.group()
def main() -> None:
    """Lossless image metadata scrubbing with pixel verification."""


@main.command("clean")
@click.argument("source", type=click.Path(exists=True, path_type=Path))
@click.option(
    "-o",
    "--output",
    "output_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Output file or directory (defaults to a sibling *.scrubbed / *-scrubbed path).",
)
@click.option("--recursive", is_flag=True, help="Recurse into subdirectories for batch input.")
@click.option(
    "--report",
    "report_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Write a before/after report (.json or .md).",
)
def clean_command(
    source: Path,
    output_path: Path | None,
    recursive: bool,
    report_path: Path | None,
) -> None:
    """Scrub metadata from SOURCE (one image or a directory)."""
    try:
        report = scrub_path(source, output_path, recursive=recursive)
        if report_path is not None:
            write_report(report, report_path)
    except ImageScrubError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(render_text(report))
    if not report.all_pixels_unchanged or report.failed:
        raise SystemExit(2)


@main.command("inspect")
@click.argument("image", type=click.Path(exists=True, path_type=Path))
def inspect_command(image: Path) -> None:
    """Print format, dimensions, metadata keys and pixel hash as JSON."""
    try:
        data = inspect_image(image)
    except ImageScrubError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":  # pragma: no cover
    main()
