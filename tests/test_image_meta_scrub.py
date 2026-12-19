from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from click.testing import CliRunner
from PIL import ExifTags
from PIL import Image, PngImagePlugin

from image_meta_scrub.cli import main
from image_meta_scrub.core import (
    ImageScrubError,
    collect_images,
    inspect_image,
    pixel_fingerprint,
    scrub_file,
    scrub_path,
)

ROOT = Path(__file__).resolve().parents[1]


def make_png(path: Path, color=(120, 60, 200)) -> None:
    image = Image.new("RGB", (12, 8), color)
    info = PngImagePlugin.PngInfo()
    info.add_text("Description", "AI generated sample")
    info.add_text("Comment", "private note")
    image.save(path, format="PNG", pnginfo=info)


def make_jpeg(path: Path, color=(40, 120, 220)) -> None:
    image = Image.new("RGB", (16, 12), color)
    exif = Image.Exif()
    exif[0x010E] = "AI generated sample"
    exif[0x010F] = "Synthetic Camera"
    image.save(path, format="JPEG", quality=92, exif=exif, comment=b"private comment")


def make_webp(path: Path, color=(10, 160, 90)) -> None:
    image = Image.new("RGB", (14, 10), color)
    exif = Image.Exif()
    exif[0x010E] = "AI generated sample"
    image.save(path, format="WEBP", lossless=True, exif=exif)


def make_bmp(path: Path, color=(200, 80, 30)) -> None:
    Image.new("RGB", (9, 7), color).save(path, format="BMP")


def png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    chunks = []
    pos = 8
    while pos + 12 <= len(data):
        length = int.from_bytes(data[pos : pos + 4], "big")
        kind = data[pos + 4 : pos + 8]
        chunks.append((kind, data[pos + 8 : pos + 8 + length]))
        pos += 12 + length
        if kind == b"IEND":
            break
    return chunks


def test_png_metadata_removed_and_pixels_match(tmp_path: Path):
    source = tmp_path / "photo.png"
    target = tmp_path / "clean.png"
    make_png(source)
    assert inspect_image(source)["metadata_keys"]
    result = scrub_file(source, target)
    assert result.pixels_unchanged is True
    assert result.metadata_after == []
    assert "Description" in result.removed_metadata
    assert "Comment" in result.removed_metadata
    assert result.pixel_sha256_before == result.pixel_sha256_after


def test_png_idat_payload_is_not_reencoded(tmp_path: Path):
    source = tmp_path / "photo.png"
    target = tmp_path / "clean.png"
    make_png(source)
    scrub_file(source, target)
    before_idat = [payload for kind, payload in png_chunks(source.read_bytes()) if kind == b"IDAT"]
    after_idat = [payload for kind, payload in png_chunks(target.read_bytes()) if kind == b"IDAT"]
    assert before_idat == after_idat
    assert before_idat


def test_jpeg_metadata_removed_and_pixels_match(tmp_path: Path):
    source = tmp_path / "photo.jpg"
    target = tmp_path / "clean.jpg"
    make_jpeg(source)
    before = inspect_image(source)
    assert "exif" in before["metadata_keys"] or "comment" in before["metadata_keys"]
    result = scrub_file(source, target)
    assert result.pixels_unchanged is True
    assert result.metadata_after == []
    assert result.removed_metadata
    assert "APP1" in result.removed_segments
    assert "COM" in result.removed_segments
    assert Image.open(target).size == (16, 12)


def test_jpeg_scan_payload_is_preserved(tmp_path: Path):
    source = tmp_path / "photo.jpg"
    target = tmp_path / "clean.jpg"
    make_jpeg(source)
    scrub_file(source, target)
    before = source.read_bytes()
    after = target.read_bytes()
    assert before[before.index(b"\xff\xda") :] == after[after.index(b"\xff\xda") :]


def test_webp_metadata_removed_without_touching_pixels(tmp_path: Path):
    source = tmp_path / "photo.webp"
    target = tmp_path / "clean.webp"
    make_webp(source)
    result = scrub_file(source, target)
    assert result.pixels_unchanged is True
    assert result.metadata_after == []
    assert result.removed_metadata
    assert "exif" in result.removed_metadata


def test_webp_vp8x_exif_flag_is_cleared(tmp_path: Path):
    source = tmp_path / "photo.webp"
    target = tmp_path / "clean.webp"
    make_webp(source)
    scrub_file(source, target)
    raw = target.read_bytes()
    pos = 12
    vp8x_flags = None
    while pos + 8 <= len(raw):
        fourcc = raw[pos : pos + 4]
        size = int.from_bytes(raw[pos + 4 : pos + 8], "little")
        if fourcc == b"VP8X":
            vp8x_flags = raw[pos + 8]
            break
        pos += 8 + size + (size & 1)
    assert vp8x_flags is not None
    assert vp8x_flags & 0x08 == 0


def test_bmp_scrub_keeps_pixels(tmp_path: Path):
    source = tmp_path / "photo.bmp"
    target = tmp_path / "clean.bmp"
    make_bmp(source)
    result = scrub_file(source, target)
    assert result.pixels_unchanged is True
    assert result.format == "BMP"
    assert Image.open(target).getpixel((0, 0)) == (200, 80, 30)


