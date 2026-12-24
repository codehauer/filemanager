"""Minimal type stub for paddleocr, which ships no type information. Covers only what filemanager uses."""

from typing import TypedDict

class _OCRResult(TypedDict):
    # The real result holds more keys, add them here when they are needed.
    rec_texts: list[str]
    rec_scores: list[float]

class PaddleOCR:
    def __init__(
        self,
        *,
        text_detection_model_name: str | None = None,
        text_recognition_model_name: str | None = None,
        use_doc_orientation_classify: bool | None = None,
        use_doc_unwarping: bool | None = None,
        use_textline_orientation: bool | None = None,
        enable_mkldnn: bool = ...,
    ) -> None: ...
    def predict(self, input: str) -> list[_OCRResult]: ...
