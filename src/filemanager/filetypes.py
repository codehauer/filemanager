"""Sorts files into types like pictures or videos by their file extension."""

from pathlib import PurePath

OTHER = "Other"

FILE_TYPES: dict[str, str] = {
    "Pictures": "arw avif bmp cr2 cr3 dng gif heic heif ico jpeg jpg nef orf png psd raf raw rw2 svg tif tiff webp xcf",
    # .ts and .mts are listed as source code, since TypeScript is far more common than MPEG transport streams.
    "Videos": "3gp avi flv m2ts m4v mkv mov mp4 mpeg mpg ogv vob webm wmv",
    "Audio": "aac aif aiff au flac m4a mid midi mp3 oga ogg opus wav wma",
    "PDFs": "pdf",
    "Text documents": "doc docm docx dot dotx log md odt pages rst rtf tex txt",
    "Spreadsheets": "csv numbers ods tsv xls xlsm xlsx",
    "Presentations": "key odp pps ppsx ppt pptx",
    "E-books": "azw azw3 epub fb2 mobi",
    "Archives": "7z bz2 deb gz iso jar nupkg rar rpm tar tgz whl xz zip zst",
    "Source code": (
        "bat c cc cjs cmd cpp cs css cts ejs go gradle h haml hpp htm html java js jsx kt less lua mjs mts php pl "
        "ps1 pxd py pyi pyx r rb rs sass scala scss sh sql swift ts tsx vue"
    ),
    "Data and settings": "cfg conf config db ini json lock map properties sqlite toml xml yaml yml",
    "Programs": "a apk appimage class dll dylib exe lib msi o pdb pyc pyd so",
}

_TYPE_BY_SUFFIX = {f".{extension}": name for name, extensions in FILE_TYPES.items() for extension in extensions.split()}

def get_suffix(path: str) -> str:
    """The extension of a file in lower case, like ".jpg". Empty if it has none."""
    return PurePath(path).suffix.lower()

def get_file_type(path: str) -> str:
    """The type of a file, one of the names in FILE_TYPES or OTHER."""
    return _TYPE_BY_SUFFIX.get(get_suffix(path), OTHER)
