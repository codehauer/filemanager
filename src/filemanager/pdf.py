import logging
from pathlib import Path
from threading import Lock

from pypdfium2 import PdfDocument

logger = logging.getLogger(__name__)

# PDFium is not thread-safe, not even for different documents, but sources are indexed in parallel threads.
_pdf_lock = Lock()

def is_pdf(path: Path) -> bool:
    return path.suffix.lower() == ".pdf"

def get_pdf_text(pdf_path: Path) -> str | None:
    """
    Returns the text of all pages of a PDF, or None if it has no text or cannot be read.

    Only text stored in the PDF is found. Scanned pages are images and count as having no text.
    """
    try:
        with _pdf_lock:
            pages = _read_pages(pdf_path)
    except Exception as error:
        # Broken or password protected PDFs should not stop the indexing.
        logger.warning("Could not read text from %s: %s", pdf_path, error)
        return None

    return "\n\n".join(page for page in pages if page) or None

def _read_pages(pdf_path: Path) -> list[str]:
    """Must be called with the lock held. Closes everything itself, so nothing is cleaned up later outside of the lock."""
    pages: list[str] = []
    with PdfDocument(pdf_path) as document:
        for index in range(len(document)):
            page = document[index]
            text_page = page.get_textpage()
            text = text_page.get_text_bounded().replace("\r\n", "\n")
            # PDFium marks words that are hyphenated at the end of a line with \x02. Join them, so they can be searched.
            pages.append(text.replace("\x02", "").strip())
            text_page.close()
            page.close()
    return pages