def test_pixel_fingerprint_distinguishes_pixels():
    first = Image.new("RGB", (2, 2), (1, 2, 3))
    second = Image.new("RGB", (2, 2), (1, 2, 4))
    assert pixel_fingerprint(first) != pixel_fingerprint(second)


def test_scrub_file_rejects_same_path(tmp_path: Path):
    source = tmp_path / "photo.png"
    make_png(source)
    try:
        scrub_file(source, source)
    except ImageScrubError as exc:
        assert "different" in str(exc)
    else:
        raise AssertionError("same-path scrub should fail")


def test_scrub_file_rejects_unsupported_suffix(tmp_path: Path):
    source = tmp_path / "file.gif"
    Image.new("RGB", (2, 2)).save(source, format="GIF")
    try:
        scrub_file(source, tmp_path / "out.gif")
    except ImageScrubError as exc:
        assert "unsupported" in str(exc)
    else:
        raise AssertionError("GIF input should be rejected")


def test_collect_images_recursive(tmp_path: Path):
    (tmp_path / "sub").mkdir()
    make_png(tmp_path / "a.png")
    make_jpeg(tmp_path / "sub" / "b.jpg")
    (tmp_path / "note.txt").write_text("x", encoding="utf-8")
    assert [p.name for p in collect_images(tmp_path)] == ["a.png"]
    assert [p.name for p in collect_images(tmp_path, recursive=True)] == ["a.png", "b.jpg"]


def test_batch_preserves_relative_structure_and_report(tmp_path: Path):
    source = tmp_path / "input"
    (source / "nested").mkdir(parents=True)
    make_png(source / "a.png")
    make_jpeg(source / "nested" / "b.jpg")
    output = tmp_path / "output"
    report = scrub_path(source, output, recursive=True)
    assert report.total == 2
    assert report.succeeded == 2
    assert report.failed == 0
    assert report.all_pixels_unchanged is True
    assert (output / "a.png").exists()
    assert (output / "nested" / "b.jpg").exists()
    data = report.as_dict()
    assert data["metadata_fields_removed"] >= 3
    assert all(item["pixels_unchanged"] for item in data["results"])


def test_batch_rejects_output_inside_source(tmp_path: Path):
    source = tmp_path / "input"
    source.mkdir()
    make_png(source / "a.png")
    try:
        scrub_path(source, source / "out")
    except ImageScrubError as exc:
        assert "outside" in str(exc)
    else:
        raise AssertionError("nested output should be rejected")


def test_batch_records_failures_and_continues(tmp_path: Path):
    source = tmp_path / "input"
    source.mkdir()
    make_png(source / "good.png")
    (source / "bad.png").write_bytes(b"not a png")
    report = scrub_path(source, tmp_path / "output")
    assert report.total == 2
    assert report.succeeded == 1
    assert report.failed == 1
    assert report.errors and "bad.png" in report.errors[0]["source"]
    assert (tmp_path / "output" / "good.png").exists()


def test_clean_command_json_and_markdown_reports(tmp_path: Path):
    source = tmp_path / "input"
    source.mkdir()
    make_png(source / "a.png")
    output = tmp_path / "out"
    json_report = tmp_path / "report.json"
    md_report = tmp_path / "report.md"
    runner = CliRunner()
    result = runner.invoke(
        main,
        ["clean", str(source), "-o", str(output), "--report", str(json_report)],
    )
    assert result.exit_code == 0, result.output
    assert "Pixels unchanged: yes" in result.output
    payload = json.loads(json_report.read_text(encoding="utf-8"))
    assert payload["total"] == 1
    assert payload["results"][0]["pixels_unchanged"] is True

    result = runner.invoke(
        main,
        ["clean", str(source), "-o", str(output), "--report", str(md_report)],
    )
    assert result.exit_code == 0, result.output
    md = md_report.read_text(encoding="utf-8")
    assert "# Image Metadata Scrub Report" in md
    assert "| ok | `a.png` |" in md


def test_inspect_command_outputs_json(tmp_path: Path):
    source = tmp_path / "a.png"
    make_png(source)
    result = CliRunner().invoke(main, ["inspect", str(source)])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload["format"] == "PNG"
    assert payload["size"] == [12, 8]
    assert payload["metadata_keys"]


def test_clean_command_empty_directory_fails(tmp_path: Path):
    result = CliRunner().invoke(main, ["clean", str(tmp_path), "-o", str(tmp_path.parent / "x")])
    assert result.exit_code != 0
    assert "no supported images" in result.output


def test_clean_command_single_file_default_output(tmp_path: Path):
    source = tmp_path / "photo.png"
    make_png(source)
    result = CliRunner().invoke(main, ["clean", str(source)])
    assert result.exit_code == 0, result.output
    target = tmp_path / "photo.scrubbed.png"
    assert target.exists()
    assert "photo.png" in result.output


def test_help_command():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "metadata" in result.output.lower()


def test_module_entry_matches_script_name():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    assert "clean" in result.output


def test_module_entry_has_no_runtime_warning():
    result = subprocess.run(
        [sys.executable, "-W", "error::RuntimeWarning", "-m", "image_meta_scrub", "--help"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "metadata" in result.stdout.lower()
