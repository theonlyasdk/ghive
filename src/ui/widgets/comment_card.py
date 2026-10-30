"""GitHub-style comment card widget for issues and pull requests."""

import platform
import tkinter as tk
from datetime import datetime, timezone
from typing import Callable, Optional

from ui.widgets.avatar import Avatar
from ui.widgets.markdown_text import MarkdownText


_ASSOCIATION_BADGES = {
    "OWNER": "Owner",
    "MEMBER": "Member",
    "COLLABORATOR": "Collaborator",
    "CONTRIBUTOR": "Contributor",
    "FIRST_TIMER": "First timer",
    "FIRST_TIME_CONTRIBUTOR": "First-time contributor",
}


def author_badge(
    author: str,
    association: Optional[str] = None,
    opener: str = "",
    repo_owner: str = "",
    is_opener: bool = False,
) -> Optional[str]:
    """Resolve a GitHub-style badge for an issue/comment author."""
    login = (author or "").strip()
    if "[bot]" in login.lower() or login.lower().endswith("-bot"):
        return "Bot"

    label = _ASSOCIATION_BADGES.get((association or "").upper())
    if label:
        return label

    if is_opener:
        return "Owner" if login == repo_owner else "Author"
    if login == repo_owner:
        return "Owner"
    if login == opener:
        return "Author"
    return None


def format_timestamp(value: str) -> str:
    """Format an ISO timestamp as a friendly relative or absolute date."""
    if not value:
        return ""
    raw = str(value).strip()
    parsed: Optional[datetime] = None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        return raw.replace("T", " ")

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    seconds = max(0, int((datetime.now(timezone.utc) - parsed).total_seconds()))

    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    if seconds < 86400:
        return f"{seconds // 3600} hr ago"
    if seconds < 7 * 86400:
        days = seconds // 86400
        return f"{days} day{'s' if days != 1 else ''} ago"

    date_text = parsed.strftime("%b %d").replace(" 0", " ")
    return f"{date_text}, {parsed.year}"


def was_edited(payload: dict, use_updated_at: bool = False) -> bool:
    """Return True when a payload indicates the content was edited."""
    if not isinstance(payload, dict):
        return False
    if payload.get("includesCreatedEdit") or payload.get("lastEditedAt"):
        return True
    if use_updated_at:
        updated = payload.get("updatedAt")
        created = payload.get("createdAt")
        return bool(updated and created and updated != created)
    return False


