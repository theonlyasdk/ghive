"""Cached GitHub avatar widget with an initials fallback."""

import hashlib
import io
import threading
import tkinter as tk
import urllib.request
from typing import Dict, Optional

try:
    from PIL import Image, ImageTk
except ImportError:
    Image = ImageTk = None

_AVATAR_CACHE: Dict[str, Optional[bytes]] = {}
_CACHE_LOCK = threading.Lock()
_MISSING = object()
_PALETTE = (
    "#0969da",
    "#1a7f37",
    "#8250df",
    "#bf3989",
    "#9a6700",
    "#cf222e",
    "#0550ae",
    "#116329",
)


class Avatar(tk.Canvas):
    """Small circular GitHub avatar that falls back to colored initials."""

    def __init__(
        self,
        parent: tk.Widget,
        login: str,
        size: int = 32,
        background: str = "#f6f8fa",
        **kwargs,
    ):
        super().__init__(
            parent,
            width=size,
            height=size,
            highlightthickness=0,
            bd=0,
            background=background,
            **kwargs,
        )
        self.login = (login or "").strip()
        self.size = size
        self._photo: Optional[tk.PhotoImage] = None

        self._draw_fallback()
        if self.login:
            self._load_avatar()

    def _initials(self) -> str:
        name = self.login
        if name.lower().endswith("[bot]"):
            name = name[:-5]
        parts = [part for part in name.replace("-", " ").replace("_", " ").split() if part]
        if not parts:
            return "?"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[1][0]).upper()

    def _color(self) -> str:
        digest = hashlib.md5(self.login.lower().encode("utf-8")).hexdigest()
        return _PALETTE[int(digest, 16) % len(_PALETTE)]

    def _draw_fallback(self) -> None:
        self.delete("all")
        self.create_oval(0, 0, self.size - 1, self.size - 1, fill=self._color(), outline="")
        self.create_text(
            self.size / 2,
            self.size / 2,
            text=self._initials(),
            fill="#ffffff",
            font=("Segoe UI", max(8, self.size // 3), "bold"),
        )

    def _load_avatar(self) -> None:
        with _CACHE_LOCK:
            cached = _AVATAR_CACHE.get(self.login, _MISSING)
        if cached is not _MISSING:
            if cached:
                self._apply_avatar(cached)
            return

        def worker():
            data = None
            try:
                url = f"https://github.com/{self.login}.png?size={self.size * 2}"
                request = urllib.request.Request(url, headers={"User-Agent": "ghive/1.0"})
                with urllib.request.urlopen(request, timeout=10) as response:
                    data = response.read(2 * 1024 * 1024)
            except Exception:
                data = None
            with _CACHE_LOCK:
                _AVATAR_CACHE[self.login] = data
            if data:
                try:
                    self.after(0, lambda: self._apply_avatar(data))
                except Exception:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    def _apply_avatar(self, data: bytes) -> None:
        if not self.winfo_exists():
            return
        photo = None
        try:
            if Image is not None:
                image = Image.open(io.BytesIO(data)).convert("RGBA")
                image = image.resize((self.size, self.size), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(image, master=self)
            else:
                photo = tk.PhotoImage(data=data, master=self)
                factor = max(1, (photo.width() + self.size - 1) // self.size)
                if factor > 1:
                    photo = photo.subsample(factor, factor)
        except Exception:
            photo = None

        if photo is None:
            return
        self._photo = photo
        self.delete("all")
        self.create_image(self.size / 2, self.size / 2, image=photo)
