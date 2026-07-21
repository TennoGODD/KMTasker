# src/gui.py

import os
import sys
import json
import subprocess
import threading

import customtkinter as ctk
from tkinter import filedialog

import db
import theme as t
from paths import QUEUE_FILE, LOG_DIR, ICON_FILE, UI_CONFIG_FILE, ensure_queues_dir
from automation import (
    TaskExecutor, calculate_structure, AggregationError, LOG_FILE,
    get_api_settings, save_api_settings, test_api_connection,
)
from widgets import CTkAutocompleteEntry, show_error, show_info, ask_yesno

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

QUEUE_FILE = str(QUEUE_FILE)

KM_TYPE_OWN = "Собственные КМ"
KM_TYPE_PRINTED = "Типографские КМ"
NO_AGGREGATION = "Без агрегации"
MARKING_CZ = "Честный Знак"
MARKING_EZ = "Электронный Знак"

PREVIEW_DEBOUNCE_MS = 400

SIDEBAR_EXPANDED_WIDTH = 230
SIDEBAR_COLLAPSED_WIDTH = 48


def _load_sidebar_collapsed() -> bool:
    if UI_CONFIG_FILE.exists():
        try:
            data = json.loads(UI_CONFIG_FILE.read_text(encoding="utf-8"))
            return bool(data.get("sidebar_collapsed", False))
        except Exception:
            pass
    return False