class CommentCard(tk.Frame):
    """Card container representing a single GitHub issue description or comment."""

    def __init__(
        self,
        parent: tk.Widget,
        author: str,
        created_at: str,
        body: str,
        is_opener: bool = False,
        badge: Optional[str] = None,
        scroll_target: Optional[tk.Canvas] = None,
        issue_url: Optional[str] = None,
        comment_url: Optional[str] = None,
        edited: bool = False,
        on_quote: Optional[Callable[[str, str], None]] = None,
        on_open_author: Optional[Callable[[str], None]] = None,
        on_feedback: Optional[Callable[[str], None]] = None,
        **kwargs,
    ):
        super().__init__(
            parent,
            highlightbackground="#d0d7de",
            highlightthickness=1,
            background="#ffffff",
            **kwargs,
        )

        self.author = author
        self.created_at = created_at
        self.body = body or ""
        self.is_opener = is_opener
        self.badge = badge
        self.scroll_target = scroll_target
        self.issue_url = issue_url
        self.comment_url = comment_url
        self.edited = edited
        self.on_quote = on_quote
        self.on_open_author = on_open_author
        self.on_feedback = on_feedback

        system = platform.system().lower()
        self.base_font = "Segoe UI" if system == "windows" else ("Helvetica Neue" if system == "darwin" else "DejaVu Sans")

        self._create_header()
        self._create_body()

    def _create_header(self) -> None:
        header_frame = tk.Frame(self, background="#f6f8fa", padx=12, pady=8)
        header_frame.pack(fill=tk.X, side=tk.TOP)

        avatar = Avatar(header_frame, login=self.author, size=32, background="#f6f8fa")
        avatar.pack(side=tk.LEFT, padx=(0, 10))
        header_widgets = [header_frame, avatar]

        # Left: Author & date
        left_box = tk.Frame(header_frame, background="#f6f8fa")
        left_box.pack(side=tk.LEFT)
        header_widgets.append(left_box)

        author_lbl = tk.Label(
            left_box,
            text=self.author,
            font=(self.base_font, 9, "bold"),
            foreground="#1f2328",
            background="#f6f8fa",
        )
        author_lbl.pack(side=tk.LEFT)
        header_widgets.append(author_lbl)

        action_phrase = "opened this issue" if self.is_opener else "commented"
        date_lbl = tk.Label(
            left_box,
            text=f" {action_phrase} {format_timestamp(self.created_at)}",
            font=(self.base_font, 9),
            foreground="#57606a",
            background="#f6f8fa",
        )
        date_lbl.pack(side=tk.LEFT)
        header_widgets.append(date_lbl)

        if self.edited:
            edited_lbl = tk.Label(
                left_box,
                text=" · edited",
                font=(self.base_font, 9),
                foreground="#57606a",
                background="#f6f8fa",
            )
            edited_lbl.pack(side=tk.LEFT)
            header_widgets.append(edited_lbl)

        # Right: Badge (e.g. Owner, Author)
        if self.badge:
            badge_lbl = tk.Label(
                header_frame,
                text=self.badge,
                font=(self.base_font, 8, "bold"),
                foreground="#57606a",
                background="#f6f8fa",
                highlightbackground="#d0d7de",
                highlightthickness=1,
                padx=6,
                pady=1,
            )
            badge_lbl.pack(side=tk.RIGHT)
            header_widgets.append(badge_lbl)

        for widget in header_widgets:
            widget.bind("<Button-3>", self._show_context_menu)
            widget.bind("<Button-2>", self._show_context_menu)

        # Bottom border of header
        sep = tk.Frame(self, height=1, background="#d0d7de")
        sep.pack(fill=tk.X, side=tk.TOP)

    def _create_body(self) -> None:
        body_container = tk.Frame(self, background="#ffffff", padx=14, pady=10)
        body_container.pack(fill=tk.BOTH, expand=True, side=tk.TOP)

        self.md_text = MarkdownText(
            body_container,
            wrap=tk.WORD,
            background="#ffffff",
            foreground="#1f2328",
            padx=2,
            pady=2,
        )
        self.md_text.pack(fill=tk.BOTH, expand=True)

        if not self.body.strip():
            if self.is_opener:
                content = "*No description has been provided for this issue...*"
            else:
                content = "*(No comment content)*"
        else:
            content = self.body
        self.md_text.set_markdown(content)
        self.md_text.fit_height()

        self.context_menu = tk.Menu(self, tearoff=0)
        self.context_menu.add_command(label="Quote Reply", command=self._quote_reply)
        self.context_menu.add_command(label="Copy Comment Text", command=self._copy_body)
        self.context_menu.add_command(label="Copy Link to Comment", command=self._copy_comment_url)
        self.context_menu.add_command(label="Copy Issue Link", command=self._copy_issue_url)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Open Author Profile", command=self._open_author)

        for widget in (self, body_container, self.md_text):
            widget.bind("<Button-3>", self._show_context_menu)
            widget.bind("<Button-2>", self._show_context_menu)

        if self.scroll_target:
            self.md_text.bind("<MouseWheel>", self._on_mousewheel)
            self.bind("<MouseWheel>", self._on_mousewheel)

        self.bind("<Configure>", self._on_configure)

    def _update_context_menu_state(self) -> None:
        has_body = bool(self.body.strip())
        self.context_menu.entryconfig(
            "Quote Reply",
            state=tk.NORMAL if (self.on_quote and has_body) else tk.DISABLED,
        )
        self.context_menu.entryconfig(
            "Copy Comment Text",
            state=tk.NORMAL if has_body else tk.DISABLED,
        )
        self.context_menu.entryconfig(
            "Copy Link to Comment",
            state=tk.NORMAL if self.comment_url else tk.DISABLED,
        )
        self.context_menu.entryconfig(
            "Copy Issue Link",
            state=tk.NORMAL if self.issue_url else tk.DISABLED,
        )
        self.context_menu.entryconfig(
            "Open Author Profile",
            state=tk.NORMAL if (self.author and self.on_open_author) else tk.DISABLED,
        )

    def _show_context_menu(self, event) -> str:
        self._update_context_menu_state()
        try:
            self.context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.context_menu.grab_release()
        return "break"

    def _copy_text(self, text: str) -> None:
        if not text:
            return
        self.clipboard_clear()
        self.clipboard_append(text)

    def _feedback(self, message: str) -> None:
        if self.on_feedback:
            self.on_feedback(message)

    def _quote_reply(self) -> None:
        if self.on_quote and self.body.strip():
            self.on_quote(self.author, self.body)
            self._feedback(f"Quoted @{self.author}")

    def _copy_body(self) -> None:
        if not self.body.strip():
            return
        self._copy_text(self.body)
        self._feedback("Comment copied")

    def _copy_comment_url(self) -> None:
        if not self.comment_url:
            return
        self._copy_text(self.comment_url)
        self._feedback("Comment link copied")

    def _copy_issue_url(self) -> None:
        if not self.issue_url:
            return
        self._copy_text(self.issue_url)
        self._feedback("Issue link copied")

    def _open_author(self) -> None:
        if self.on_open_author and self.author:
            self.on_open_author(self.author)

    def _on_mousewheel(self, event) -> str:
        if self.scroll_target:
            try:
                self.scroll_target.yview_scroll(int(-1 * (event.delta / 120)), "units")
            except Exception:
                pass
            return "break"
        return ""

    def _on_configure(self, event=None) -> None:
        if event and event.width > 50:
            self.md_text.fit_height()
