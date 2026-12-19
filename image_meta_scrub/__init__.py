"""image_meta_scrub: lossless image metadata scrubbing.

The package initializer intentionally does not import :mod:`image_meta_scrub.cli`
so running ``python -m image_meta_scrub`` never emits a RuntimeWarning about a
module already being imported under another name.
"""
from .core import (
    BatchReport,
    ImageScrubError,
    ScrubResult,
    collect_images,
    inspect_image,
    scrub_file,
    scrub_path,
)

__all__ = [
    "BatchReport",
    "ImageScrubError",
    "ScrubResult",
    "collect_images",
    "inspect_image",
    "scrub_file",
    "scrub_path",
]
__version__ = "1.0.0"
