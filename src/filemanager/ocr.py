from __future__ import annotations

from functools import cache
from importlib.util import find_spec
import logging
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from paddleocr import PaddleOCR

logger = logging.getLogger(__name__)

OCR_MISSING_MESSAGE = "Install filemanager with its ocr extra to read text in images."

IMAGE_SUFFIXES = {".bmp", ".jpeg", ".jpg", ".png", ".tif", ".tiff", ".webp"}

# Sources are indexed in parallel threads, but they share one model that can only do one prediction at a time.
_ocr_lock = Lock()

@cache
def is_ocr_installed() -> bool:
    """Whether the optional packages for reading text in images are installed. Does not import them, which is slow."""
    return all(find_spec(name) is not None for name in ("paddleocr", "paddle"))

@cache
def _get_ocr() -> PaddleOCR:
    # Importing paddleocr and loading the models takes seconds, so it only happens once an image needs it.
    from paddleocr import PaddleOCR

    return PaddleOCR(
        text_detection_model_name="PP-OCRv5_mobile_det",
        text_recognition_model_name="PP-OCRv5_mobile_rec",
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        enable_mkldnn=False,
    )

def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_SUFFIXES

def get_image_text(img_path: Path) -> str | None:
    """
    Returns the text found in an image, or None if it has no text or cannot be read.

    Raises if the OCR models cannot be loaded, for example when their first download fails.
    """
    with _ocr_lock:
        ocr = _get_ocr()
        try:
            result = ocr.predict(str(img_path))
        except Exception as error:
            # Broken images are common in real folders and should not stop the indexing.
            logger.warning("Could not read text from %s: %s", img_path, error)
            return None

    lines = [text for page in result for text in page["rec_texts"]]
    return "\n".join(lines) or None
