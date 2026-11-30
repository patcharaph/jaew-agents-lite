"""Local file storage for uploaded and generated images.

Files are stored under `settings.media_dir` and referenced by a relative key such as
`uploads/ab12.jpg`. `resolve` refuses keys that escape the media directory.
"""

from __future__ import annotations

import uuid
from pathlib import Path


class MediaStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def save(self, folder: str, data: bytes, ext: str) -> str:
        ext = ext.lower().lstrip(".")
        if not ext.isalnum() or len(ext) > 5:
            ext = "bin"
        key = f"{folder}/{uuid.uuid4().hex}.{ext}"
        path = self.resolve(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def read(self, key: str) -> bytes:
        return self.resolve(key).read_bytes()

    def resolve(self, key: str) -> Path:
        root = self.root.resolve()
        path = (root / key).resolve()
        if not path.is_relative_to(root):
            raise ValueError("media key escapes media dir")
        return path