def _save_sidebar_collapsed(value: bool) -> None:
    try:
        UI_CONFIG_FILE.write_text(
            json.dumps({"sidebar_collapsed": value}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass


class KMTaskerApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("KMTasker")
        self.geometry("1320x920")
        self.minsize(1100, 760)
        self.configure(fg_color=t.COLOR_BG)
        self._set_window_icon(self)

        # ---- состояние ----
        self.queue_data = {}       # iid -> spec (dict)
        self.row_frames = {}       # iid -> CTkFrame (карточка в очереди)
        self.active_iid = None     # выбранное задание (для "запустить выбранное")
        self._next_id = 1
        self._preview_after_id = None
        self._current_gtin = None
        self.agg_name_widgets = []  # [(box, optionmenu, StringVar, level), ...]

        self.products = []
        self.lines = []

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_main_area()

        self.after(150, self.auto_load_queue)
        self.after(50, lambda: self._async_reload_reference_data("Справочники загружены", is_startup=True))
        self.after(200, self._check_db_api_on_startup)
        self.protocol("WM_DELETE_WINDOW", self.on_close)


        self.bind("<Unmap>", self._on_main_window_state_changed)
        self.bind("<FocusOut>", self._on_main_window_state_changed)


        for delay in (0, 150, 400, 900):
            self.after(delay, self._maximize_window)

    def _on_main_window_state_changed(self, event):
        if event.widget is self:
            CTkAutocompleteEntry.hide_all()

    def _maximize_window(self):

        try:
            self.state("zoomed")  # Windows
        except Exception:
            try:
                self.attributes("-zoomed", True)  # некоторые Linux-DE
            except Exception:
                pass

   
    def _set_window_icon(self, win):
        icon = str(ICON_FILE)
        try:
            win.iconbitmap(icon)
        except Exception:
            return
        # customtkinter сбрасывает иконку окна вскоре после создания из-за
        # своей обработки тёмного заголовка — переустанавливаем через паузу.
        win.after(250, lambda: win.iconbitmap(icon) if win.winfo_exists() else None)

    def _setup_modal_dialog(self, win, width, height):
        win.geometry(f"{width}x{height}")

        win.minsize(width, height)
        self._set_window_icon(win)
        win.grab_set()

        state = {"warned_at": 0}

        def notice(text):
            import time as _time
            now = _time.time()
            if now - state["warned_at"] < 1.2:
                return 
            state["warned_at"] = now
            try:
                win.bell()
            except Exception:
                pass
            label = ctk.CTkLabel(
                win, text=text, fg_color=t.COLOR_RED, text_color="#1c1013",
                corner_radius=8, font=t.FONT_LABEL,
            )
            label.place(relx=0.5, rely=0.03, anchor="n")
            win.after(1800, lambda: label.destroy() if label.winfo_exists() else None)

        def on_focus_out(event):
            if event.widget is not win:
                return

            def check():
                if not win.winfo_exists():
                    return
                focused = win.focus_get()
                if focused is None or str(focused).find(str(win)) != 0:
                    win.lift()
                    win.focus_force()
                    notice("Сначала закройте это окно, чтобы вернуться к основному")

            win.after(120, check)

        def on_unmap(event):
            if event.widget is not win:
                return

            def restore():
                if not win.winfo_exists():
                    return  # окно уже закрыто/уничтожено — это не попытка свернуть
                win.deiconify()
                win.lift()
                win.focus_force()
                notice("Это окно нельзя свернуть, пока оно открыто")

            win.after(10, restore)

        win.bind("<FocusOut>", on_focus_out)
        win.bind("<Unmap>", on_unmap)


    def _build_sidebar(self):
        sidebar = ctk.CTkFrame(self, width=SIDEBAR_EXPANDED_WIDTH, corner_radius=0,
                                fg_color=t.COLOR_BG_SIDEBAR)
        sidebar.grid(row=0, column=0, sticky="nswe")
        sidebar.grid_propagate(False)
        self.sidebar = sidebar

        # Кнопка-стрелка сворачивания — единственное, что остаётся видимым
        # в свёрнутой узкой полоске; пакуется ДО sidebar_body, поэтому
        # переживает скрытие содержимого.
        self.sidebar_toggle_btn = ctk.CTkButton(
            sidebar, text="◀", width=28, height=28, font=t.FONT_LABEL,
            command=self.toggle_sidebar, **t.ghost_button_style(),
        )
        self.sidebar_toggle_btn.pack(pady=(14, 4))

        # Всё остальное содержимое сайдбара живёт в отдельном фрейме —
        # его целиком прячем при сворачивании, ничего больше не трогая.
        body = ctk.CTkFrame(sidebar, fg_color="transparent")
        body.pack(fill="both", expand=True)
        self.sidebar_body = body

        ctk.CTkLabel(body, text="📦 KMTasker", font=t.FONT_TITLE, text_color=t.COLOR_ACCENT).pack(
            padx=20, pady=(4, 0), anchor="w")
        ctk.CTkLabel(body, text="Создание заданий в БД", font=t.FONT_SUBTITLE,
                     text_color=t.COLOR_TEXT_MUTED).pack(padx=20, pady=(0, 20), anchor="w")

        ctk.CTkFrame(body, height=1, fg_color=t.COLOR_BORDER).pack(fill="x", padx=16, pady=(0, 16))

        def side_btn(text, command):
            return ctk.CTkButton(
                body, text=text, command=command, anchor="w",
                fg_color="transparent", text_color=t.COLOR_TEXT,
                hover_color=t.COLOR_SURFACE_2, font=t.FONT_LABEL, height=38,
            )

        side_btn("🔄  Обновить справочники", self.refresh_reference_data).pack(fill="x", padx=12, pady=3)
        side_btn("📤  Экспорт очереди", self.export_queue).pack(fill="x", padx=12, pady=3)
        side_btn("📥  Импорт очереди", self.import_queue).pack(fill="x", padx=12, pady=3)
        side_btn("🧹  Очистить очередь", self.clear_queue).pack(fill="x", padx=12, pady=3)
        ctk.CTkFrame(body, height=1, fg_color=t.COLOR_BORDER).pack(fill="x", padx=16, pady=16)
        side_btn("⚙️  Настройки БД", self.open_db_settings).pack(fill="x", padx=12, pady=3)
        side_btn("📁  Открыть папку логов", self.open_logs).pack(fill="x", padx=12, pady=3)
        # 🚮 вместо 🗑️ — та же корзина, но без модификатора стиля (U+FE0F),
        # который у этого конкретного эмодзи сбивал расчёт ширины текста
        # в Tk и сдвигал подпись вправо (заметно на широкой кнопке
        # сайдбара с anchor="w"; на узких центрированных кнопках очереди
        # тот же сдвиг маскировался).
        side_btn("🚮  Очистить лог", self.clear_log).pack(fill="x", padx=12, pady=3)

        ctk.CTkFrame(body, height=1, fg_color=t.COLOR_BORDER).pack(fill="x", padx=16, pady=16)
        side_btn("🔁  Перезапустить приложение", self.restart_application).pack(fill="x", padx=12, pady=3)

        self._sidebar_collapsed = _load_sidebar_collapsed()
        if self._sidebar_collapsed:
            # Применяем сохранённое состояние сразу, без анимации.
            self.sidebar_body.pack_forget()
            self.sidebar.configure(width=SIDEBAR_COLLAPSED_WIDTH)
            self.sidebar_toggle_btn.configure(text="▶")

    def toggle_sidebar(self):
        collapsed = not self._sidebar_collapsed
        self._sidebar_collapsed = collapsed
        _save_sidebar_collapsed(collapsed)
        self.sidebar_toggle_btn.configure(text="▶" if collapsed else "◀")

        # Мгновенная смена ширины одним шагом — пошаговая анимация
        # заставляла главную область пересчитывать раскладку на каждом
        # кадре и это выглядело как мерцание, а не плавное движение.
        if collapsed:
            self.sidebar_body.pack_forget()
            self.sidebar.configure(width=SIDEBAR_COLLAPSED_WIDTH)
        else:
            self.sidebar.configure(width=SIDEBAR_EXPANDED_WIDTH)
            self.sidebar_body.pack(fill="both", expand=True)

        # Короткая вспышка цвета самой кнопки — единственное, что реально
        # анимируется. Она не требует relayout'а (просто перекраска одной
        # маленькой кнопки), поэтому не мерцает, но даёт понять, что клик
        # сработал, а не выглядит немым мгновенным рывком.
        self.sidebar_toggle_btn.configure(fg_color=t.COLOR_ACCENT_SOFT)
        self.sidebar_toggle_btn.after(
            120, lambda: self.sidebar_toggle_btn.configure(fg_color="transparent")
        )

    def _build_main_area(self):
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=1, sticky="nswe", padx=20, pady=20)
        main.grid_rowconfigure(1, weight=1)  # очередь занимает всё оставшееся место
        main.grid_columnconfigure(0, weight=1)

        self._build_task_form(main)
        self._build_queue_section(main)
        self._build_run_bar(main)

    # ---------------- Карточка "Новое задание" ----------------
    def _build_task_form(self, parent):
        card = ctk.CTkFrame(parent, corner_radius=14, fg_color=t.COLOR_SURFACE,
                             border_width=1, border_color=t.COLOR_BORDER_SOFT, height=480)
        card.grid(row=0, column=0, sticky="we", pady=(0, 16))
        card.grid_propagate(False)
        card.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkLabel(card, text="Новое задание", font=t.FONT_SECTION, text_color=t.COLOR_TEXT).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=20, pady=(16, 10))

        ctk.CTkLabel(card, text="Продукт", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).grid(
            row=1, column=0, sticky="w", padx=20)
        self.product_field = CTkAutocompleteEntry(
            card, values=self.products, width=380,
            placeholder_text="Начните вводить название...",
            on_select=self.on_product_selected,
            **t.autocomplete_style(),
        )
        self.product_field.grid(row=2, column=0, sticky="we", padx=20, pady=(2, 14))

        ctk.CTkLabel(card, text="Линия", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).grid(
            row=1, column=1, sticky="w", padx=20)
        self.line_field = CTkAutocompleteEntry(
            card, values=self.lines, width=280,
            placeholder_text="Название линии...",
            on_select=lambda v: None,
            **t.autocomplete_style(),
        )
        self.line_field.grid(row=2, column=1, sticky="we", padx=20, pady=(2, 14))

        row3 = ctk.CTkFrame(card, fg_color="transparent")
        row3.grid(row=3, column=0, columnspan=2, sticky="we", padx=20, pady=(0, 4))

        level_box = ctk.CTkFrame(row3, fg_color="transparent")
        level_box.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(level_box, text="Уровень агрегации", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        self.level_var = ctk.StringVar(value=NO_AGGREGATION)
        self.level_menu = ctk.CTkOptionMenu(
            level_box, values=[NO_AGGREGATION], variable=self.level_var,
            command=self.on_level_selected, width=170,
            fg_color=t.COLOR_SURFACE_2, button_color=t.COLOR_ACCENT,
            button_hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_TEXT,
            dropdown_fg_color=t.COLOR_SURFACE, dropdown_hover_color=t.COLOR_SURFACE_2,
            dropdown_text_color=t.COLOR_TEXT,
        )
        self.level_menu.pack(anchor="w", pady=(4, 0))

        qty_box = ctk.CTkFrame(row3, fg_color="transparent")
        qty_box.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(qty_box, text="Количество", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        qty_stepper = ctk.CTkFrame(qty_box, fg_color="transparent")
        qty_stepper.pack(anchor="w", pady=(4, 0))
        self.quantity_var = ctk.StringVar(value="1")
        ctk.CTkButton(qty_stepper, text="\u2212", width=32, height=32,
                      fg_color=t.COLOR_SURFACE_2, hover_color=t.COLOR_SURFACE_3, text_color=t.COLOR_TEXT,
                      command=lambda: self._step_quantity(-1)).pack(side="left")
        ctk.CTkEntry(qty_stepper, textvariable=self.quantity_var, width=64, height=32,
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT,
                     justify="center").pack(side="left", padx=6)
        ctk.CTkButton(qty_stepper, text="+", width=32, height=32,
                      fg_color=t.COLOR_SURFACE_2, hover_color=t.COLOR_SURFACE_3, text_color=t.COLOR_TEXT,
                      command=lambda: self._step_quantity(1)).pack(side="left")
        self.quantity_var.trace_add("write", lambda *a: self._schedule_preview_update())

        km_box = ctk.CTkFrame(row3, fg_color="transparent")
        km_box.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(km_box, text="Тип КМ", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        self.km_type_switch_var = ctk.BooleanVar(value=False)
        self.km_switch_label_var = ctk.StringVar(value=KM_TYPE_OWN)
        switch_row = ctk.CTkFrame(km_box, fg_color="transparent")
        switch_row.pack(anchor="w", pady=(6, 0))
        ctk.CTkSwitch(
            switch_row, text="", variable=self.km_type_switch_var,
            onvalue=True, offvalue=False, command=self._on_km_switch, width=40,
            fg_color=t.COLOR_SURFACE_3, progress_color=t.COLOR_ACCENT, button_color=t.COLOR_TEXT,
        ).pack(side="left")
        ctk.CTkLabel(switch_row, textvariable=self.km_switch_label_var, font=t.FONT_LABEL,
                     text_color=t.COLOR_TEXT).pack(side="left", padx=(8, 0))

        preview_box = ctk.CTkFrame(row3, fg_color="transparent")
        preview_box.pack(side="right")
        self.preview_var = ctk.StringVar(value="Итого КМ: \u2014")
        ctk.CTkLabel(preview_box, textvariable=self.preview_var, font=("Segoe UI", 15, "bold"),
                     text_color=t.COLOR_GREEN).pack(anchor="e")

        row4 = ctk.CTkFrame(card, fg_color="transparent")
        row4.grid(row=4, column=0, columnspan=2, sticky="we", padx=20, pady=(14, 4))

        marking_box = ctk.CTkFrame(row4, fg_color="transparent")
        marking_box.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(marking_box, text="Тип маркировки", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        self.marking_var = ctk.StringVar(value=MARKING_CZ)
        self.marking_menu = ctk.CTkOptionMenu(
            marking_box, values=[MARKING_CZ, MARKING_EZ], variable=self.marking_var,
            width=200, fg_color=t.COLOR_SURFACE_2, button_color=t.COLOR_ACCENT,
            button_hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_TEXT,
            dropdown_fg_color=t.COLOR_SURFACE, dropdown_hover_color=t.COLOR_SURFACE_2,
            dropdown_text_color=t.COLOR_TEXT,
        )
        self.marking_menu.pack(anchor="w", pady=(4, 0))

        row5 = ctk.CTkFrame(card, fg_color="transparent")
        row5.grid(row=5, column=0, columnspan=2, sticky="we", padx=20, pady=(0, 4))

        shift_box = ctk.CTkFrame(row5, fg_color="transparent")
        shift_box.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(shift_box, text="Смена", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        self.shift_var = ctk.StringVar(value="")
        ctk.CTkEntry(shift_box, textvariable=self.shift_var, width=80, placeholder_text="№",
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT).pack(
            anchor="w", pady=(4, 0))

        stock_box = ctk.CTkFrame(row5, fg_color="transparent")
        stock_box.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(stock_box, text="Партия", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        self.stock_var = ctk.StringVar(value="")
        ctk.CTkEntry(stock_box, textvariable=self.stock_var, width=80, placeholder_text="№",
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT).pack(
            anchor="w", pady=(4, 0))

        boiler_box = ctk.CTkFrame(row5, fg_color="transparent")
        boiler_box.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(boiler_box, text="Варка", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        self.boiler_var = ctk.StringVar(value="")
        ctk.CTkEntry(boiler_box, textvariable=self.boiler_var, width=80, placeholder_text="№",
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT).pack(
            anchor="w", pady=(4, 0))

        self.agg_names_frame = ctk.CTkFrame(card, fg_color="transparent", height=60)
        self.agg_names_frame.grid(row=6, column=0, columnspan=2, sticky="we", padx=20, pady=(6, 4))
        self.agg_names_frame.grid_propagate(False)

        add_row = ctk.CTkFrame(card, fg_color="transparent")
        add_row.grid(row=7, column=0, columnspan=2, sticky="we", padx=20, pady=(10, 18))
        ctk.CTkButton(
            add_row, text="\u2795  Добавить в очередь", command=self.add_to_queue,
            height=40, font=("Segoe UI", 13, "bold"),
            fg_color=t.COLOR_ACCENT, hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_ACCENT_TEXT_ON,
        ).pack(side="right")

    def _on_km_switch(self):
        self.km_switch_label_var.set(KM_TYPE_PRINTED if self.km_type_switch_var.get() else KM_TYPE_OWN)

    def _step_quantity(self, delta):
        try:
            v = int(self.quantity_var.get())
        except ValueError:
            v = 1
        v = max(1, v + delta)
        self.quantity_var.set(str(v))

    # ---------------- Секция очереди ----------------
    def _build_queue_section(self, parent):
        section = ctk.CTkFrame(parent, corner_radius=14, fg_color=t.COLOR_SURFACE,
                                border_width=1, border_color=t.COLOR_BORDER_SOFT)
        section.grid(row=1, column=0, sticky="nswe", pady=(0, 16))
        section.grid_rowconfigure(1, weight=1)
        section.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(section, text="\U0001F4CB Очередь заданий", font=t.FONT_SECTION,
                     text_color=t.COLOR_TEXT).grid(row=0, column=0, sticky="w", padx=20, pady=(16, 8))


        self.queue_scroll = ctk.CTkScrollableFrame(
            section, fg_color="transparent", height=340,
            scrollbar_button_color=t.COLOR_SURFACE_3,
            scrollbar_button_hover_color=t.COLOR_ACCENT,
        )
        self.queue_scroll.grid(row=1, column=0, sticky="nswe", padx=12, pady=(0, 12))
        self.queue_scroll.grid_columnconfigure(0, weight=1)

        # Привяжем скролл мышью к очереди и секции
        def _on_mousewheel(event):
            self.queue_scroll._parent_canvas.yview_scroll(int(-18*(event.delta/120)), "units")

        section.bind("<MouseWheel>", _on_mousewheel)
        self.queue_scroll.bind("<MouseWheel>", _on_mousewheel)
        self.queue_scroll.bind_all("<MouseWheel>", lambda e: _on_mousewheel(e) if section.winfo_containing(e.x_root, e.y_root) else None)

        self._refresh_queue_view()

    # ---------------- Нижняя панель запуска ----------------
    def _build_run_bar(self, parent):
        bar = ctk.CTkFrame(parent, corner_radius=14, fg_color=t.COLOR_SURFACE,
                            border_width=1, border_color=t.COLOR_BORDER_SOFT)
        bar.grid(row=2, column=0, sticky="we")

        btn_row = ctk.CTkFrame(bar, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=12)

        self.run_single_btn = ctk.CTkButton(
            btn_row, text="\u25B6\uFE0F  Запустить выбранное", command=self.start_single_task,
            fg_color=t.COLOR_GREEN, hover_color=t.COLOR_GREEN_HOVER, text_color=t.COLOR_ACCENT_TEXT_ON,
            height=40, font=("Segoe UI", 13, "bold"),
        )
        self.run_single_btn.pack(side="left", padx=(0, 10))

        self.run_queue_btn = ctk.CTkButton(
            btn_row, text="\U0001F680  Запустить очередь", command=self.start_queue,
            fg_color=t.COLOR_GREEN, hover_color=t.COLOR_GREEN_HOVER, text_color=t.COLOR_ACCENT_TEXT_ON,
            height=40, font=("Segoe UI", 13, "bold"),
        )
        self.run_queue_btn.pack(side="left")

        # Индикатор прогресса и статусные строки скрыты, чтобы отдать место
        # очереди заданий: виджеты создаются, но НЕ пакуются — существующие
        # вызовы .set()/.configure() по всему коду остаются рабочими.
        self.progress = ctk.CTkProgressBar(bar, height=10, fg_color=t.COLOR_SURFACE_2,
                                            progress_color=t.COLOR_ACCENT)
        self.progress.set(0)

        self.task_status = ctk.CTkLabel(bar, text="", font=t.FONT_SMALL, text_color=t.COLOR_TEXT_MUTED)

        self.status_var = ctk.StringVar(value="Готов к работе")

   
    def _load_reference_data(self, show_errors=False):

        try:
            self.products = db.fetch_products()
        except Exception as e:
            self.products = []
            if show_errors:
                show_error(self, "Ошибка БД", f"Не удалось загрузить список продуктов:\n{e}")
        try:
            self.lines = db.fetch_lines()
        except Exception as e:
            self.lines = []
            if show_errors:
                show_error(self, "Ошибка БД", f"Не удалось загрузить список линий:\n{e}")

    def refresh_reference_data(self):
        self._async_reload_reference_data("Справочники обновлены из БД", show_success_msg=True)

    def _async_reload_reference_data(self, ok_status, is_startup=False, show_success_msg=False):
        self.status_var.set("Загрузка справочников из БД...")

        def worker():
            try:
                products = db.fetch_products()
                lines = db.fetch_lines()
                err = None
            except Exception as e:
                products, lines, err = [], [], str(e)
            self.after(0, lambda: self._apply_reference_data(products, lines, err, ok_status, is_startup, show_success_msg))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_reference_data(self, products, lines, err, ok_status, is_startup=False, show_success_msg=False):
        self.products = products
        self.lines = lines
        self.product_field.set_values(products)
        self.line_field.set_values(lines)
        if err:
            self.status_var.set("Подключитесь к БД через ⚙️ Настройки")
            if not is_startup:
                show_error(self,
                    "Ошибка БД",
                    f"Не удалось загрузить справочники:\n{err}\n\n"
                    "Проверьте настройки подключения (⚙️ Настройки БД).",
                )
        else:
            self.status_var.set(ok_status)
            if show_success_msg:
                show_info(self, "Успех", "✅ Справочники успешно обновлены!")

    # ======================================================================
    # Проверка БД и API при запуске
    # ======================================================================
    def _check_db_api_on_startup(self):
        def worker():
            db_ok = False
            api_ok = False
            try:
                ok, _ = db.test_connection()
                db_ok = ok
            except Exception:
                db_ok = False
            try:
                api_settings = get_api_settings()
                ok, _ = test_api_connection(api_settings["api_host"], api_settings["api_port"])
                api_ok = ok
            except Exception:
                api_ok = False

            self.after(0, lambda: self._handle_startup_connection_check(db_ok, api_ok))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_startup_connection_check(self, db_ok, api_ok):
        if not db_ok or not api_ok:
            win = ctk.CTkToplevel(self)
            win.title("Настройка подключений")
            self._setup_modal_dialog(win, 500, 320)

            msg_frame = ctk.CTkFrame(win, fg_color="transparent")
            msg_frame.pack(fill="both", expand=True, padx=24, pady=24)

            ctk.CTkLabel(msg_frame, text="⚠️ Ошибка подключения", font=t.FONT_SECTION,
                         text_color=t.COLOR_TEXT).pack(anchor="w", pady=(0, 12))

            status_text = "Пожалуйста, настройте подключения для работы приложения:\n\n"
            if not db_ok:
                status_text += "❌ База данных недоступна\n"
            if not api_ok:
                status_text += "❌ REST API недоступен\n"

            ctk.CTkLabel(msg_frame, text=status_text, font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED,
                         justify="left").pack(anchor="w", pady=(0, 12))

            btn_frame = ctk.CTkFrame(win, fg_color="transparent")
            btn_frame.pack(side="bottom", pady=16, padx=24, fill="x")

            def open_settings():
                win.destroy()
                self.open_db_settings()

            ctk.CTkButton(
                btn_frame, text="⚙️  Открыть настройки", command=open_settings,
                fg_color=t.COLOR_ACCENT, hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_ACCENT_TEXT_ON,
                height=40,
            ).pack(fill="x", padx=(0, 10), side="left", expand=True)

            ctk.CTkButton(
                btn_frame, text="Закрыть", command=win.destroy,
                fg_color=t.COLOR_SURFACE_2, hover_color=t.COLOR_SURFACE_3, text_color=t.COLOR_TEXT,
                height=40,
            ).pack(fill="x", side="left", expand=True)

    # ======================================================================
    # Настройки подключения к БД
    # ======================================================================
    def open_db_settings(self):
        current = db.get_db_settings()
        current_api = get_api_settings()

        win = ctk.CTkToplevel(self)
        win.title("Настройки подключения")
        self._setup_modal_dialog(win, 600, 800)

     
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(side="bottom", pady=16)

        status_label = ctk.CTkLabel(win, text="", font=t.FONT_SMALL, wraplength=420, justify="left")
        status_label.pack(side="bottom", padx=24, pady=(4, 0), anchor="w")

        content = ctk.CTkFrame(win, fg_color="transparent")
        content.pack(side="top", fill="both", expand=True)

        fields = {}
        api_fields = {}

        def add_field(parent_frame, label_text, key, store, show=None):
            ctk.CTkLabel(parent_frame, text=label_text, font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(
                anchor="w", padx=24, pady=(14, 2))
            var = ctk.StringVar(value=str(store.get(key, "")))
            entry = ctk.CTkEntry(parent_frame, textvariable=var, width=540, show=show,
                                  fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT)
            entry.pack(padx=24, fill="x")
            return var

        ctk.CTkLabel(content, text="База данных (PostgreSQL) — справочники", font=t.FONT_SECTION,
                     text_color=t.COLOR_TEXT).pack(anchor="w", padx=24, pady=(16, 0))
        fields["host"] = add_field(content, "Хост (host)", "host", current)
        fields["port"] = add_field(content, "Порт (port)", "port", current)
        fields["dbname"] = add_field(content, "Имя базы данных (dbname)", "dbname", current)
        fields["user"] = add_field(content, "Пользователь (user)", "user", current)
        fields["password"] = add_field(content, "Пароль (password)", "password", current, show="*")

        ctk.CTkFrame(content, height=1, fg_color=t.COLOR_BORDER).pack(fill="x", padx=24, pady=(18, 0))
        ctk.CTkLabel(content, text="REST API DMC — создание заданий", font=t.FONT_SECTION,
                     text_color=t.COLOR_TEXT).pack(anchor="w", padx=24, pady=(14, 0))
        api_fields["api_host"] = add_field(content, "Хост API (host)", "api_host", current_api)
        api_fields["api_port"] = add_field(content, "Порт API (port)", "api_port", current_api)

        buttons = {}

        def set_buttons_busy(busy):
            state = "disabled" if busy else "normal"
            for b in buttons.values():
                b.configure(state=state)

        def do_test_db():
            # Важно: проверяем именно то, что СЕЙЧАС введено в полях,
            # а не сохранённые ранее настройки.
            host = fields["host"].get().strip()
            port = fields["port"].get().strip()
            dbname = fields["dbname"].get().strip()
            user = fields["user"].get().strip()
            password = fields["password"].get()

            status_label.configure(text="Проверка подключения к БД...", text_color=t.COLOR_TEXT_MUTED)
            set_buttons_busy(True)

            def worker():
                ok, err = db.test_connection_with(host, port, dbname, user, password)
                win.after(0, lambda: on_test_done("БД", ok, err))

            threading.Thread(target=worker, daemon=True).start()

        def do_test_api():
            api_host = api_fields["api_host"].get().strip()
            api_port = api_fields["api_port"].get().strip()

            status_label.configure(text="Проверка подключения к API...", text_color=t.COLOR_TEXT_MUTED)
            set_buttons_busy(True)

            def worker():
                ok, err = test_api_connection(api_host, api_port)
                win.after(0, lambda: on_test_done("API", ok, err))

            threading.Thread(target=worker, daemon=True).start()

        def on_test_done(label, ok, err):
            set_buttons_busy(False)
            if ok:
                status_label.configure(text=f"✅ Подключение к {label} успешно", text_color=t.COLOR_GREEN)
            else:
                status_label.configure(text=f"❌ Ошибка подключения к {label}: {err}", text_color=t.COLOR_RED)

        def do_save():
            host = fields["host"].get().strip()
            port = fields["port"].get().strip()
            dbname = fields["dbname"].get().strip()
            user = fields["user"].get().strip()
            password = fields["password"].get()
            api_host = api_fields["api_host"].get().strip()
            api_port = api_fields["api_port"].get().strip()
            if not host or not port or not dbname or not user:
                status_label.configure(text="Заполните хост, порт, имя БД и пользователя.", text_color=t.COLOR_RED)
                return
            if not api_host or not api_port:
                status_label.configure(text="Заполните хост и порт REST API.", text_color=t.COLOR_RED)
                return
            db.save_db_settings(host, port, dbname, user, password)
            save_api_settings(api_host, api_port)
            win.destroy()
            
            self._async_reload_reference_data("Справочники обновлены из БД")

        buttons["test_db"] = ctk.CTkButton(btns, text="Проверить БД", command=do_test_db, width=140,
                                            fg_color=t.COLOR_CYAN_SOFT, hover_color=t.COLOR_SURFACE_3,
                                            text_color=t.COLOR_CYAN, border_width=1, border_color=t.COLOR_CYAN)
        buttons["test_api"] = ctk.CTkButton(btns, text="Проверить API", command=do_test_api, width=140,
                                             fg_color=t.COLOR_CYAN_SOFT, hover_color=t.COLOR_SURFACE_3,
                                             text_color=t.COLOR_CYAN, border_width=1, border_color=t.COLOR_CYAN)
        buttons["save"] = ctk.CTkButton(btns, text="💾 Сохранить", command=do_save, width=130,
                                         fg_color=t.COLOR_ACCENT, hover_color=t.COLOR_ACCENT_HOVER,
                                         text_color=t.COLOR_ACCENT_TEXT_ON)
        buttons["cancel"] = ctk.CTkButton(btns, text="Отмена", command=win.destroy, width=100,
                                           fg_color=t.COLOR_SURFACE_2, hover_color=t.COLOR_SURFACE_3,
                                           text_color=t.COLOR_TEXT)
        for b in (buttons["test_db"], buttons["test_api"], buttons["save"], buttons["cancel"]):
            b.pack(side="left", padx=6)


    # ======================================================================
    # Продукт / уровень агрегации / динамические поля
    # ======================================================================
    def on_product_selected(self, value=None):
        self._refresh_levels_for_product()

    def _refresh_levels_for_product(self):
        product = self.product_field.get().strip()
        self._current_gtin = None
        levels = []
        if product:
            try:
                self._current_gtin = db.fetch_gtin(product)
                if self._current_gtin:
                    levels = db.fetch_aggregation_levels(self._current_gtin)
            except Exception as e:
                show_error(self, "Ошибка БД", f"Не удалось получить агрегаты продукта:\n{e}")

        values = [NO_AGGREGATION] + [f"{lv} уровень" for lv in levels]
        self.level_menu.configure(values=values)
        self.level_var.set(NO_AGGREGATION)
        self._rebuild_agg_name_widgets(None)
        self._schedule_preview_update()

    def _get_selected_level(self):
        val = self.level_var.get().strip()
        if not val or val == NO_AGGREGATION:
            return None
        try:
            return int(val.split(" ")[0])
        except (ValueError, IndexError):
            return None

    def on_level_selected(self, value=None):
        level = self._get_selected_level()
        self._rebuild_agg_name_widgets(level)
        self._schedule_preview_update()

    def _rebuild_agg_name_widgets(self, level):
        for w in self.agg_names_frame.winfo_children():
            w.destroy()
        self.agg_name_widgets = []

        if level is None:
            return

        for lv in range(0, level + 1):
            box = ctk.CTkFrame(self.agg_names_frame, fg_color="transparent")
            box.pack(side="left", padx=(0, 20))
            ctk.CTkLabel(box, text=f"Агрегат {lv} ур.", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")

            names = []
            if self._current_gtin:
                try:
                    names = db.fetch_aggregate_names(self._current_gtin, lv)
                except Exception as e:
                    show_error(self, "Ошибка БД", f"Не удалось получить агрегаты уровня {lv}:\n{e}")

            var = ctk.StringVar(value=(names[0] if names else ""))
            menu = ctk.CTkOptionMenu(
                box, values=(names if names else ["\u2014"]), variable=var,
                command=lambda v: self._schedule_preview_update(), width=190,
                fg_color=t.COLOR_SURFACE_2, button_color=t.COLOR_ACCENT,
                button_hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_TEXT,
                dropdown_fg_color=t.COLOR_SURFACE, dropdown_hover_color=t.COLOR_SURFACE_2,
                dropdown_text_color=t.COLOR_TEXT,
            )
            menu.pack(anchor="w", pady=(4, 0))
            self.agg_name_widgets.append((box, menu, var, lv))

    def _get_current_agg_names(self):
        return {lv: var.get().strip() for (box, menu, var, lv) in self.agg_name_widgets}

    # ======================================================================
    # Предпросмотр итогового количества КМ
    # ======================================================================
    def _schedule_preview_update(self):
        if self._preview_after_id:
            self.after_cancel(self._preview_after_id)
        self._preview_after_id = self.after(PREVIEW_DEBOUNCE_MS, self._update_amount_preview)

    def _update_amount_preview(self):
        try:
            quantity = int(self.quantity_var.get())
        except ValueError:
            self.preview_var.set("Итого КМ: \u2014")
            return

        level = self._get_selected_level()
        if level is None:
            self.preview_var.set(f"Итого КМ: {quantity}")
            return
        if not self._current_gtin:
            self.preview_var.set("Итого КМ: \u2014")
            return

        agg_names = self._get_current_agg_names()
        try:
            amount, _ = calculate_structure(self._current_gtin, level, agg_names, quantity)
            self.preview_var.set(f"Итого КМ: {amount}")
        except AggregationError:
            self.preview_var.set("Итого КМ: \u2014")
        except Exception:
            self.preview_var.set("Итого КМ: \u2014")

    # ======================================================================
    # Проверка существования продукта/линии в справочниках
    # ======================================================================
    def _resolve_existing(self, value, known_values):
        """Регистронезависимо ищет value среди known_values.
        Возвращает точное значение из списка либо None, если такого нет."""
        value_norm = value.strip().lower()
        for v in known_values:
            if v.lower() == value_norm:
                return v
        return None

    # ======================================================================
    # Сбор / валидация формы -> spec
    # ======================================================================
    def _build_spec_from_form(self):
        product_typed = self.product_field.get().strip()
        line_typed = self.line_field.get().strip()
        if not product_typed or not line_typed:
            show_error(self, "Ошибка", "Выберите продукт и линию")
            return None

        product = self._resolve_existing(product_typed, self.products)
        if product is None:
            show_error(self,
                "Ошибка",
                f"Продукт «{product_typed}» не найден в справочнике.\n"
                "Выберите вариант из выпадающего списка.",
            )
            return None

        line = self._resolve_existing(line_typed, self.lines)
        if line is None:
            show_error(self,
                "Ошибка",
                f"Линия «{line_typed}» не найдена в справочнике.\n"
                "Выберите вариант из выпадающего списка.",
            )
            return None

        try:
            quantity = int(self.quantity_var.get())
            if quantity < 1:
                raise ValueError
        except ValueError:
            show_error(self, "Ошибка", "Количество должно быть целым положительным числом")
            return None

        level = self._get_selected_level()
        agg_names = {}
        if level is not None:
            agg_names = self._get_current_agg_names()
            for lv in range(0, level + 1):
                if not agg_names.get(lv):
                    show_error(self, "Ошибка", f"Выберите агрегат уровня {lv}")
                    return None

        use_printed_dm = bool(self.km_type_switch_var.get())

        marking = self.marking_var.get()
        marking_code = "CZ" if marking == MARKING_CZ else "EZ"

        shift_number = self.shift_var.get().strip()
        stock_number = self.stock_var.get().strip()
        boiler_number = self.boiler_var.get().strip()

        spec = {
            "product": product,
            "line": line,
            "level": level,
            "agg_names": agg_names,
            "quantity": quantity,
            "use_printed_dm": use_printed_dm,
            "marking_system": marking_code,
            "shift_number": shift_number if shift_number else None,
            "stock_number": stock_number if stock_number else None,
            "boiler_number": boiler_number if boiler_number else None,
        }
        spec["_amount"] = self._compute_amount_for_spec(spec)
        return spec

    @staticmethod
    def _build_agg_display(level, agg_names):
        if level is None:
            return NO_AGGREGATION
        parts = [f"{lv}ур:{agg_names.get(lv, '')}" for lv in range(0, level + 1)]
        return ", ".join(parts)

    def _compute_amount_for_spec(self, spec):
        try:
            if spec["level"] is None:
                return spec["quantity"]
            gtin = db.fetch_gtin(spec["product"])
            if not gtin:
                return "?"
            amount, _ = calculate_structure(gtin, spec["level"], spec["agg_names"], spec["quantity"])
            return amount
        except Exception:
            return "?"

    # ======================================================================
    # Очередь: рендеринг карточек
    # ======================================================================
    def _refresh_queue_view(self):
        for w in self.queue_scroll.winfo_children():
            w.destroy()
        self.row_frames = {}

        if not self.queue_data:
            ctk.CTkLabel(
                self.queue_scroll, text="Очередь пуста \u2014 добавьте задание выше",
                text_color=t.COLOR_TEXT_MUTED, font=t.FONT_LABEL,
            ).pack(pady=30)
            return

        for iid, spec in self.queue_data.items():
            self._build_queue_row(iid, spec)

    @staticmethod
    def _ellipsize(text, max_len):
        text = str(text)
        return text if len(text) <= max_len else text[: max_len - 1] + "…"

    def _build_queue_row(self, iid, spec):
        is_active = (iid == self.active_iid)
        row = ctk.CTkFrame(
            self.queue_scroll, corner_radius=10, fg_color=t.COLOR_SURFACE_2,
            border_width=2,
            border_color=(t.COLOR_ACCENT if is_active else t.COLOR_BORDER_SOFT),
        )
        row.pack(fill="x", padx=4, pady=5)
        self.row_frames[iid] = row

        # info пакуется ПОСЛЕ кнопок и бейджа (в самом низу метода):
        # pack отдаёт место в порядке упаковки, поэтому длинные названия
        # линии/агрегатов больше не могут вытеснить кнопки за край карточки.
        info = ctk.CTkFrame(row, fg_color="transparent")

        title = ctk.CTkLabel(info, text=self._ellipsize(spec["product"], 70),
                             font=t.FONT_ROW_TITLE, text_color=t.COLOR_TEXT, anchor="w")
        title.pack(fill="x")

        agg_display = self._build_agg_display(spec["level"], spec["agg_names"])
        amount = spec.get("_amount", "?")
        sub_text = (
            f"Линия: {self._ellipsize(spec['line'], 40)}   \u2022   "
            f"{self._ellipsize(agg_display, 70)}   \u2022   "
            f"Кол-во: {spec['quantity']} \u2192 Итого: {amount} КМ"
        )
        sub = ctk.CTkLabel(info, text=sub_text, font=t.FONT_ROW_SUB, text_color=t.COLOR_TEXT_MUTED, anchor="w")
        sub.pack(fill="x", pady=(2, 0))

        marking_system = spec.get("marking_system", "CZ")
        marking_text = "Честный Знак" if marking_system == "CZ" else "Электронный Знак"
        optional_parts = [f"Маркировка: {marking_text}"]

        if spec.get("shift_number"):
            optional_parts.append(f"Смена: {spec['shift_number']}")
        if spec.get("stock_number"):
            optional_parts.append(f"Партия: {spec['stock_number']}")
        if spec.get("boiler_number"):
            optional_parts.append(f"Варка: {spec['boiler_number']}")

        # Тип маркировки показываем ВСЕГДА (раньше строка появлялась только
        # при заполненных смене/партии/варке — маркировку не было видно).
        optional_text = "   •   ".join(optional_parts)
        optional_label = ctk.CTkLabel(info, text=optional_text, font=t.FONT_ROW_SUB,
                                     text_color=t.COLOR_TEXT_MUTED, anchor="w")
        optional_label.pack(fill="x", pady=(2, 0))
        for w in (row, info, title, sub, optional_label):
            w.bind("<Button-1>", lambda e, i=iid: self._select_row(i))

        km_text = KM_TYPE_PRINTED if spec["use_printed_dm"] else KM_TYPE_OWN
        if spec["use_printed_dm"]:
            badge_fg, badge_text = t.COLOR_PINK_SOFT, t.COLOR_PINK
        else:
            badge_fg, badge_text = t.COLOR_GREEN_SOFT, t.COLOR_GREEN
        badge = ctk.CTkLabel(
            row, text=km_text, font=t.FONT_SMALL, corner_radius=8,
            fg_color=badge_fg, text_color=badge_text, width=130, height=26,
        )
        badge.pack(side="right", padx=(0, 4))

        # Кнопки действий — с подписями, чтобы было однозначно понятно
        # назначение каждой (иконки-эмодзи сами по себе не всегда читаются).
        actions = ctk.CTkFrame(row, fg_color="transparent")
        actions.pack(side="right", padx=10)
        ctk.CTkButton(
            actions, text="\u270F\uFE0F Изменить", width=112, height=32,
            fg_color=t.COLOR_SURFACE_3, hover_color=t.COLOR_ACCENT_SOFT, text_color=t.COLOR_TEXT,
            command=lambda i=iid: self.edit_task(i),
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            actions, text="\U0001F4CB Копия", width=100, height=32,
            fg_color=t.COLOR_SURFACE_3, hover_color=t.COLOR_ACCENT_SOFT, text_color=t.COLOR_TEXT,
            command=lambda i=iid: self.duplicate_task(i),
        ).pack(side="left", padx=3)
        ctk.CTkButton(
            actions, text="\U0001F5D1\uFE0F Удалить", width=110, height=32,
            fg_color=t.COLOR_RED_SOFT, hover_color=t.COLOR_RED, text_color=t.COLOR_RED,
            command=lambda i=iid: self.remove_task(i),
        ).pack(side="left", padx=3)

        info.pack(side="left", fill="both", expand=True, padx=14, pady=10)

    def _select_row(self, iid):
        self.active_iid = iid
        spec = self.queue_data.get(iid)
        for i, frame in self.row_frames.items():
            active = (i == iid)
            frame.configure(border_color=(t.COLOR_ACCENT if active else t.COLOR_BORDER_SOFT))
        if spec:
            self.status_var.set(f"Выбрано: {spec['product'][:50]}")

    # ======================================================================
    # Очередь: действия
    # ======================================================================
    def add_to_queue(self):
        spec = self._build_spec_from_form()
        if spec is None:
            return
        iid = f"task_{self._next_id}"
        self._next_id += 1
        self.queue_data[iid] = spec
        self._refresh_queue_view()
        self.status_var.set(f"Добавлено: {spec['product'][:40]}...")

    def remove_task(self, iid):
        self.queue_data.pop(iid, None)
        if self.active_iid == iid:
            self.active_iid = None
        self._refresh_queue_view()
        self.status_var.set("Задание удалено из очереди")

    def clear_queue(self):
        if not self.queue_data:
            show_info(self, "Очистить очередь", "Очередь уже пуста")
            return
        if ask_yesno(self, "Очистить очередь", "Удалить все задания из очереди?"):
            self.queue_data.clear()
            self.active_iid = None
            self._refresh_queue_view()
            self.status_var.set("Очередь очищена")

    def duplicate_task(self, iid):
        src = self.queue_data.get(iid)
        if not src:
            return
        spec = dict(src)
        spec["agg_names"] = dict(src["agg_names"])
        new_iid = f"task_{self._next_id}"
        self._next_id += 1
        self.queue_data[new_iid] = spec
        self._refresh_queue_view()
        self.status_var.set("Задание дублировано")

    # ======================================================================
    # Редактирование задания (отдельное окно)
    # ======================================================================
    def edit_task(self, iid):
        spec = self.queue_data.get(iid)
        if not spec:
            return

        win = ctk.CTkToplevel(self)
        win.title("Редактирование задания")
        self._setup_modal_dialog(win, 900, 760)

        # Кнопки пакуем СНИЗУ и ПЕРВЫМИ — резервируем им место, чтобы они
        # не могли "уехать" за пределы окна независимо от высоты контента.
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(side="bottom", pady=18)

        content = ctk.CTkFrame(win, fg_color="transparent")
        content.pack(side="top", fill="both", expand=True)

        state = {"gtin": None, "agg_widgets": []}

        ctk.CTkLabel(content, text="Продукт", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(
            anchor="w", padx=24, pady=(18, 2))
        prod_field = CTkAutocompleteEntry(content, values=self.products, width=840,
                                           on_select=lambda v: refresh_levels(),
                                           **t.autocomplete_style())
        prod_field.pack(padx=24, fill="x")
        prod_field.set(spec["product"])

        ctk.CTkLabel(content, text="Линия", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(
            anchor="w", padx=24, pady=(14, 2))
        line_field = CTkAutocompleteEntry(content, values=self.lines, width=840, on_select=lambda v: None,
                                           **t.autocomplete_style())
        line_field.pack(padx=24, fill="x")
        line_field.set(spec["line"])

        row2 = ctk.CTkFrame(content, fg_color="transparent")
        row2.pack(fill="x", padx=24, pady=(16, 4))

        level_box = ctk.CTkFrame(row2, fg_color="transparent")
        level_box.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(level_box, text="Уровень агрегации", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        level_var = ctk.StringVar(value=NO_AGGREGATION)
        level_menu = ctk.CTkOptionMenu(level_box, values=[NO_AGGREGATION], variable=level_var,
                                        command=lambda v: on_level_changed(), width=170,
                                        fg_color=t.COLOR_SURFACE_2, button_color=t.COLOR_ACCENT,
                                        button_hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_TEXT,
                                        dropdown_fg_color=t.COLOR_SURFACE, dropdown_hover_color=t.COLOR_SURFACE_2,
                                        dropdown_text_color=t.COLOR_TEXT)
        level_menu.pack(anchor="w", pady=(4, 0))

        qty_box = ctk.CTkFrame(row2, fg_color="transparent")
        qty_box.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(qty_box, text="Количество", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        qty_var = ctk.StringVar(value=str(spec["quantity"]))
        ctk.CTkEntry(qty_box, textvariable=qty_var, width=90, justify="center",
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT).pack(
            anchor="w", pady=(4, 0))

        km_box = ctk.CTkFrame(row2, fg_color="transparent")
        km_box.pack(side="left")
        ctk.CTkLabel(km_box, text="Тип КМ", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        km_var = ctk.BooleanVar(value=spec["use_printed_dm"])
        km_label_var = ctk.StringVar(value=KM_TYPE_PRINTED if spec["use_printed_dm"] else KM_TYPE_OWN)
        km_row = ctk.CTkFrame(km_box, fg_color="transparent")
        km_row.pack(anchor="w", pady=(6, 0))

        def on_km_toggle():
            km_label_var.set(KM_TYPE_PRINTED if km_var.get() else KM_TYPE_OWN)

        ctk.CTkSwitch(km_row, text="", variable=km_var, command=on_km_toggle, width=40,
                      fg_color=t.COLOR_SURFACE_3, progress_color=t.COLOR_ACCENT, button_color=t.COLOR_TEXT).pack(side="left")
        ctk.CTkLabel(km_row, textvariable=km_label_var, font=t.FONT_LABEL, text_color=t.COLOR_TEXT).pack(
            side="left", padx=(8, 0))

        # Тип маркировки + Смена/Партия/Варка — те же поля, что в форме
        # создания; без них редактирование молча теряло эти значения.
        row3 = ctk.CTkFrame(content, fg_color="transparent")
        row3.pack(fill="x", padx=24, pady=(14, 4))

        marking_box = ctk.CTkFrame(row3, fg_color="transparent")
        marking_box.pack(side="left", padx=(0, 24))
        ctk.CTkLabel(marking_box, text="Тип маркировки", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        marking_var = ctk.StringVar(
            value=MARKING_EZ if spec.get("marking_system") == "EZ" else MARKING_CZ)
        ctk.CTkOptionMenu(marking_box, values=[MARKING_CZ, MARKING_EZ], variable=marking_var,
                          width=200, fg_color=t.COLOR_SURFACE_2, button_color=t.COLOR_ACCENT,
                          button_hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_TEXT,
                          dropdown_fg_color=t.COLOR_SURFACE, dropdown_hover_color=t.COLOR_SURFACE_2,
                          dropdown_text_color=t.COLOR_TEXT).pack(anchor="w", pady=(4, 0))

        shift_box = ctk.CTkFrame(row3, fg_color="transparent")
        shift_box.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(shift_box, text="Смена", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        shift_var = ctk.StringVar(value=spec.get("shift_number") or "")
        ctk.CTkEntry(shift_box, textvariable=shift_var, width=80, placeholder_text="№",
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT).pack(
            anchor="w", pady=(4, 0))

        stock_box = ctk.CTkFrame(row3, fg_color="transparent")
        stock_box.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(stock_box, text="Партия", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        stock_var = ctk.StringVar(value=spec.get("stock_number") or "")
        ctk.CTkEntry(stock_box, textvariable=stock_var, width=80, placeholder_text="№",
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT).pack(
            anchor="w", pady=(4, 0))

        boiler_box = ctk.CTkFrame(row3, fg_color="transparent")
        boiler_box.pack(side="left", padx=(0, 12))
        ctk.CTkLabel(boiler_box, text="Варка", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
        boiler_var = ctk.StringVar(value=spec.get("boiler_number") or "")
        ctk.CTkEntry(boiler_box, textvariable=boiler_var, width=80, placeholder_text="№",
                     fg_color=t.COLOR_SURFACE_2, border_color=t.COLOR_BORDER, text_color=t.COLOR_TEXT).pack(
            anchor="w", pady=(4, 0))

        agg_frame = ctk.CTkFrame(content, fg_color="transparent")
        agg_frame.pack(fill="x", padx=24, pady=(14, 4))

        def rebuild_agg_widgets(level, preset_names=None):
            for w in agg_frame.winfo_children():
                w.destroy()
            state["agg_widgets"] = []
            if level is None:
                return
            preset_names = preset_names or {}
            for lv in range(0, level + 1):
                box = ctk.CTkFrame(agg_frame, fg_color="transparent")
                box.pack(side="left", padx=(0, 18))
                ctk.CTkLabel(box, text=f"Агрегат {lv} ур.", font=t.FONT_LABEL, text_color=t.COLOR_TEXT_MUTED).pack(anchor="w")
                names = []
                if state["gtin"]:
                    try:
                        names = db.fetch_aggregate_names(state["gtin"], lv)
                    except Exception as e:
                        show_error(win, "Ошибка БД", str(e))
                preset = preset_names.get(lv)
                default_val = preset if (preset and preset in names) else (names[0] if names else "")
                var = ctk.StringVar(value=default_val)
                menu = ctk.CTkOptionMenu(box, values=(names if names else ["\u2014"]), variable=var, width=180,
                                          fg_color=t.COLOR_SURFACE_2, button_color=t.COLOR_ACCENT,
                                          button_hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_TEXT,
                                          dropdown_fg_color=t.COLOR_SURFACE, dropdown_hover_color=t.COLOR_SURFACE_2,
                                          dropdown_text_color=t.COLOR_TEXT)
                menu.pack(anchor="w", pady=(4, 0))
                state["agg_widgets"].append((lv, var))

        def refresh_levels(preset_level=None, preset_names=None):
            product = prod_field.get().strip()
            state["gtin"] = None
            levels = []
            if product:
                try:
                    state["gtin"] = db.fetch_gtin(product)
                    if state["gtin"]:
                        levels = db.fetch_aggregation_levels(state["gtin"])
                except Exception as e:
                    show_error(win, "Ошибка БД", str(e))
            values = [NO_AGGREGATION] + [f"{lv} уровень" for lv in levels]
            level_menu.configure(values=values)
            if preset_level is not None and f"{preset_level} уровень" in values:
                level_var.set(f"{preset_level} уровень")
                rebuild_agg_widgets(preset_level, preset_names)
            else:
                level_var.set(NO_AGGREGATION)
                rebuild_agg_widgets(None)

        def on_level_changed():
            val = level_var.get()
            level = None if (not val or val == NO_AGGREGATION) else int(val.split(" ")[0])
            rebuild_agg_widgets(level)

        refresh_levels(preset_level=spec["level"], preset_names=spec["agg_names"])

        def do_save():
            product_typed = prod_field.get().strip()
            line_typed = line_field.get().strip()
            if not product_typed or not line_typed:
                show_error(win, "Ошибка", "Продукт и линия обязательны.")
                return
            product = self._resolve_existing(product_typed, self.products)
            if product is None:
                show_error(win, "Ошибка", f"Продукт «{product_typed}» не найден в справочнике.")
                return
            line = self._resolve_existing(line_typed, self.lines)
            if line is None:
                show_error(win, "Ошибка", f"Линия «{line_typed}» не найдена в справочнике.")
                return
            try:
                qty = int(qty_var.get())
                if qty < 1:
                    raise ValueError
            except ValueError:
                show_error(win, "Ошибка", "Количество должно быть целым положительным числом.")
                return

            val = level_var.get()
            level = None if (not val or val == NO_AGGREGATION) else int(val.split(" ")[0])
            agg_names = {}
            if level is not None:
                for lv, var in state["agg_widgets"]:
                    name = var.get().strip()
                    if not name:
                        show_error(win, "Ошибка", f"Выберите агрегат уровня {lv}")
                        return
                    agg_names[lv] = name

            shift_number = shift_var.get().strip()
            stock_number = stock_var.get().strip()
            boiler_number = boiler_var.get().strip()
            new_spec = {
                "product": product,
                "line": line,
                "level": level,
                "agg_names": agg_names,
                "quantity": qty,
                "use_printed_dm": bool(km_var.get()),
                "marking_system": "CZ" if marking_var.get() == MARKING_CZ else "EZ",
                "shift_number": shift_number if shift_number else None,
                "stock_number": stock_number if stock_number else None,
                "boiler_number": boiler_number if boiler_number else None,
            }
            new_spec["_amount"] = self._compute_amount_for_spec(new_spec)
            self.queue_data[iid] = new_spec
            self._refresh_queue_view()
            self.status_var.set("Задание обновлено")
            win.destroy()

        ctk.CTkButton(btns, text="\U0001F4BE Сохранить", command=do_save, width=150, height=38,
                      fg_color=t.COLOR_ACCENT, hover_color=t.COLOR_ACCENT_HOVER, text_color=t.COLOR_ACCENT_TEXT_ON).pack(
            side="left", padx=8)
        ctk.CTkButton(btns, text="Отмена", command=win.destroy, width=120, height=38,
                      fg_color=t.COLOR_SURFACE_2, hover_color=t.COLOR_SURFACE_3, text_color=t.COLOR_TEXT).pack(
            side="left", padx=8)

    # ======================================================================
    # Сохранение / загрузка очереди на диск (JSON)
    # ======================================================================
    def _spec_to_json(self, spec):
        return {
            "product": spec["product"],
            "line": spec["line"],
            "level": spec["level"],
            "agg_names": {str(k): v for k, v in spec["agg_names"].items()},
            "quantity": spec["quantity"],
            "use_printed_dm": spec["use_printed_dm"],
            "marking_system": spec.get("marking_system"),
            "shift_number": spec.get("shift_number"),
            "stock_number": spec.get("stock_number"),
            "boiler_number": spec.get("boiler_number"),
        }

    @staticmethod
    def _spec_from_json(data):
        level = data.get("level")
        agg_names_raw = data.get("agg_names", {}) or {}
        agg_names = {int(k): v for k, v in agg_names_raw.items()}
        return {
            "product": data.get("product", ""),
            "line": data.get("line", ""),
            "level": level,
            "agg_names": agg_names,
            "quantity": int(data.get("quantity", 1)),
            "use_printed_dm": bool(data.get("use_printed_dm", False)),
            "marking_system": data.get("marking_system", "CZ"),
            "shift_number": data.get("shift_number"),
            "stock_number": data.get("stock_number"),
            "boiler_number": data.get("boiler_number"),
        }

    def save_queue(self):
        items = [self._spec_to_json(s) for s in self.queue_data.values()]
        with open(QUEUE_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        self.status_var.set(f"Очередь сохранена ({len(items)} заданий)")

    def _populate_queue_from_specs(self, specs, clear_first):
        if clear_first:
            self.queue_data.clear()
            self.active_iid = None
        for data in specs:
            spec = self._spec_from_json(data)
            spec["_amount"] = self._compute_amount_for_spec(spec)
            iid = f"task_{self._next_id}"
            self._next_id += 1
            self.queue_data[iid] = spec
        self._refresh_queue_view()

    def load_queue(self):
        if not os.path.exists(QUEUE_FILE):
            return
        with open(QUEUE_FILE, "r", encoding="utf-8") as f:
            items = json.load(f)
        self._populate_queue_from_specs(items, clear_first=True)
        self.status_var.set(f"Загружено {len(items)} заданий из очереди")

    def auto_load_queue(self):
        if os.path.exists(QUEUE_FILE):
            self.load_queue()

    # ======================================================================
    # Экспорт / импорт очереди
    # ======================================================================
    def export_queue(self):
        if not self.queue_data:
            show_info(self, "Экспорт", "Очередь пуста, нечего экспортировать.")
            return
        filepath = filedialog.asksaveasfilename(
            title="Экспортировать очередь как...",
            defaultextension=".json",
            initialdir=str(ensure_queues_dir()),
            filetypes=[("JSON файлы", "*.json"), ("Все файлы", "*.*")]
        )
        if not filepath:
            return
        items = [self._spec_to_json(s) for s in self.queue_data.values()]
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            self.status_var.set(f"Очередь экспортирована в {os.path.basename(filepath)}")
            show_info(self, "Экспорт", f"Очередь сохранена в:\n{filepath}")
        except Exception as e:
            show_error(self, "Ошибка экспорта", str(e))

    def import_queue(self):
        filepath = filedialog.askopenfilename(
            title="Импортировать очередь из...",
            initialdir=str(ensure_queues_dir()),
            filetypes=[("JSON файлы", "*.json"), ("Все файлы", "*.*")]
        )
        if not filepath:
            return
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                items = json.load(f)
        except Exception as e:
            show_error(self, "Ошибка импорта", f"Не удалось прочитать файл:\n{e}")
            return

        if not isinstance(items, list):
            show_error(self, "Ошибка", "Файл должен содержать список заданий.")
            return

        if self.queue_data:
            replace = ask_yesno(self,
                "Импорт очереди",
                "Заменить текущую очередь заданиями из файла?\n\n"
                "«Да» — текущая очередь будет очищена и заменена.\n"
                "«Нет» — задания из файла будут добавлены в конец очереди."
            )
        else:
            replace = True

        self._populate_queue_from_specs(items, clear_first=replace)

        action = "заменена" if replace else "дополнена"
        self.status_var.set(f"Очередь {action} из {os.path.basename(filepath)}")
        show_info(self, "Импорт", f"Задания из файла {os.path.basename(filepath)} успешно загружены.")

    # ======================================================================
    # Запуск заданий
    # ======================================================================
    def start_single_task(self):
        if self.active_iid and self.active_iid in self.queue_data:
            spec = self.queue_data[self.active_iid]
        else:
            spec = self._build_spec_from_form()
            if spec is None:
                return

        self.status_var.set("Запуск одиночного задания...")
        self.set_buttons_state("disabled")
        threading.Thread(target=self.run_single_thread, args=(spec,), daemon=True).start()

    def run_single_thread(self, spec):
        try:
            executor = TaskExecutor()
            executor.start()
            try:
                executor.create_task(
                    spec["product"], spec["line"], spec["level"],
                    spec["agg_names"], spec["quantity"], spec["use_printed_dm"],
                    spec.get("marking_system"), spec.get("shift_number"),
                    spec.get("stock_number"), spec.get("boiler_number"),
                )
            finally:
                executor.stop()
            self.after(0, self.on_success)
        except Exception as e:
            self.after(0, self.on_error, str(e))

    def start_queue(self):
        if not self.queue_data:
            show_error(self, "Ошибка", "Очередь пуста")
            return

        self.task_list = list(self.queue_data.values())
        self.status_var.set(f"Запуск очереди ({len(self.task_list)} заданий)...")
        self.set_buttons_state("disabled")
        self.progress.set(0)
        self.task_status.configure(text="")
        threading.Thread(target=self.run_queue_thread, daemon=True).start()

    def run_queue_thread(self):
        try:
            executor = TaskExecutor()
            executor.start()
            total = len(self.task_list)
            try:
                for idx, spec in enumerate(self.task_list, 1):
                    msg = f"Выполняется {idx}/{total}: {spec['product'][:50]}"
                    self.after(0, lambda m=msg: self.task_status.configure(text=m))
                    executor.create_task(
                        spec["product"], spec["line"], spec["level"],
                        spec["agg_names"], spec["quantity"], spec["use_printed_dm"],
                        spec.get("marking_system"), spec.get("shift_number"),
                        spec.get("stock_number"), spec.get("boiler_number"),
                    )
                    self.after(0, lambda i=idx: self.progress.set(i / total))
            finally:
                executor.stop()
            self.after(0, self.on_success)
        except Exception as e:
            self.after(0, self.on_error, str(e))

    def on_success(self):
        self.status_var.set("Все задания выполнены успешно!")
        self.task_status.configure(text="")
        self.set_buttons_state("normal")
        show_info(self, "Готово", "Задания созданы в базе данных")

    def on_error(self, error_msg):
        self.status_var.set("Ошибка")
        self.task_status.configure(text="")
        self.set_buttons_state("normal")
        show_error(self, "Ошибка", f"Не удалось выполнить:\n{error_msg}")

    def set_buttons_state(self, state):
        self.run_single_btn.configure(state=state)
        self.run_queue_btn.configure(state=state)

    # ======================================================================
    # Логи
    # ======================================================================
    def open_logs(self):
        log_dir = str(LOG_DIR)
        if not os.path.exists(log_dir):
            os.makedirs(log_dir, exist_ok=True)
        if os.name == "nt":
            os.startfile(log_dir)
        else:
            subprocess.run(["xdg-open", log_dir])

    def clear_log(self):
        if ask_yesno(self, "Очистка лога", "Удалить содержимое файла лога?"):
            try:
                open(LOG_FILE, "w").close()
                self.status_var.set("Лог очищен")
            except Exception as e:
                show_error(self, "Ошибка", f"Не удалось очистить лог: {e}")

    def on_close(self):
        if self.queue_data:
            if ask_yesno(self, "Выход", "В очереди есть задания. Сохранить перед выходом?"):
                self.save_queue()
        self.destroy()

    # ======================================================================
    # Перезапуск приложения
    # ======================================================================
    def restart_application(self):
        """Запускает новый экземпляр KMTasker и завершает текущий.
        Подстраховка на случай, если поле автодополнения "залипло" —
        например, из-за системного переключения раскладки клавиатуры."""
        if not ask_yesno(self,
            "Перезапуск приложения",
            "Перезапустить KMTasker?\n\n"
            "Текущая очередь заданий будет автоматически сохранена и "
            "подгрузится заново после перезапуска."
        ):
            return

        if self.queue_data:
            try:
                self.save_queue()
            except Exception as e:
                if not ask_yesno(self,
                    "Ошибка сохранения очереди",
                    f"Не удалось сохранить очередь:\n{e}\n\nВсё равно перезапустить?"
                ):
                    return

        try:
            python = sys.executable

            args = [python] + (sys.argv[1:] if getattr(sys, "frozen", False) else sys.argv)
            subprocess.Popen(args)
        except Exception as e:
            show_error(self, "Ошибка перезапуска", f"Не удалось запустить новый процесс:\n{e}")
            return


        self.destroy()
        os._exit(0)


if __name__ == "__main__":
    app = KMTaskerApp()
    app.mainloop()
