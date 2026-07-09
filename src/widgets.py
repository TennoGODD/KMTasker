# src/widgets.py


import customtkinter as ctk


_IGNORED_KEYSYMS = frozenset({
    "Up", "Down", "Return", "Escape", "Tab", "ISO_Left_Tab",
    "Shift_L", "Shift_R", "Control_L", "Control_R",
    "Alt_L", "Alt_R", "ISO_Level3_Shift", "ISO_Level5_Shift",
    "Caps_Lock", "Num_Lock", "Scroll_Lock",
    "Super_L", "Super_R", "Meta_L", "Meta_R", "Menu",
})


class CTkAutocompleteEntry(ctk.CTkFrame):
    MAX_VISIBLE = 8
    MAX_MATCHES = 60
    ROW_HEIGHT = 30

    _open_instances = []    
    _bound_toplevels = set()  

    def __init__(self, master, values=None, width=280, height=36,
                 placeholder_text="", on_select=None, font=None,
                 fg_color=None, border_color=None, text_color=None,
                 placeholder_text_color=None, popup_fg_color=None,
                 popup_border_color=None, row_hover_color=None, **kwargs):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.all_values = list(values or [])
        self.on_select_callback = on_select

        self._popup_fg_color = popup_fg_color
        self._popup_border_color = popup_border_color
        self._row_hover_color = row_hover_color or "gray28"

        entry_font = font or ctk.CTkFont(size=13)
        entry_kwargs = {}
        if fg_color is not None:
            entry_kwargs["fg_color"] = fg_color
        if border_color is not None:
            entry_kwargs["border_color"] = border_color
        if text_color is not None:
            entry_kwargs["text_color"] = text_color
        if placeholder_text_color is not None:
            entry_kwargs["placeholder_text_color"] = placeholder_text_color
        self.entry = ctk.CTkEntry(
            self, width=width, height=height,
            placeholder_text=placeholder_text, font=entry_font,
            **entry_kwargs,
        )
        self.entry.pack(fill="both", expand=True)

        self.popup = None
        self.popup_frame = None
        self._row_widgets = []
        self._matches = []
        self._highlight = -1

        self.entry.bind("<KeyRelease>", self._on_keyrelease)
        self.entry.bind("<Down>", self._on_arrow_down)
        self.entry.bind("<Up>", self._on_arrow_up)
        self.entry.bind("<Return>", self._on_return)
        self.entry.bind("<Escape>", lambda e: self._hide_popup())
        self.entry.bind("<FocusOut>", self._on_focus_out)
        self.entry.bind("<Destroy>", lambda e: self._destroy_popup())

        self._register_click_watcher()

    def _register_click_watcher(self):

        root = self.winfo_toplevel()
        if root in CTkAutocompleteEntry._bound_toplevels:
            return
        root.bind("<ButtonPress-1>", CTkAutocompleteEntry._on_any_click, add="+")
        CTkAutocompleteEntry._bound_toplevels.add(root)

    # ---------------- публичный API ----------------
    def get(self):
        return self.entry.get()

    def set(self, value):
        self.entry.delete(0, "end")
        self.entry.insert(0, value or "")

    def set_values(self, values):
        self.all_values = list(values or [])

    def focus_set(self):
        self.entry.focus_set()

    # ---------------- фильтрация ----------------
    def _match(self, typed):
        typed = typed.strip().lower()
        if not typed:
            return self.all_values[: self.MAX_MATCHES]
        starts = [v for v in self.all_values if v.lower().startswith(typed)]
        contains = [v for v in self.all_values if typed in v.lower() and v not in starts]
        return (starts + contains)[: self.MAX_MATCHES]

    def _on_keyrelease(self, event):
        if event.keysym in _IGNORED_KEYSYMS:
            return
        self._matches = self._match(self.get())
        if self._matches:
            self._show_popup()
        else:
            self._hide_popup()

    # ---------------- всплывающий список ----------------
    def _ensure_popup(self):
        if self.popup is not None:
            return
        self.popup = ctk.CTkToplevel(self)
        self.popup.overrideredirect(True)
        try:
            self.popup.attributes("-topmost", True)
        except Exception:
            pass
        frame_kwargs = {"corner_radius": 8, "border_width": 1}
        if self._popup_fg_color is not None:
            frame_kwargs["fg_color"] = self._popup_fg_color
        if self._popup_border_color is not None:
            frame_kwargs["border_color"] = self._popup_border_color
        self.popup_frame = ctk.CTkFrame(self.popup, **frame_kwargs)
        self.popup_frame.pack(fill="both", expand=True)
        self.popup.withdraw()

    def _show_popup(self):
        self._ensure_popup()
        for w in self.popup_frame.winfo_children():
            w.destroy()
        self._row_widgets = []
        self._highlight = -1

        shown = self._matches[: self.MAX_VISIBLE]
        for i, val in enumerate(shown):
            row = ctk.CTkLabel(
                self.popup_frame, text=val, anchor="w",
                height=self.ROW_HEIGHT, corner_radius=6,
                fg_color="transparent", cursor="hand2",
            )
            row.pack(fill="x", padx=3, pady=1)
            row.bind("<Button-1>", lambda e, v=val: self._commit(v))
            row.bind("<Enter>", lambda e, idx=i: self._set_highlight(idx))
            self._row_widgets.append(row)

        extra = len(self._matches) - len(shown)
        if extra > 0:
            more = ctk.CTkLabel(
                self.popup_frame, text=f"...ещё {extra}", anchor="w",
                height=20, text_color="gray50", font=ctk.CTkFont(size=11),
            )
            more.pack(fill="x", padx=6)

        self.update_idletasks()
        rows = len(shown)
        x = self.entry.winfo_rootx()
        y = self.entry.winfo_rooty() + self.entry.winfo_height() + 3
        w = max(self.entry.winfo_width(), 240)
        h = rows * (self.ROW_HEIGHT + 2) + (22 if extra > 0 else 0) + 10
        self.popup.geometry(f"{w}x{h}+{x}+{y}")
        self.popup.deiconify()
        self.popup.lift()

        if self not in CTkAutocompleteEntry._open_instances:
            CTkAutocompleteEntry._open_instances.append(self)

    def _hide_popup(self):
        if self.popup is not None:
            self.popup.withdraw()
        self._highlight = -1
        if self in CTkAutocompleteEntry._open_instances:
            CTkAutocompleteEntry._open_instances.remove(self)

    def _destroy_popup(self):
        if self in CTkAutocompleteEntry._open_instances:
            CTkAutocompleteEntry._open_instances.remove(self)
        if self.popup is not None:
            try:
                self.popup.destroy()
            except Exception:
                pass
        self.popup = None
        self.popup_frame = None

    def _set_highlight(self, idx):
        for i, row in enumerate(self._row_widgets):
            if i == idx:
                row.configure(fg_color=self._row_hover_color)
            else:
                row.configure(fg_color="transparent")
        self._highlight = idx

    # ---------------- закрытие по клику куда угодно в этом тулевеле ----------------
    @classmethod
    def _on_any_click(cls, event):
        for inst in list(cls._open_instances):
            inst._maybe_close_for_click(event)

    def _maybe_close_for_click(self, event):
        if self.popup is None or not self.popup.winfo_ismapped():
            return

        def inside(widget):
            try:
                wx, wy = widget.winfo_rootx(), widget.winfo_rooty()
                ww, wh = widget.winfo_width(), widget.winfo_height()
                return wx <= event.x_root <= wx + ww and wy <= event.y_root <= wy + wh
            except Exception:
                return False

        if inside(self.entry) or inside(self.popup):
            return  # клик по самому полю или по списку — не закрываем здесь

        self._hide_popup()
        typed = self.get().strip()
        if typed and self.on_select_callback:
            self.on_select_callback(typed)

    @classmethod
    def hide_all(cls):
        for inst in list(cls._open_instances):
            inst._hide_popup()

    # ---------------- клавиатура ----------------
    def _on_arrow_down(self, event):
        if self.popup is None or not self.popup.winfo_viewable():
            self._matches = self._match(self.get())
            if self._matches:
                self._show_popup()
            return "break"
        shown_count = min(len(self._matches), self.MAX_VISIBLE)
        if shown_count == 0:
            return "break"
        self._highlight = min(self._highlight + 1, shown_count - 1)
        self._set_highlight(self._highlight)
        return "break"

    def _on_arrow_up(self, event):
        if self.popup is None or not self.popup.winfo_viewable():
            return "break"
        self._highlight = max(self._highlight - 1, 0)
        self._set_highlight(self._highlight)
        return "break"

    def _on_return(self, event):
        if self.popup is not None and self.popup.winfo_viewable() and self._highlight >= 0:
            shown = self._matches[: self.MAX_VISIBLE]
            if self._highlight < len(shown):
                self._commit(shown[self._highlight])
                return "break"
        self._commit(self.get())
        return "break"

    def _commit(self, value):
        self.set(value)
        self._hide_popup()
        if self.on_select_callback:
            self.on_select_callback(value)

    # ---------------- потеря фокуса (например, Tab) ----------------
    def _on_focus_out(self, event=None):
        self.after(150, self._maybe_close_on_blur)

    def _maybe_close_on_blur(self):
        if self.popup is None or not self.popup.winfo_ismapped():
            return
        try:
            focused = self.focus_get()
        except Exception:
            focused = None
        if focused is self.entry:
            return
        self._hide_popup()
        if self.on_select_callback:
            self.on_select_callback(self.get())
