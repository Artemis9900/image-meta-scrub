"""Lossless metadata scrubbing, pixel verification and reporting.

Strategy by container:

* PNG: remove metadata chunks (text, XMP, EXIF, time, C2PA) without touching
  image data chunks.
* JPEG: remove APP1..APP15 and COM marker segments while preserving the
  original entropy-coded scans; pixels are therefore decoded identically.
* WebP: remove EXIF, XMP and C2PA RIFF chunks while preserving VP8/VP8L/ANMF
  chunks.
* BMP: Pillow decodes and re-saves the lossless bitmap.

Pillow is used for format detection, pixel decoding and verification.  No
``Image.getdata()`` call is made.
"""
from __future__ import annotations

import hashlib
import json
import struct
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image, UnidentifiedImageError

SUPPORTED_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
SUPPORTED_FORMATS = {"JPEG", "PNG", "BMP", "WEBP"}

PNG_METADATA_CHUNKS = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"caBX"}
WEBP_METADATA_CHUNKS = {b"EXIF", b"XMP ", b"C2PA"}

# Values that describe storage/color interpretation rather than provenance.
# They are intentionally excluded from "metadata keys" in reports.
STRUCTURAL_INFO_KEYS = {
    "jfif",
    "jfif_version",
    "jfif_unit",
    "jfif_density",
    "dpi",
    "gamma",
    "transparency",
    "loop",
    "background",
    "duration",
    "progressive",
    "progression",
    "adobe",
    "adobe_transform",
    "compression",
    "bits",
}


class ImageScrubError(Exception):
    """Base error for unsupported or malformed inputs."""


@dataclass
class ScrubResult:
    source: str
    output: str
    format: str
    size: list[int]
    mode: str
    bytes_before: int
    bytes_after: int
    metadata_before: list[str]
    metadata_after: list[str]
    removed_metadata: list[str]
    removed_segments: list[str]
    pixel_sha256_before: str
    pixel_sha256_after: str
    pixels_unchanged: bool
    status: str

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class BatchReport:
    source: str
    output: str
    recursive: bool
    total: int = 0
    succeeded: int = 0
    failed: int = 0
    all_pixels_unchanged: bool = True
    metadata_fields_removed: int = 0
    results: list[ScrubResult] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        data = asdict(self)
        data["results"] = [item.as_dict() for item in self.results]
        return data


def _open_image(path: Path) -> Image.Image:
    try:
        image = Image.open(path)
    except (UnidentifiedImageError, OSError) as exc:
        raise ImageScrubError(f"cannot open image: {path} ({exc})") from exc
    return image


def pixel_fingerprint(image: Image.Image) -> str:
    """Hash the decoded pixel data (and palette for P-mode images)."""
    digest = hashlib.sha256()
    digest.update(image.mode.encode("ascii"))
    digest.update(f"{image.width}x{image.height}".encode("ascii"))
    digest.update(image.tobytes())
    if image.mode == "P":
        palette = image.getpalette()
        if palette:
            digest.update(bytes(palette))
    return digest.hexdigest()


def metadata_keys(path: Path) -> list[str]:
    """Return sorted provenance-like metadata keys observed by Pillow."""
    with _open_image(path) as image:
        keys = {
            str(key)
            for key in image.info.keys()
            if str(key).lower() not in STRUCTURAL_INFO_KEYS
        }
        try:
            exif = image.getexif()
        except (AttributeError, OSError):
            exif = None
        if exif:
            keys.add("exif")
        return sorted(keys)


def inspect_image(path: Path) -> dict:
    """Describe an image without modifying it."""
    path = Path(path)
    if not path.exists():
        raise ImageScrubError(f"input does not exist: {path}")
    with _open_image(path) as image:
        fingerprint = pixel_fingerprint(image)
        return {
            "path": str(path),
            "format": image.format,
            "size": list(image.size),
            "mode": image.mode,
            "bytes": path.stat().st_size,
            "metadata_keys": metadata_keys(path),
            "pixel_sha256": fingerprint,
        }


