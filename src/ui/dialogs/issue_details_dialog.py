"""Issue details dialog with GitHub-style markdown comments and discussion."""

import bisect
import platform
import re
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable, Dict, Optional

from core import ConfigManager, GHManager
from ui.widgets import CommentCard, ErrorView, LoadingOverlay, MarkdownText, Tooltip
from ui.widgets.comment_card import author_badge, format_timestamp, was_edited

COMMENT_PAGE_SIZE = 30


class IssueDetailsDialog:
    """Dialog displaying issue details, GitHub-style comments, and actions."""

    def __init__(
        self,
        parent: tk.Widget,
        repo: str,
        issue_number: int,
        gh_manager: GHManager,
        on_updated: Optional[Callable[[], None]] = None,
    ):
        self.parent = parent
        self.repo = repo
        self.issue_number = issue_number
        self.gh_manager = gh_manager
        self.on_updated = on_updated
        self.config = ConfigManager()
        self.data: Dict[str, Any] = {}

        self._posting = False
        self._load_token = 0
        self._feedback_after_id: Optional[str] = None
        self._initial_focus_done = False
        self._comment_limit = COMMENT_PAGE_SIZE
        self._current_timeline: Optional[tuple] = None
        self._last_normal_geometry = ""
        self._issue_numbers: Optional[list] = None
        self._numbers_loading = False

        self.dialog = tk.Toplevel(parent)
        self.dialog.title(f"Issue #{issue_number} - {repo}")
        self.dialog.geometry("760x700")
        self.dialog.minsize(620, 640)
        self.dialog.transient(parent)

        self._create_widgets()
        self._load_details()
        self._load_issue_numbers()

        self.dialog.update_idletasks()
        saved_geometry = self.config.get("ui", "issue_dialog_geometry", "")
        saved_state = self.config.get("ui", "issue_dialog_state", "normal")
        if not self._restore_geometry(saved_geometry, saved_state):
            self._center_on_parent()

        try:
            self.dialog.grab_set()
        except Exception:
            pass

        self.dialog.protocol("WM_DELETE_WINDOW", self._request_close)
        self.dialog.bind("<Escape>", self._on_escape)
        self.dialog.bind("<Alt-Left>", self._on_prev_shortcut)
        self.dialog.bind("<Alt-Right>", self._on_next_shortcut)
        self.dialog.bind("<Configure>", self._on_dialog_configure, add="+")

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _create_widgets(self) -> None:
        self.loading_overlay = LoadingOverlay(self.dialog, text="Loading...")
        self.error_view = ErrorView(self.dialog, on_retry=self._load_details, on_close=self._request_close)

        self.main_container = ttk.Frame(self.dialog, padding=14)
        container = self.main_container
        container.pack(fill=tk.BOTH, expand=True)

        # Header area
        header = ttk.Frame(container)
        header.pack(fill=tk.X, pady=(0, 6))

        system = platform.system().lower()
        light_font = "Segoe UI Light" if system == "windows" else ("Helvetica Neue Light" if system == "darwin" else "Ubuntu Light")

        self.title_lbl = tk.Label(
            header,
            text=f"#{self.issue_number} Loading...",
            font=(light_font, 20),
            anchor=tk.W,
            fg="#1f2328",
            wraplength=600,
            justify=tk.LEFT,
        )
        self.title_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.state_badge = tk.Label(
            header,
            text="[...]",
            font=("Segoe UI", 9, "bold"),
            fg="#57606a",
            padx=8,
            pady=2,
            relief=tk.SOLID,
            bd=1,
            highlightthickness=0,
        )
        self.state_badge.pack(side=tk.RIGHT, padx=(8, 0))

        self.next_btn = ttk.Button(
            header,
            text="→",
            width=3,
            state=tk.DISABLED,
            command=lambda: self._navigate(1),
        )
        self.next_btn.pack(side=tk.RIGHT, padx=(6, 0))
        Tooltip(self.next_btn, "Next issue (Alt+Right)")

        self.prev_btn = ttk.Button(
            header,
            text="←",
            width=3,
            state=tk.DISABLED,
            command=lambda: self._navigate(-1),
        )
        self.prev_btn.pack(side=tk.RIGHT, padx=(6, 0))
        Tooltip(self.prev_btn, "Previous issue (Alt+Left)")

        # Subtitle meta row
        self.meta_lbl = tk.Label(container, text="", font=("Segoe UI", 9), fg="#57606a", anchor=tk.W)
        self.meta_lbl.pack(fill=tk.X, pady=(0, 4))

        self.details_frame = ttk.Frame(container)
        self.details_frame.pack(fill=tk.X, pady=(0, 6))

        # Bottom action bar (packed before the timeline so it stays visible)
        btn_bar = ttk.Frame(container)
        btn_bar.pack(fill=tk.X, side=tk.BOTTOM)

        ttk.Button(btn_bar, text="Close", command=self._request_close, width=10).pack(side=tk.RIGHT)
        ttk.Button(btn_bar, text="Open in Browser", command=self._open_web, width=14).pack(side=tk.RIGHT, padx=6)

        self.close_menu = tk.Menu(self.dialog, tearoff=0)
        self.close_menu.add_command(label="Close as completed", command=lambda: self._close_issue("completed"))
        self.close_menu.add_command(label="Close as not planned", command=lambda: self._close_issue("not planned"))

        self.toggle_state_btn = ttk.Button(btn_bar, text="Toggle State", command=self._toggle_state, width=14)
        self.toggle_state_btn.pack(side=tk.LEFT)
        self.refresh_btn = ttk.Button(btn_bar, text="Refresh", command=self._refresh, width=10)
        self.refresh_btn.pack(side=tk.LEFT, padx=(6, 0))

        self.feedback_lbl = tk.Label(btn_bar, text="", font=("Segoe UI", 8), fg="#1a7f37", anchor=tk.W)
        self.feedback_lbl.pack(side=tk.LEFT, padx=(12, 0))

        # Composer stays pinned below the scrollable discussion
        self._create_composer(container)

        # Discussion Timeline (Scrollable area)
        timeline_container = ttk.Frame(container)
        timeline_container.pack(fill=tk.BOTH, expand=True, pady=(0, 10))

        self.canvas = tk.Canvas(timeline_container, highlightthickness=0, bd=0, takefocus=1)
        self.scrollbar = ttk.Scrollbar(timeline_container, orient=tk.VERTICAL, command=self.canvas.yview)
        self.timeline_frame = ttk.Frame(self.canvas)

        self.timeline_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas_window = self.canvas.create_window((0, 0), window=self.timeline_frame, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfig(self.canvas_window, width=e.width),
        )

        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.canvas.bind("<Prior>", lambda e: self._scroll_page(-1))
        self.canvas.bind("<Next>", lambda e: self._scroll_page(1))
        self.canvas.bind("<Home>", lambda e: self.canvas.yview_moveto(0.0))
        self.canvas.bind("<End>", lambda e: self.canvas.yview_moveto(1.0))

        # Wheel events bubble to the toplevel; skip them over the composer so
        # its Text/Preview widgets keep their own scrolling.
        self.dialog.bind("<MouseWheel>", self._on_mousewheel, add="+")

    def _create_composer(self, parent: tk.Widget) -> None:
        self.composer = tk.Frame(
            parent,
            highlightbackground="#d0d7de",
            highlightthickness=1,
            background="#ffffff",
        )
        self.composer.pack(fill=tk.X, side=tk.BOTTOM, pady=(0, 8))

        hdr = tk.Frame(self.composer, background="#f6f8fa", padx=12, pady=6)
        hdr.pack(fill=tk.X)
        tk.Label(
            hdr,
            text="Add a comment",
            font=("Segoe UI", 9, "bold"),
            fg="#1f2328",
            bg="#f6f8fa",
        ).pack(side=tk.LEFT)
        tk.Label(
            hdr,
            text="Markdown supported  ·  Ctrl+Enter to post",
            font=("Segoe UI", 8),
            fg="#57606a",
            bg="#f6f8fa",
        ).pack(side=tk.RIGHT)
        tk.Frame(self.composer, height=1, background="#d0d7de").pack(fill=tk.X)

        body_frame = tk.Frame(self.composer, background="#ffffff", padx=10, pady=8)
        body_frame.pack(fill=tk.BOTH, expand=True)

        toolbar = tk.Frame(body_frame, background="#ffffff")
        toolbar.pack(fill=tk.X, pady=(0, 6))
        self._add_toolbar_button(toolbar, "B", lambda: self._wrap_selection("**", "**"), bold=True)
        self._add_toolbar_button(toolbar, "I", lambda: self._wrap_selection("_", "_"), italic=True)
        self._add_toolbar_button(toolbar, "</>", lambda: self._wrap_selection("`", "`"))
        self._add_toolbar_button(toolbar, "❝", self._prefix_selection)
        self._add_toolbar_button(toolbar, "Link", self._insert_link, width=6)

        self.composer_tabs = ttk.Notebook(body_frame)
        self.composer_tabs.pack(fill=tk.BOTH, expand=True)

        write_tab = tk.Frame(self.composer_tabs, background="#ffffff")
        self.composer_tabs.add(write_tab, text="Write")
        self.new_comment_text = tk.Text(
            write_tab,
            height=4,
            wrap=tk.WORD,
            font=("Segoe UI", 9),
            foreground="#1f2328",
            background="#ffffff",
            relief=tk.SOLID,
            bd=1,
            highlightthickness=0,
        )
        write_scroll = ttk.Scrollbar(write_tab, orient=tk.VERTICAL, command=self.new_comment_text.yview)
        self.new_comment_text.configure(yscrollcommand=write_scroll.set)
        write_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.new_comment_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        preview_tab = tk.Frame(self.composer_tabs, background="#ffffff")
        self.composer_tabs.add(preview_tab, text="Preview")
        self.preview_text = MarkdownText(
            preview_tab,
            auto_height=False,
            height=4,
            wrap=tk.WORD,
            background="#ffffff",
            foreground="#1f2328",
            padx=2,
            pady=2,
        )
        preview_scroll = ttk.Scrollbar(preview_tab, orient=tk.VERTICAL, command=self.preview_text.yview)
        self.preview_text.configure(yscrollcommand=preview_scroll.set)
        preview_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.preview_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.composer_tabs.bind("<<NotebookTabChanged>>", self._on_composer_tab_changed)

        btn_row = tk.Frame(body_frame, background="#ffffff")
        btn_row.pack(fill=tk.X, pady=(8, 0))

        self.post_btn = ttk.Button(
            btn_row,
            text="Comment",
            command=self._post_comment,
            style="Accent.TButton",
            state=tk.DISABLED,
        )
        self.post_btn.pack(side=tk.RIGHT)
        self.cancel_btn = ttk.Button(btn_row, text="Cancel", command=self._cancel_comment)
        self.cancel_btn.pack(side=tk.RIGHT, padx=(0, 6))

        self.new_comment_text.bind("<KeyRelease>", lambda e: self._update_post_state())
        self.new_comment_text.bind("<Control-Return>", self._on_submit_shortcut)
        self.new_comment_text.bind("<Control-KP_Enter>", self._on_submit_shortcut)
        self._update_post_state()

    def _add_toolbar_button(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], None],
        bold: bool = False,
        italic: bool = False,
        width: int = 3,
    ) -> None:
        font = ("Segoe UI", 9, "bold") if bold else (("Segoe UI", 9, "italic") if italic else ("Segoe UI", 9))
        tk.Button(
            parent,
            text=text,
            command=command,
            width=width,
            font=font,
            relief=tk.FLAT,
            bd=0,
            bg="#ffffff",
            activebackground="#f6f8fa",
            cursor="hand2",
            padx=6,
            pady=2,
        ).pack(side=tk.LEFT, padx=(0, 4))

    # ------------------------------------------------------------------
    # Composer behaviour
    # ------------------------------------------------------------------
    def _update_post_state(self) -> None:
        has_text = bool(self.new_comment_text.get("1.0", "end-1c").strip())
        self.post_btn.config(state=tk.NORMAL if has_text and not self._posting else tk.DISABLED)
        self.cancel_btn.config(state=tk.DISABLED if self._posting else tk.NORMAL)

    def _on_submit_shortcut(self, event=None) -> str:
        self._post_comment()
        return "break"

    def _on_composer_tab_changed(self, event=None) -> None:
        try:
            if self.composer_tabs.index(self.composer_tabs.select()) == 1:
                body = self.new_comment_text.get("1.0", "end-1c").strip()
                self.preview_text.set_markdown(body or "*Nothing to preview*")
                self.preview_text.yview_moveto(0)
            else:
                self.new_comment_text.focus_set()
        except tk.TclError:
            pass

    def _get_selection(self):
        try:
            start = self.new_comment_text.index("sel.first")
            end = self.new_comment_text.index("sel.last")
            return start, end, self.new_comment_text.get(start, end)
        except tk.TclError:
            return None, None, ""

    def _wrap_selection(self, before: str, after: Optional[str] = None) -> None:
        after = before if after is None else after
        text = self.new_comment_text
        start, end, selected = self._get_selection()
        if start is None:
            pos = text.index("insert")
            text.insert(pos, before + after)
            text.mark_set("insert", f"{pos}+{len(before)}c")
        else:
            text.delete(start, end)
            text.insert(start, before + selected + after)
            text.mark_set("insert", f"{start}+{len(before) + len(selected) + len(after)}c")
        text.focus_set()
        self._update_post_state()

    def _prefix_selection(self) -> None:
        text = self.new_comment_text
        start, end, selected = self._get_selection()
        if start is None:
            line_start = text.index("insert linestart")
            text.insert(line_start, "> ")
            text.mark_set("insert", f"{line_start}+2c")
        else:
            lines = selected.splitlines() or [""]
            text.delete(start, end)
            text.insert(start, "\n".join(f"> {line}" for line in lines))
            text.mark_set("insert", f"{start}+2c")
        text.focus_set()
        self._update_post_state()

    def _insert_link(self) -> None:
        text = self.new_comment_text
        start, end, selected = self._get_selection()
        if start is None:
            text.insert("insert", "[link text](https://)")
            text.mark_set("insert", "insert-2c")
        else:
            text.delete(start, end)
            text.insert(start, f"[{selected}](https://)")
            text.mark_set("insert", f"{start}+{len(selected) + 3}c")
        text.focus_set()
        self._update_post_state()

    def _cancel_comment(self) -> None:
        self.new_comment_text.delete("1.0", tk.END)
        self.preview_text.set_markdown("")
        self.composer_tabs.select(0)
        self._update_post_state()
        self.new_comment_text.focus_set()

    def _insert_quote(self, author: str, body: str) -> None:
        quoted_lines = [f"> {line}" if line.strip() else ">" for line in (body or "").strip().splitlines()]
        snippet = f"> **@{author} wrote:**\n" + "\n".join(quoted_lines or [">"]) + "\n\n"
        existing = self.new_comment_text.get("1.0", "end-1c")
        if existing.strip() and not existing.endswith("\n"):
            snippet = "\n" + snippet
        self.new_comment_text.insert("end-1c", snippet)
        self.composer_tabs.select(0)
        self.new_comment_text.focus_set()
        self.new_comment_text.see("end-1c")
        self._update_post_state()

    def _post_comment(self) -> None:
        if self._posting:
            return
        body = self.new_comment_text.get("1.0", tk.END).strip()
        if not body:
            return

        self._posting = True
        self.post_btn.config(text="Posting...", state=tk.DISABLED)
        self.cancel_btn.config(state=tk.DISABLED)

        def _worker():
            try:
                self.gh_manager.issues.comment_issue(self.repo, self.issue_number, body)
            except Exception as e:
                err = str(e)
                self._deliver(lambda: self._on_comment_error(err))
            else:
                self._deliver(self._on_comment_posted)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_comment_posted(self) -> None:
        self._posting = False
        self.post_btn.config(text="Comment")
        self.cancel_btn.config(state=tk.NORMAL)
        self.new_comment_text.delete("1.0", tk.END)
        self.preview_text.set_markdown("")
        self.composer_tabs.select(0)
        self._update_post_state()
        self._show_feedback("Comment posted")
        if self.on_updated:
            self.on_updated()
        self._load_details(silent=True, scroll_to_bottom=True)

    def _on_comment_error(self, err_msg: str) -> None:
        self._posting = False
        self.post_btn.config(text="Comment")
        self._update_post_state()
        messagebox.showerror("Error", f"Failed to post comment:\n{err_msg}", parent=self.dialog)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------
    def _deliver(self, callback: Callable[[], None]) -> None:
        """Schedule a callback on Tk's main thread, ignoring a closed dialog."""
        try:
            self.dialog.after(0, callback)
        except Exception:
            pass

    def _load_details(self, silent: bool = False, scroll_to_bottom: bool = False, feedback: Optional[str] = None) -> None:
        if not silent:
            self.loading_overlay.show()
            self.error_view.hide()
            self.main_container.pack_forget()
        self.refresh_btn.config(state=tk.DISABLED)

        self._load_token += 1
        token = self._load_token
        scroll_pos = None if scroll_to_bottom else self.canvas.yview()[0]

        def _worker():
            try:
                data = self.gh_manager.issues.view_issue(self.repo, self.issue_number)
            except Exception as e:
                err = str(e)
                self._deliver(lambda: self._on_details_error(err, token, silent))
            else:
                self._deliver(
                    lambda: self._on_details_loaded(data, token, scroll_pos, scroll_to_bottom, feedback)
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_details_loaded(
        self,
        data: Dict[str, Any],
        token: Optional[int] = None,
        scroll_pos: Optional[float] = None,
        scroll_to_bottom: bool = False,
        feedback: Optional[str] = None,
    ) -> None:
        if token is not None and token != self._load_token:
            return

        self.loading_overlay.hide()
        self.error_view.hide()
        if not self.main_container.winfo_manager():
            self.main_container.pack(fill=tk.BOTH, expand=True)
        self.refresh_btn.config(state=tk.NORMAL)
        self.data = data

        title = data.get("title", f"Issue #{self.issue_number}")
        self.title_lbl.config(text=f"#{self.issue_number} {title}")

        state = data.get("state", "OPEN").upper()
        if state == "OPEN":
            self.state_badge.config(text="Open", fg="#1a7f37", background="#dafbe1")
            self.toggle_state_btn.config(text="Close Issue ▾", style="Danger.TButton")
        else:
            self.state_badge.config(text="Closed", fg="#8250df", background="#f8eefc")
            self.toggle_state_btn.config(text="Reopen Issue", style="TButton")

        opener = data.get("author", {}).get("login", "unknown") if isinstance(data.get("author"), dict) else "unknown"
        created = data.get("createdAt", "")
        comments = data.get("comments") or []
        num_comments = len(comments)
        state_reason = (data.get("stateReason") or "").replace("_", " ").lower()

        comment_label = f"{num_comments} comment" if num_comments == 1 else f"{num_comments} comments"
        meta = f"@{opener} opened this issue {format_timestamp(created)} • {comment_label}"
        if state != "OPEN" and state_reason:
            meta += f" • Closed as {state_reason}"
        self.meta_lbl.config(text=meta)

        self._render_details(data)
        self._render_timeline(opener, created, data.get("body") or "", comments)

        self.dialog.update_idletasks()
        if scroll_to_bottom:
            self.canvas.yview_moveto(1.0)
        elif scroll_pos is not None:
            self.canvas.yview_moveto(scroll_pos)

        if feedback:
            self._show_feedback(feedback)
        self._update_nav_buttons()
        if not self._initial_focus_done:
            self._initial_focus_done = True
            self.canvas.focus_set()

    def _on_details_error(self, err_msg: str, token: Optional[int] = None, silent: bool = False) -> None:
        if token is not None and token != self._load_token:
            return

        self.loading_overlay.hide()
        self.refresh_btn.config(state=tk.NORMAL)
        if silent:
            messagebox.showerror(
                "Refresh Failed",
                f"Failed to load issue details:\n{err_msg}",
                parent=self.dialog,
            )
        else:
            self.main_container.pack_forget()
            self.error_view.show(f"Failed to load issue details:\n{err_msg}")

    # ------------------------------------------------------------------
    # Timeline
    # ------------------------------------------------------------------
    @staticmethod
    def _contrast_text(color: str) -> str:
        value = (color or "").lstrip("#")
        if len(value) == 3:
            value = "".join(ch * 2 for ch in value)
        try:
            red = int(value[0:2], 16)
            green = int(value[2:4], 16)
            blue = int(value[4:6], 16)
        except (ValueError, IndexError):
            return "#1f2328"
        luminance = 0.299 * red + 0.587 * green + 0.114 * blue
        return "#1f2328" if luminance > 150 else "#ffffff"

    def _render_details(self, data: Dict[str, Any]) -> None:
        for widget in self.details_frame.winfo_children():
            widget.destroy()

        for label in data.get("labels") or []:
            if not isinstance(label, dict):
                continue
            name = label.get("name") or ""
            if not name:
                continue
            color = str(label.get("color") or "d0d7de").lstrip("#")
            if not re.fullmatch(r"[0-9a-fA-F]{3}|[0-9a-fA-F]{6}", color):
                color = "d0d7de"
            chip = tk.Label(
                self.details_frame,
                text=name,
                font=("Segoe UI", 8, "bold"),
                fg=self._contrast_text(color),
                bg=f"#{color}",
                padx=8,
                pady=2,
            )
            chip.pack(side=tk.LEFT, padx=(0, 6))

        assignees = data.get("assignees") or []
        names = [a.get("login", "") for a in assignees if isinstance(a, dict) and a.get("login")]
        if names:
            tk.Label(
                self.details_frame,
                text="Assigned to " + ", ".join(f"@{name}" for name in names),
                font=("Segoe UI", 9),
                fg="#57606a",
            ).pack(side=tk.LEFT, padx=(6, 0))

    def _render_timeline(self, opener: str, created: str, body: str, comments: list) -> None:
        for widget in self.timeline_frame.winfo_children():
            widget.destroy()

        comments = list(comments or [])
        self._current_timeline = (opener, created, body, comments)
        total = len(comments)
        limit = max(COMMENT_PAGE_SIZE, self._comment_limit)
        if total > limit:
            hidden = total - limit
            visible_comments = comments[hidden:]
        else:
            hidden = 0
            visible_comments = comments

        repo_owner = self.repo.split("/")[0] if "/" in self.repo else ""
        issue_url = getattr(self, "data", {}).get("url") or f"https://github.com/{self.repo}/issues/{self.issue_number}"

        # 1. Opener Card (Issue Description)
        opener_badge = author_badge(
            opener,
            self.data.get("authorAssociation"),
            opener=opener,
            repo_owner=repo_owner,
            is_opener=True,
        )
        desc_card = CommentCard(
            self.timeline_frame,
            author=opener,
            created_at=created,
            body=body,
            is_opener=True,
            badge=opener_badge,
            scroll_target=self.canvas,
            issue_url=issue_url,
            comment_url=issue_url,
            edited=was_edited(self.data),
            on_quote=self._insert_quote,
            on_open_author=self._open_author,
            on_feedback=self._show_feedback,
        )
        desc_card.pack(fill=tk.X, expand=True, pady=(0, 12))

        if hidden:
            banner = tk.Frame(
                self.timeline_frame,
                background="#ffffff",
                highlightbackground="#d0d7de",
                highlightthickness=1,
            )
            banner.pack(fill=tk.X, pady=(0, 12))
            tk.Label(
                banner,
                text=f"Showing the latest {len(visible_comments)} of {total} comments.",
                font=("Segoe UI", 9),
                fg="#57606a",
                bg="#ffffff",
                anchor=tk.W,
                padx=14,
                pady=10,
            ).pack(side=tk.LEFT, fill=tk.X, expand=True)
            step = min(hidden, COMMENT_PAGE_SIZE)
            ttk.Button(
                banner,
                text=f"Load {step} earlier comment{'s' if step != 1 else ''}",
                command=self._load_more_comments,
            ).pack(side=tk.RIGHT, padx=12, pady=8)

        # 2. Subsequent Comments
        for c in visible_comments:
            c_author = c.get("author", {}).get("login", "unknown") if isinstance(c.get("author"), dict) else "unknown"
            c_body = c.get("body", "")

            badge = author_badge(
                c_author,
                c.get("authorAssociation"),
                opener=opener,
                repo_owner=repo_owner,
            )

            card = CommentCard(
                self.timeline_frame,
                author=c_author,
                created_at=c.get("createdAt", ""),
                body=c_body,
                is_opener=False,
                badge=badge,
                scroll_target=self.canvas,
                issue_url=issue_url,
                comment_url=c.get("url") or None,
                edited=was_edited(c, use_updated_at=True),
                on_quote=self._insert_quote,
                on_open_author=self._open_author,
                on_feedback=self._show_feedback,
            )
            card.pack(fill=tk.X, expand=True, pady=(0, 12))

        if total == 0:
            empty = tk.Frame(
                self.timeline_frame,
                background="#ffffff",
                highlightbackground="#d0d7de",
                highlightthickness=1,
            )
            empty.pack(fill=tk.X, pady=(0, 12))
            tk.Label(
                empty,
                text="No comments yet. Start the discussion below.",
                font=("Segoe UI", 9),
                fg="#57606a",
                bg="#ffffff",
                anchor=tk.W,
                padx=14,
                pady=14,
            ).pack(fill=tk.X)

        self.dialog.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _load_more_comments(self) -> None:
        if not self._current_timeline:
            return
        self._comment_limit += COMMENT_PAGE_SIZE
        opener, created, body, comments = self._current_timeline
        self._render_timeline(opener, created, body, comments)
        self.dialog.update_idletasks()
        self.canvas.yview_moveto(0.0)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _toggle_state(self) -> None:
        state = self.data.get("state", "OPEN").upper()
        if state == "OPEN":
            self._show_close_menu()
        else:
            self._run_state_action(
                lambda: self.gh_manager.issues.reopen_issue(self.repo, self.issue_number),
                "Issue reopened",
            )

    def _show_close_menu(self) -> None:
        try:
            x = self.toggle_state_btn.winfo_rootx()
            y = self.toggle_state_btn.winfo_rooty() + self.toggle_state_btn.winfo_height()
            self.close_menu.tk_popup(x, y)
        finally:
            self.close_menu.grab_release()

    def _close_issue(self, reason: str) -> None:
        if self.config.get("confirmations", "confirm_close_issue", True):
            if not messagebox.askyesno(
                "Confirm Close",
                f"Close issue #{self.issue_number} as {reason}?",
                parent=self.dialog,
            ):
                return
        self._run_state_action(
            lambda: self.gh_manager.issues.close_issue(self.repo, self.issue_number, reason),
            f"Issue closed as {reason}",
        )

    def _run_state_action(self, action: Callable[[], None], message: str) -> None:
        self.toggle_state_btn.config(state=tk.DISABLED)

        def _worker():
            try:
                action()
            except Exception as e:
                err = str(e)
                self._deliver(lambda: self._on_state_error(err))
            else:
                self._deliver(lambda: self._on_state_changed(message))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_state_changed(self, message: str) -> None:
        self.toggle_state_btn.config(state=tk.NORMAL)
        self._show_feedback(message)
        if self.on_updated:
            self.on_updated()
        self._load_details(silent=True)

    def _on_state_error(self, err_msg: str) -> None:
        self.toggle_state_btn.config(state=tk.NORMAL)
        messagebox.showerror("Error", err_msg, parent=self.dialog)

    def _refresh(self) -> None:
        self._load_details(silent=True, feedback="Refreshed")

    def _open_author(self, author: str) -> None:
        if author:
            self.gh_manager.open_in_browser(f"https://github.com/{author}")

    def _open_web(self) -> None:
        url = getattr(self, "data", {}).get("url") or f"https://github.com/{self.repo}/issues/{self.issue_number}"
        self.gh_manager.open_in_browser(url)

    # ------------------------------------------------------------------
    # Issue navigation
    # ------------------------------------------------------------------
    def _load_issue_numbers(self) -> None:
        if self._numbers_loading or self._issue_numbers is not None:
            return
        self._numbers_loading = True

        def _worker():
            try:
                numbers = self.gh_manager.issues.issue_numbers(self.repo)
            except Exception:
                numbers = None
            self._deliver(lambda: self._on_issue_numbers(numbers))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_issue_numbers(self, numbers: Optional[list]) -> None:
        self._numbers_loading = False
        if numbers is None:
            return
        self._issue_numbers = numbers
        self._update_nav_buttons()

    def _neighbor(self, direction: int) -> Optional[int]:
        numbers = self._issue_numbers
        if not numbers:
            return None
        index = bisect.bisect_left(numbers, self.issue_number)
        if index < len(numbers) and numbers[index] == self.issue_number:
            target = index + direction
            return numbers[target] if 0 <= target < len(numbers) else None
        if direction < 0:
            return numbers[index - 1] if index > 0 else None
        return numbers[index] if index < len(numbers) else None

    def _update_nav_buttons(self) -> None:
        if self._issue_numbers is None:
            self.prev_btn.config(state=tk.DISABLED)
            self.next_btn.config(state=tk.DISABLED)
            return
        self.prev_btn.config(state=tk.NORMAL if self._neighbor(-1) is not None else tk.DISABLED)
        self.next_btn.config(state=tk.NORMAL if self._neighbor(1) is not None else tk.DISABLED)

    def _navigate(self, direction: int) -> None:
        if self._posting:
            self._show_feedback("Wait for the comment to finish posting", is_error=True)
            return
        if self._issue_numbers is None:
            self._load_issue_numbers()
            self._show_feedback("Loading issue list…")
            return
        target = self._neighbor(direction)
        if target is None:
            return
        if self._has_draft():
            if not messagebox.askyesno(
                "Discard comment?",
                "You have an unsent comment. Discard it and switch issues?",
                parent=self.dialog,
            ):
                return
        self._go_to_issue(target)

    def _go_to_issue(self, number: int) -> None:
        if number == self.issue_number:
            return
        self.issue_number = number
        self._comment_limit = COMMENT_PAGE_SIZE
        self._current_timeline = None
        self._initial_focus_done = False
        self.data = {}
        self.dialog.title(f"Issue #{number} - {self.repo}")
        self.title_lbl.config(text=f"#{number} Loading...")
        self.meta_lbl.config(text="")
        self._render_details({})
        for widget in self.timeline_frame.winfo_children():
            widget.destroy()
        self.canvas.yview_moveto(0.0)
        self._update_nav_buttons()
        self._load_details()

    def _on_prev_shortcut(self, event=None) -> str:
        self._navigate(-1)
        return "break"

    def _on_next_shortcut(self, event=None) -> str:
        self._navigate(1)
        return "break"

    # ------------------------------------------------------------------
    # Window / feedback
    # ------------------------------------------------------------------
    def _has_draft(self) -> bool:
        return bool(self.new_comment_text.get("1.0", "end-1c").strip())

    def _request_close(self) -> None:
        if self._posting:
            if not messagebox.askyesno(
                "Post in progress",
                "A comment is still being posted. Close anyway?",
                parent=self.dialog,
            ):
                return
        elif self._has_draft():
            if not messagebox.askyesno(
                "Discard comment?",
                "You have an unsent comment. Discard it and close?",
                parent=self.dialog,
            ):
                return
        self._save_geometry()
        self.dialog.destroy()

    def _on_escape(self, event=None) -> str:
        self._request_close()
        return "break"

    def _show_feedback(self, message: str, is_error: bool = False) -> None:
        if self._feedback_after_id:
            try:
                self.dialog.after_cancel(self._feedback_after_id)
            except tk.TclError:
                pass
        self.feedback_lbl.config(text=message, fg="#cf222e" if is_error else "#1a7f37")
        self._feedback_after_id = self.dialog.after(3000, self._clear_feedback)

    def _clear_feedback(self) -> None:
        self._feedback_after_id = None
        try:
            self.feedback_lbl.config(text="")
        except tk.TclError:
            pass

    def _on_dialog_configure(self, event=None) -> None:
        if event is not None and event.widget is self.dialog:
            self.title_lbl.config(wraplength=max(240, event.width - 140))
            try:
                if self.dialog.state() == "normal":
                    geometry = self.dialog.geometry()
                    if geometry and geometry != "1x1+0+0":
                        self._last_normal_geometry = geometry
            except tk.TclError:
                pass

    def _restore_geometry(self, geometry: str, state: str) -> bool:
        match = re.match(r"^(\d+)x(\d+)([+-]\d+)([+-]\d+)$", geometry or "")
        if not match:
            return False

        width = int(match.group(1))
        height = int(match.group(2))
        x = int(match.group(3))
        y = int(match.group(4))
        screen_width = self.dialog.winfo_screenwidth()
        screen_height = self.dialog.winfo_screenheight()

        width = max(620, min(width, screen_width))
        height = max(640, min(height, screen_height))
        x = max(0, min(x, max(0, screen_width - 200)))
        y = max(0, min(y, max(0, screen_height - 200)))

        normalized = f"{width}x{height}+{x}+{y}"
        self.dialog.geometry(normalized)
        self._last_normal_geometry = normalized
        if state == "zoomed":
            try:
                self.dialog.state("zoomed")
            except tk.TclError:
                pass
        return True

    def _center_on_parent(self) -> None:
        try:
            parent = self.parent
            pw = parent.winfo_width()
            ph = parent.winfo_height()
            px = parent.winfo_rootx()
            py = parent.winfo_rooty()
            dw = 760
            dh = 700
            cx = px + (pw // 2) - (dw // 2)
            cy = py + (ph // 2) - (dh // 2)
            geometry = f"{dw}x{dh}+{max(0, cx)}+{max(0, cy)}"
            self.dialog.geometry(geometry)
            self._last_normal_geometry = geometry
        except Exception:
            pass

    def _save_geometry(self) -> None:
        try:
            state = "zoomed" if self.dialog.state() == "zoomed" else "normal"
            geometry = self._last_normal_geometry or self.dialog.geometry()
            if geometry and geometry != "1x1+0+0":
                self.config.update(
                    "ui",
                    {
                        "issue_dialog_geometry": geometry,
                        "issue_dialog_state": state,
                    },
                )
        except Exception:
            pass

    def _on_mousewheel(self, event) -> None:
        try:
            widget = self.dialog.winfo_containing(event.x_root, event.y_root)
        except tk.TclError:
            widget = None
        node = widget
        while node is not None:
            if node is self.composer:
                return
            node = getattr(node, "master", None)
        try:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass

    def _scroll_page(self, direction: int) -> None:
        try:
            self.canvas.yview_scroll(direction, "pages")
        except Exception:
            pass