def _scrub_png(data: bytes) -> tuple[bytes, list[str]]:
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ImageScrubError("not a PNG file")
    output = bytearray(data[:8])
    removed: list[str] = []
    pos = 8
    saw_iend = False
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        chunk_type = data[pos + 4 : pos + 8]
        end = pos + 12 + length
        if end > len(data):
            raise ImageScrubError("truncated PNG chunk")
        if chunk_type in PNG_METADATA_CHUNKS:
            removed.append(chunk_type.decode("latin-1").strip())
        else:
            output.extend(data[pos:end])
        pos = end
        if chunk_type == b"IEND":
            saw_iend = True
            break
    if not saw_iend:
        raise ImageScrubError("PNG has no IEND chunk")
    return bytes(output), removed


def _jpeg_marker_segment(data: bytes, pos: int) -> tuple[int, int]:
    """Read a marker at ``pos`` (which points at 0xFF).

    Returns ``(marker, end_position_of_marker_prefix)``.  Fill bytes between
    0xFF and the marker code are preserved.
    """
    if pos >= len(data) or data[pos] != 0xFF:
        raise ImageScrubError("invalid JPEG marker position")
    cursor = pos
    while cursor < len(data) and data[cursor] == 0xFF:
        cursor += 1
    if cursor >= len(data):
        raise ImageScrubError("truncated JPEG marker")
    return data[cursor], cursor + 1


def _scrub_jpeg(data: bytes) -> tuple[bytes, list[str]]:
    if not data.startswith(b"\xff\xd8"):
        raise ImageScrubError("not a JPEG file")
    output = bytearray(data[:2])
    removed: list[str] = []
    pos = 2
    saw_eoi = False
    while pos < len(data):
        start = pos
        marker, after_marker = _jpeg_marker_segment(data, pos)
        pos = after_marker
        if marker == 0xD9:  # EOI
            output.extend(data[start:pos])
            saw_eoi = True
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            output.extend(data[start:pos])
            continue
        if pos + 2 > len(data):
            raise ImageScrubError("truncated JPEG segment length")
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > len(data):
            raise ImageScrubError("invalid JPEG segment length")
        end = pos + seg_len
        if marker == 0xDA:  # SOS header, then entropy-coded data
            output.extend(data[start:end])
            pos = end
            while pos < len(data):
                byte = data[pos]
                if byte != 0xFF:
                    output.append(byte)
                    pos += 1
                    continue
                if pos + 1 >= len(data):
                    raise ImageScrubError("truncated JPEG entropy data")
                next_byte = data[pos + 1]
                if next_byte == 0x00 or 0xD0 <= next_byte <= 0xD7:
                    output.extend(data[pos : pos + 2])
                    pos += 2
                    continue
                break
            continue
        if 0xE1 <= marker <= 0xEF:
            removed.append(f"APP{marker - 0xE0}")
        elif marker == 0xFE:
            removed.append("COM")
        else:
            output.extend(data[start:end])
        pos = end
    if not saw_eoi:
        raise ImageScrubError("JPEG has no EOI marker")
    return bytes(output), removed


def _scrub_webp(data: bytes) -> tuple[bytes, list[str]]:
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ImageScrubError("not a WebP RIFF file")
    kept: list[tuple[bytes, bytes]] = []
    removed: list[str] = []
    pos = 12
    while pos + 8 <= len(data):
        fourcc = data[pos : pos + 4]
        size = struct.unpack("<I", data[pos + 4 : pos + 8])[0]
        end = pos + 8 + size + (size & 1)
        if end > len(data):
            raise ImageScrubError("truncated WebP chunk")
        payload = data[pos + 8 : pos + 8 + size]
        if fourcc in WEBP_METADATA_CHUNKS:
            removed.append(fourcc.decode("latin-1").strip())
        else:
            kept.append((fourcc, payload))
        pos = end
    if pos != len(data):
        raise ImageScrubError("trailing bytes after WebP chunks")

    # VP8X advertises feature presence.  Clear EXIF (0x08) and XMP (0x04)
    # bits after dropping those chunks so readers do not expect missing data.
    clear_mask = 0x08 | 0x04
    if any(name in {"EXIF", "XMP"} for name in removed):
        adjusted: list[tuple[bytes, bytes]] = []
        for fourcc, payload in kept:
            if fourcc == b"VP8X" and payload:
                payload = bytes([payload[0] & ~clear_mask]) + payload[1:]
            adjusted.append((fourcc, payload))
        kept = adjusted

    chunks = bytearray()
    for fourcc, payload in kept:
        chunks.extend(fourcc)
        chunks.extend(struct.pack("<I", len(payload)))
        chunks.extend(payload)
        if len(payload) & 1:
            chunks.append(0)
    rebuilt = b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WEBP" + bytes(chunks)
    return rebuilt, removed


def _pixel_copy(image: Image.Image) -> Image.Image:
    """Create a metadata-free image with the same decoded pixel payload."""
    copy = Image.frombytes(image.mode, image.size, image.tobytes())
    if image.mode == "P":
        palette = image.getpalette()
        if palette:
            copy.putpalette(palette)
    return copy


def _scrub_bmp(source: Path, target: Path) -> list[str]:
    with _open_image(source) as image:
        cleaned = _pixel_copy(image)
        cleaned.save(target, format="BMP")
    return ["BMP-header-metadata"]


def scrub_file(source: Path, target: Path) -> ScrubResult:
    """Scrub one image into ``target`` and verify decoded pixels are unchanged."""
    source = Path(source)
    target = Path(target)
    if not source.exists():
        raise ImageScrubError(f"input does not exist: {source}")
    if source.resolve() == target.resolve():
        raise ImageScrubError("source and output must be different paths")
    if source.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ImageScrubError(f"unsupported image suffix: {source.suffix}")

    target.parent.mkdir(parents=True, exist_ok=True)
    before_keys = metadata_keys(source)
    with _open_image(source) as image:
        image_format = image.format
        if image_format not in SUPPORTED_FORMATS:
            raise ImageScrubError(f"unsupported image format: {image_format}")
        size = list(image.size)
        mode = image.mode
        fingerprint_before = pixel_fingerprint(image)

    data = source.read_bytes()
    removed_segments: list[str]
    if image_format == "PNG":
        cleaned, removed_segments = _scrub_png(data)
        target.write_bytes(cleaned)
    elif image_format == "JPEG":
        cleaned, removed_segments = _scrub_jpeg(data)
        target.write_bytes(cleaned)
    elif image_format == "WEBP":
        cleaned, removed_segments = _scrub_webp(data)
        target.write_bytes(cleaned)
    else:  # BMP
        removed_segments = _scrub_bmp(source, target)

    with _open_image(target) as saved:
        fingerprint_after = pixel_fingerprint(saved)
    after_keys = metadata_keys(target)
    removed_keys = sorted(set(before_keys) - set(after_keys))
    pixels_unchanged = fingerprint_before == fingerprint_after
    status = "ok" if pixels_unchanged else "pixel-mismatch"
    return ScrubResult(
        source=str(source),
        output=str(target),
        format=str(image_format),
        size=size,
        mode=mode,
        bytes_before=len(data) if image_format != "BMP" else source.stat().st_size,
        bytes_after=target.stat().st_size,
        metadata_before=before_keys,
        metadata_after=after_keys,
        removed_metadata=removed_keys,
        removed_segments=removed_segments,
        pixel_sha256_before=fingerprint_before,
        pixel_sha256_after=fingerprint_after,
        pixels_unchanged=pixels_unchanged,
        status=status,
    )


def collect_images(folder: Path, recursive: bool = False) -> list[Path]:
    """Collect supported image files under ``folder`` in stable order."""
    folder = Path(folder)
    iterator: Iterable[Path] = folder.rglob("*") if recursive else folder.iterdir()
    return sorted(
        path
        for path in iterator
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
    )


def _default_output(source: Path) -> Path:
    if source.is_dir():
        return source.with_name(f"{source.name}-scrubbed")
    return source.with_name(f"{source.stem}.scrubbed{source.suffix}")


def scrub_path(
    source: Path,
    output: Path | None = None,
    recursive: bool = False,
) -> BatchReport:
    """Scrub a single image or a directory tree.

    Batch output preserves relative directory structure.  Output inside the
    source directory is rejected to avoid recursively reprocessing outputs.
    """
    source = Path(source)
    if not source.exists():
        raise ImageScrubError(f"input does not exist: {source}")
    target = Path(output) if output is not None else _default_output(source)

    if source.is_file():
        if target.exists() and target.is_dir():
            target = target / source.name
        elif output is None:
            target = target
        elif target.suffix == "":
            target = target / source.name
        result = scrub_file(source, target)
        report = BatchReport(
            source=str(source),
            output=str(target),
            recursive=False,
            total=1,
            succeeded=1,
            failed=0,
            all_pixels_unchanged=result.pixels_unchanged,
            metadata_fields_removed=len(result.removed_metadata),
            results=[result],
        )
        return report

    source_resolved = source.resolve()
    target_resolved = target.resolve()
    if target_resolved == source_resolved or target_resolved.is_relative_to(source_resolved):
        raise ImageScrubError("batch output directory must be outside the source directory")
    if target.exists() and not target.is_dir():
        raise ImageScrubError("batch output must be a directory")

    files = collect_images(source, recursive=recursive)
    if not files:
        raise ImageScrubError(f"no supported images found in: {source}")

    target.mkdir(parents=True, exist_ok=True)
    report = BatchReport(
        source=str(source), output=str(target), recursive=recursive, total=len(files)
    )
    for item in files:
        relative = item.relative_to(source)
        destination = target / relative
        try:
            result = scrub_file(item, destination)
        except Exception as exc:  # keep processing the rest of the batch
            report.failed += 1
            report.errors.append({"source": str(item), "error": str(exc)})
            continue
        report.results.append(result)
        if result.pixels_unchanged:
            report.succeeded += 1
        else:
            report.failed += 1
        report.all_pixels_unchanged = report.all_pixels_unchanged and result.pixels_unchanged
        report.metadata_fields_removed += len(result.removed_metadata)
    return report


def render_text(report: BatchReport) -> str:
    """Render a compact human-readable before/after report."""
    data = report.as_dict()
    lines = [
        f"Processed {data['total']} image(s): {data['succeeded']} ok, {data['failed']} failed",
        f"Pixels unchanged: {'yes' if data['all_pixels_unchanged'] else 'no'}",
        f"Metadata fields removed: {data['metadata_fields_removed']}",
    ]
    for result in data["results"]:
        removed = ", ".join(result["removed_metadata"]) or "none"
        lines.append(
            f"{result['status'].upper()} {Path(result['source']).name}: "
            f"{result['format']} {result['size'][0]}x{result['size'][1]}, "
            f"pixels={'unchanged' if result['pixels_unchanged'] else 'changed'}, "
            f"removed={removed}, bytes={result['bytes_before']}->{result['bytes_after']}"
        )
    for error in data["errors"]:
        lines.append(f"ERROR {Path(error['source']).name}: {error['error']}")
    return "\n".join(lines)


def report_to_markdown(report: BatchReport) -> str:
    """Render a Markdown before/after comparison table."""
    data = report.as_dict()
    lines = [
        "# Image Metadata Scrub Report",
        "",
        f"- Source: `{data['source']}`",
        f"- Output: `{data['output']}`",
        f"- Total: {data['total']}",
        f"- Succeeded: {data['succeeded']}",
        f"- Failed: {data['failed']}",
        f"- All pixels unchanged: {'yes' if data['all_pixels_unchanged'] else 'no'}",
        f"- Metadata fields removed: {data['metadata_fields_removed']}",
        "",
        "| Status | Source | Format | Size | Pixels | Metadata before | Metadata after | Removed | Bytes |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for result in data["results"]:
        before = ", ".join(result["metadata_before"]) or "none"
        after = ", ".join(result["metadata_after"]) or "none"
        removed = ", ".join(result["removed_metadata"]) or "none"
        lines.append(
            "| {status} | `{source}` | {fmt} | {w}x{h} | {pixels} | {before} | {after} | {removed} | {b1}→{b2} |".format(
                status=result["status"],
                source=Path(result["source"]).name,
                fmt=result["format"],
                w=result["size"][0],
                h=result["size"][1],
                pixels="unchanged" if result["pixels_unchanged"] else "changed",
                before=before,
                after=after,
                removed=removed,
                b1=result["bytes_before"],
                b2=result["bytes_after"],
            )
        )
    if data["errors"]:
        lines.extend(["", "## Errors", ""])
        for error in data["errors"]:
            lines.append(f"- `{error['source']}`: {error['error']}")
    return "\n".join(lines) + "\n"


def write_report(report: BatchReport, path: Path) -> None:
    """Write JSON or Markdown based on the report path suffix."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() in {".md", ".markdown"}:
        path.write_text(report_to_markdown(report), encoding="utf-8")
    else:
        path.write_text(
            json.dumps(report.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
