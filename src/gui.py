# src/gui.py

import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import configparser
import os
import json
import subprocess
import threading
from pathlib import Path
from automation import DMCManagerBot

def _get_base_path():
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent
    else:
        return Path(__file__).resolve().parent.parent

def _get_data_path():
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS) / "data"
    else:
        return Path(__file__).resolve().parent.parent / "data"

BASE_DIR = _get_base_path()
DATA_DIR = _get_data_path()
CONFIG_FILE = str(BASE_DIR / "config.ini")
PRODUCTS_FILE = str(DATA_DIR / "products.txt")
LINES_FILE = str(DATA_DIR / "lines.txt")
QUEUE_FILE = str(BASE_DIR / "queue.json")
AGGREGATIONS_FILE = str(DATA_DIR / "product_aggregations.json")
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "kmtasker_log.txt"

LEVEL_MAP = {"0 уровень": "0", "1 уровень": "1", "2 уровень": "2"}


class KMTaskerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("KMTasker — создание задач в DMC Manager")
        self.geometry("800x660")
        self.resizable(True, True)
        self.iconbitmap(default="")

        self._product_filter_after_id = None
        self._line_filter_after_id = None

        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self.style.configure("TLabel", font=("Segoe UI", 9))
        self.style.configure("TButton", font=("Segoe UI", 9))
        self.style.configure("Green.TButton", background="#4CAF50", foreground="white")
        self.style.map("Green.TButton", background=[("active", "#45a049"), ("disabled", "#cccccc")])
        self.style.configure("Red.TButton", background="#f44336", foreground="white")
        self.style.map("Red.TButton", background=[("active", "#d32f2f")])
        self.style.configure("TProgressbar", thickness=10)
        self.style.configure("TCheckbutton", font=("Segoe UI", 9))

        # Меню
        menubar = tk.Menu(self)
        self.config(menu=menubar)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="📤 Экспортировать очередь...", command=self.export_queue)
        file_menu.add_command(label="📥 Импортировать очередь...", command=self.import_queue)
        file_menu.add_separator()
        file_menu.add_command(label="❌ Выход", command=self.on_close)
        menubar.add_cascade(label="Файл", menu=file_menu)

        tools_menu = tk.Menu(menubar, tearoff=0)
        tools_menu.add_command(label="📁 Открыть папку логов", command=self.open_logs)
        tools_menu.add_command(label="🧹 Очистить лог", command=self.clear_log)
        menubar.add_cascade(label="Инструменты", menu=tools_menu)

        # Загрузка данных
        self.config = configparser.ConfigParser()
        self.load_config()
        self.products = self.load_list(PRODUCTS_FILE, sample=["[00071439457123] Пиво Безалкогольное Роллинг Рок 0,9л"])
        self.lines = self.load_list(LINES_FILE, sample=["JET", "ТСД"])
        self.product_aggregations, self.product_types = self.load_aggregations()

        #Фрейм ввода параметров
        frame_input = ttk.LabelFrame(self, text="Параметры задания")
        frame_input.pack(fill="x", padx=10, pady=5)

        path_frame = ttk.Frame(frame_input)
        path_frame.grid(row=0, column=0, columnspan=5, padx=5, pady=5, sticky="we")
        ttk.Label(path_frame, text="Путь к DMC Manager.exe:").pack(side="left")
        self.path_var = tk.StringVar(value=self.config.get("Settings", "dmc_manager_path", fallback=""))
        path_entry = ttk.Entry(path_frame, textvariable=self.path_var)
        path_entry.pack(side="left", fill="x", expand=True, padx=(5, 0))
        ttk.Button(path_frame, text="📂 Обзор", command=self.browse_exe).pack(side="left", padx=(5, 0))

        ttk.Label(frame_input, text="Продукт:").grid(row=1, column=0, padx=5, pady=5, sticky="w")
        self.product_var = tk.StringVar()
        self.product_combo = ttk.Combobox(frame_input, textvariable=self.product_var, width=25, height=12, values=self.products)
        self.product_combo.grid(row=1, column=1, padx=5, sticky="we")
        self.product_combo.bind('<KeyRelease>', self.on_product_keyrelease)
        self.product_combo.bind('<<ComboboxSelected>>', self.on_product_selected)

        line_frame = ttk.Frame(frame_input)
        line_frame.grid(row=1, column=3, columnspan=2, padx=5, pady=5, sticky="w")
        ttk.Label(line_frame, text="Линия:").pack(side="left")
        self.line_var = tk.StringVar()
        self.line_combo = ttk.Combobox(line_frame, textvariable=self.line_var, width=20, height=12, values=self.lines)
        self.line_combo.pack(side="left", padx=(5, 0))
        self.line_combo.bind('<KeyRelease>', self.on_line_keyrelease)

        ttk.Label(frame_input, text="Кол-во:").grid(row=2, column=0, padx=5, pady=5, sticky="w")
        self.quantity_var = tk.StringVar(value="1")
        ttk.Spinbox(frame_input, from_=1, to=9999, textvariable=self.quantity_var, width=10).grid(row=2, column=1, padx=5, sticky="w")

        ttk.Label(frame_input, text="Агрегация:").grid(row=2, column=2, padx=5, pady=5, sticky="e")
        self.aggregation_var = tk.StringVar(value="КМ")
        self.aggregation_combo = ttk.Combobox(frame_input, textvariable=self.aggregation_var,
                                              values=["КМ"], state="readonly", width=12)
        self.aggregation_combo.grid(row=2, column=3, padx=5, sticky="w")
        self.aggregation_combo.bind('<<ComboboxSelected>>', self.on_aggregation_selected)

        self.subtype_var = tk.StringVar()
        self.subtype_combo = ttk.Combobox(frame_input, textvariable=self.subtype_var,
                                          values=[], state="readonly", width=10)
        self.subtype_combo.grid(row=2, column=4, padx=5, sticky="w")
        self.subtype_combo.grid_remove()

        self.km_type_label = ttk.Label(frame_input, text="Тип КМ:")
        self.km_type_label.grid(row=3, column=2, padx=5, pady=5, sticky="e")
        self.km_type_var = tk.StringVar(value="Собственные КМ")
        self.km_type_combo = ttk.Combobox(frame_input, textvariable=self.km_type_var,
                                          values=["Собственные КМ", "Типографские КМ"],
                                          state="readonly", width=16)
        self.km_type_combo.grid(row=3, column=3, padx=5, pady=5, sticky="w")
        self.km_type_label.grid_remove()
        self.km_type_combo.grid_remove()

        frame_input.columnconfigure(1, weight=1)
        frame_input.columnconfigure(4, weight=1)

        #Очередь заданий
        frame_queue = ttk.LabelFrame(self, text="📋 Очередь заданий")
        frame_queue.pack(fill="both", expand=True, padx=10, pady=5)

        columns = ("Продукт", "Линия", "Агрегация", "Количество", "ТипКМ")
        self.tree = ttk.Treeview(frame_queue, columns=columns, show="headings", height=6)
        self.tree.heading("Продукт", text="Продукт")
        self.tree.heading("Линия", text="Линия")
        self.tree.heading("Агрегация", text="Агрегация")
        self.tree.heading("Количество", text="Количество")
        self.tree.heading("ТипКМ", text="Тип КМ")
        self.tree.column("Продукт", width=220)
        self.tree.column("Линия", width=140)
        self.tree.column("Агрегация", width=110)
        self.tree.column("Количество", width=80)
        self.tree.column("ТипКМ", width=100, stretch=True)
        self.tree.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(frame_queue, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<Button-3>", self.show_context_menu)

        btn_frame = ttk.Frame(self)
        btn_frame.pack(fill="x", padx=10, pady=5)
        ttk.Button(btn_frame, text="➕ Добавить в очередь", command=self.add_to_queue).pack(side="left", padx=5)
        ttk.Button(btn_frame, text="✏️ Изменить", command=self.edit_task).pack(side="left", padx=5)
        ttk.Button(btn_frame, text="🗑️ Удалить выбранное", command=self.remove_from_queue).pack(side="left", padx=5)
        ttk.Button(btn_frame, text="🧹 Очистить очередь", command=self.clear_queue).pack(side="left", padx=5)

        run_frame = ttk.Frame(self)
        run_frame.pack(fill="x", padx=10, pady=5)
        self.run_single_btn = ttk.Button(run_frame, text="▶️ Запустить выбранное задание", style="Green.TButton", command=self.start_single_task)
        self.run_single_btn.pack(side="left", padx=5)
        self.run_queue_btn = ttk.Button(run_frame, text="🚀 Запустить очередь", style="Green.TButton", command=self.start_queue)
        self.run_queue_btn.pack(side="left", padx=5)

        self.close_app_var = tk.BooleanVar(value=True)
        self.close_app_check = ttk.Checkbutton(
            run_frame,
            text="Закрыть DMC Manager после выполнения",
            variable=self.close_app_var
        )
        self.close_app_check.pack(side="left", padx=10)

        self.progress = ttk.Progressbar(self, orient="horizontal", mode="determinate")
        self.progress.pack(fill="x", padx=10, pady=(5, 0))
        self.task_status = ttk.Label(self, text="", foreground="gray")
        self.task_status.pack(pady=(0, 5))
        self.status_var = tk.StringVar(value="Готов к работе")
        ttk.Label(self, textvariable=self.status_var, foreground="gray").pack(pady=(0, 5))

        self.after(100, self.auto_load_queue)
        self.protocol("WM_DELETE_WINDOW", self.on_close)

    def _get_base_path(self):
        if getattr(sys, 'frozen', False):
            return Path(sys.executable).parent
        else:
            return Path(__file__).resolve().parent.parent

    def _get_data_path(self):
        if getattr(sys, 'frozen', False):
            return Path(sys._MEIPASS) / "data"
        else:
            return Path(__file__).resolve().parent.parent / "data"

    #Загрузка конфигураций
    def load_config(self):
        if os.path.exists(CONFIG_FILE):
            self.config.read(CONFIG_FILE)
        else:
            self.config["Settings"] = {"dmc_manager_path": ""}
        if not self.config.has_section("Settings"):
            self.config.add_section("Settings")
        if "dmc_manager_path" not in self.config["Settings"]:
            self.config["Settings"]["dmc_manager_path"] = ""

    def save_config(self):
        self.config["Settings"]["dmc_manager_path"] = self.path_var.get()
        with open(CONFIG_FILE, "w") as f:
            self.config.write(f)

    def load_list(self, filename, sample=None):
        if os.path.exists(filename):
            with open(filename, "r", encoding="utf-8") as f:
                items = [line.strip() for line in f if line.strip()]
            return items
        else:
            if sample:
                with open(filename, "w", encoding="utf-8") as f:
                    f.write("\n".join(sample))
                return sample
            return []

    def load_aggregations(self):
        product_types = {}
        if os.path.exists(AGGREGATIONS_FILE):
            with open(AGGREGATIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for product, info in data.items():
                product_types[product] = info.get("type", "normal")
            return data, product_types
        else:
            default = {
                "[07665585002196] МАСТ Минеральная водица": {
                    "type": "normal",
                    "0": {
                        "button_title": "Коробка [6]",
                        "unit_search_text": "кор",
                        "variants": {}
                    },
                    "1": {
                        "button_title": "Гофрокороб [24]",
                        "unit_search_text": "гофрокороб",
                        "variants": {}
                    },
                    "2": {
                        "button_title": "Паллета [144]",
                        "unit_search_text": "палл",
                        "variants": {}
                    }
                }
            }
            with open(AGGREGATIONS_FILE, "w", encoding="utf-8") as f:
                json.dump(default, f, ensure_ascii=False, indent=2)
            for product, info in default.items():
                product_types[product] = info.get("type", "normal")
            return default, product_types

    #Обновление агрегаций
    def _get_aggregation_values(self, product):
        if product in self.product_aggregations:
            agg_data = self.product_aggregations[product]
            levels = []
            for key in sorted(agg_data.keys(), key=lambda k: int(k) if k.isdigit() else 999):
                if key in ("type",):
                    continue
                levels.append(f"{key} уровень" if key.isdigit() else key)
            return ["КМ"] + levels
        return ["КМ"]

    def update_aggregation_levels(self):
        product = self.product_var.get().strip()
        agg_values = self._get_aggregation_values(product)
        self.aggregation_combo['values'] = agg_values

        ptype = self.product_types.get(product, "normal")
        if ptype == "set":
            self.aggregation_combo.config(state="disabled")
            self.aggregation_var.set("КМ")
            self.hide_subtype()
            self.km_type_label.grid_remove()
            self.km_type_combo.grid_remove()
            return
        else:
            self.aggregation_combo.config(state="readonly")
            if self.aggregation_var.get() not in agg_values:
                self.aggregation_var.set("КМ")
                self.hide_subtype()

        if ptype == "normal":
            self.km_type_label.grid()
            self.km_type_combo.grid()
            if self.km_type_var.get() not in ("Собственные КМ", "Типографские КМ"):
                self.km_type_var.set("Собственные КМ")
        else:
            self.km_type_label.grid_remove()
            self.km_type_combo.grid_remove()

        self.hide_subtype()

    def on_aggregation_selected(self, event=None):
        agg_display = self.aggregation_var.get()
        product = self.product_var.get().strip()
        if agg_display == "0 уровень" and product in self.product_aggregations:
            agg_data = self.product_aggregations[product].get("0", {})
            variants = agg_data.get("variants", {})
            if variants:
                self.subtype_combo['values'] = list(variants.keys())
                self.subtype_var.set(list(variants.keys())[0])
                self.subtype_combo.grid()
            else:
                self.hide_subtype()
        else:
            self.hide_subtype()

    def hide_subtype(self):
        self.subtype_combo.grid_remove()
        self.subtype_var.set("")

    def on_product_selected(self, event=None):
        self.update_aggregation_levels()

    def on_product_keyrelease(self, event=None):
        if self._product_filter_after_id:
            self.after_cancel(self._product_filter_after_id)
        self._product_filter_after_id = self.after(300, self._filter_products)

    def _filter_products(self):
        typed = self.product_var.get().lower()
        if typed == '':
            self.product_combo['values'] = self.products
        else:
            filtered = [p for p in self.products if typed in p.lower()]
            self.product_combo['values'] = filtered
        self.product_combo.tk.call('ttk::combobox::Post', self.product_combo)
        self.update_aggregation_levels()

    def on_line_keyrelease(self, event=None):
        if self._line_filter_after_id:
            self.after_cancel(self._line_filter_after_id)
        self._line_filter_after_id = self.after(300, self._filter_lines)

    def _filter_lines(self):
        typed = self.line_var.get().lower()
        if typed == '':
            self.line_combo['values'] = self.lines
        else:
            filtered = [l for l in self.lines if typed in l.lower()]
            self.line_combo['values'] = filtered
        self.line_combo.tk.call('ttk::combobox::Post', self.line_combo)

    def browse_exe(self):
        filepath = filedialog.askopenfilename(title="Выберите DMC Manager.exe",
                                              filetypes=[("Исполняемые файлы", "*.exe"), ("Все файлы", "*.*")])
        if filepath:
            self.path_var.set(filepath)

    #Очередь
    def add_to_queue(self):
        product = self.product_var.get().strip()
        line = self.line_var.get().strip()
        aggregation = self.aggregation_var.get().strip()
        subtype = self.subtype_var.get().strip() if self.subtype_combo.winfo_ismapped() else ""
        display_agg = aggregation
        if subtype:
            display_agg = f"{aggregation} ({subtype})"
        try:
            quantity = int(self.quantity_var.get())
            if quantity < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("Ошибка", "Количество должно быть целым положительным числом")
            return
        if not product or not line:
            messagebox.showerror("Ошибка", "Заполните продукт и линию")
            return
        km_type = self.km_type_var.get()
        self.tree.insert("", "end", values=(product, line, display_agg, quantity, km_type))
        self.status_var.set(f"Добавлено: {product[:40]}...")

    def remove_from_queue(self):
        selected = self.tree.selection()
        if not selected:
            return
        for item in selected:
            self.tree.delete(item)
        self.status_var.set("Выбранные задания удалены")

    def clear_queue(self):
        self.tree.delete(*self.tree.get_children())
        self.status_var.set("Очередь очищена")

    def show_context_menu(self, event):
        item = self.tree.identify_row(event.y)
        if item:
            self.tree.selection_set(item)
            menu = tk.Menu(self, tearoff=0)
            menu.add_command(label="❌ Удалить", command=self.remove_from_queue)
            menu.add_command(label="📋 Дублировать", command=self.duplicate_task)
            menu.add_command(label="✏️ Изменить", command=self.edit_task)
            menu.post(event.x_root, event.y_root)

    def duplicate_task(self):
        selected = self.tree.selection()
        if selected:
            vals = self.tree.item(selected[0], "values")
            self.tree.insert("", "end", values=vals)
            self.status_var.set("Задание дублировано")

    #Редактирование задания
    def edit_task(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("Изменить", "Выберите задание для редактирования.")
            return
        item = selected[0]
        vals = self.tree.item(item, "values")
        product, line, aggregation, quantity, km_type = vals

        win = tk.Toplevel(self)
        win.title("Редактирование задания")
        win.geometry("550x300")
        win.resizable(False, False)
        win.grab_set()

        # Продукт
        ttk.Label(win, text="Продукт:").grid(row=0, column=0, padx=10, pady=10, sticky="e")
        prod_var = tk.StringVar(value=product)
        prod_combo = ttk.Combobox(win, textvariable=prod_var, width=35, values=self.products)
        prod_combo.grid(row=0, column=1, padx=10, pady=10, sticky="we")
        prod_combo.bind('<KeyRelease>', lambda e: self._edit_filter_products(prod_combo, prod_var))
        prod_combo.bind('<<ComboboxSelected>>', lambda e: self._edit_on_product_changed(prod_combo, prod_var, agg_var, agg_combo, subtype_var, subtype_combo, km_var, km_label, km_combo, win))

        # Линия
        ttk.Label(win, text="Линия:").grid(row=1, column=0, padx=10, pady=10, sticky="e")
        line_var = tk.StringVar(value=line)
        line_combo = ttk.Combobox(win, textvariable=line_var, width=35, values=self.lines)
        line_combo.grid(row=1, column=1, padx=10, pady=10, sticky="we")
        line_combo.bind('<KeyRelease>', lambda e: self._edit_filter_lines(line_combo, line_var))

        # Агрегация и подтип
        ttk.Label(win, text="Агрегация:").grid(row=2, column=0, padx=10, pady=10, sticky="e")
        agg_var = tk.StringVar(value=aggregation)
        agg_combo = ttk.Combobox(win, textvariable=agg_var, width=25, state="readonly")
        agg_combo.grid(row=2, column=1, padx=10, pady=10, sticky="w")
        subtype_var = tk.StringVar()
        subtype_combo = ttk.Combobox(win, textvariable=subtype_var, values=[], state="readonly", width=10)
        subtype_combo.grid(row=2, column=2, padx=(0,10), pady=10, sticky="w")
        subtype_combo.grid_remove()

        if "(" in aggregation and ")" in aggregation:
            main_agg, sub = aggregation.split("(", 1)
            main_agg = main_agg.strip()
            sub = sub.rstrip(")").strip()
            agg_var.set(main_agg)
            subtype_var.set(sub)

        agg_combo.bind('<<ComboboxSelected>>',
                       lambda e: self._edit_on_agg_changed(agg_var, subtype_var, subtype_combo, prod_var.get()))

        # Тип КМ
        km_label = ttk.Label(win, text="Тип КМ:")
        km_label.grid(row=3, column=0, padx=10, pady=10, sticky="e")
        km_var = tk.StringVar(value=km_type)
        km_combo = ttk.Combobox(win, textvariable=km_var, values=["Собственные КМ", "Типографские КМ"], state="readonly", width=20)
        km_combo.grid(row=3, column=1, padx=10, pady=10, sticky="w")

        # Количество
        ttk.Label(win, text="Количество:").grid(row=4, column=0, padx=10, pady=10, sticky="e")
        qty_var = tk.StringVar(value=str(quantity))
        qty_spin = ttk.Spinbox(win, from_=1, to=9999, textvariable=qty_var, width=8)
        qty_spin.grid(row=4, column=1, padx=10, pady=10, sticky="w")

        # Инициализация агрегаций и видимости подтипа
        self._edit_populate_aggregations(prod_var.get(), agg_var, agg_combo, subtype_var, subtype_combo)
        ptype = self.product_types.get(prod_var.get(), "normal")
        if ptype == "normal":
            km_label.grid()
            km_combo.grid()
        else:
            km_label.grid_remove()
            km_combo.grid_remove()

        # Кнопки
        btn_frame_edit = ttk.Frame(win)
        btn_frame_edit.grid(row=5, column=0, columnspan=3, pady=20)
        ttk.Button(btn_frame_edit, text="💾 Сохранить", command=lambda: self._edit_save(
            item, prod_var, line_var, agg_var, subtype_var, qty_var, km_var, win
        )).pack(side="left", padx=10)
        ttk.Button(btn_frame_edit, text="Отмена", command=win.destroy).pack(side="left", padx=10)

    def _edit_filter_products(self, combo, var):
        typed = var.get().lower()
        if typed == '':
            combo['values'] = self.products
        else:
            filtered = [p for p in self.products if typed in p.lower()]
            combo['values'] = filtered
        combo.tk.call('ttk::combobox::Post', combo)

    def _edit_filter_lines(self, combo, var):
        typed = var.get().lower()
        if typed == '':
            combo['values'] = self.lines
        else:
            filtered = [l for l in self.lines if typed in l.lower()]
            combo['values'] = filtered
        combo.tk.call('ttk::combobox::Post', combo)

    def _edit_on_product_changed(self, prod_combo, prod_var, agg_var, agg_combo, subtype_var, subtype_combo, km_var, km_label, km_combo, win):
        product = prod_var.get().strip()
        self._edit_populate_aggregations(product, agg_var, agg_combo, subtype_var, subtype_combo)
        ptype = self.product_types.get(product, "normal")
        if ptype == "normal":
            km_label.grid()
            km_combo.grid()
        else:
            km_label.grid_remove()
            km_combo.grid_remove()

    def _edit_populate_aggregations(self, product, agg_var, agg_combo, subtype_var, subtype_combo):
        agg_values = self._get_aggregation_values(product)
        agg_combo['values'] = agg_values
        current_agg = agg_var.get().split("(")[0].strip()
        if current_agg not in [v.split("(")[0].strip() for v in agg_values]:
            agg_var.set("КМ")
        subtype_var.set("")
        subtype_combo.grid_remove()
        self._edit_on_agg_changed(agg_var, subtype_var, subtype_combo, product)

    def _edit_on_agg_changed(self, agg_var, subtype_var, subtype_combo, product):
        agg_display = agg_var.get()
        if agg_display == "0 уровень" and product in self.product_aggregations:
            agg_data = self.product_aggregations[product].get("0", {})
            variants = agg_data.get("variants", {})
            if variants:
                subtype_combo['values'] = list(variants.keys())
                if not subtype_var.get() or subtype_var.get() not in variants:
                    subtype_var.set(list(variants.keys())[0])
                subtype_combo.grid()
                return
        subtype_combo.grid_remove()
        subtype_var.set("")

    def _edit_save(self, item, prod_var, line_var, agg_var, subtype_var, qty_var, km_var, win):
        product = prod_var.get().strip()
        line = line_var.get().strip()
        if not product or not line:
            messagebox.showerror("Ошибка", "Продукт и линия обязательны.", parent=win)
            return
        try:
            qty = int(qty_var.get())
            if qty < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("Ошибка", "Количество должно быть целым положительным числом.", parent=win)
            return
        agg = agg_var.get().strip()
        sub = subtype_var.get().strip()
        display_agg = f"{agg} ({sub})" if sub else agg
        km = km_var.get()
        self.tree.item(item, values=(product, line, display_agg, qty, km))
        self.status_var.set("Задание обновлено")
        win.destroy()

    #Сохранение/загрузка очереди
    def save_queue(self):
        items = []
        for child in self.tree.get_children():
            vals = self.tree.item(child, "values")
            items.append({
                "product": vals[0],
                "line": vals[1],
                "aggregation": vals[2],
                "quantity": vals[3],
                "km_type": vals[4] if len(vals) > 4 else "Собственные КМ"
            })
        with open(QUEUE_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        self.status_var.set(f"Очередь сохранена ({len(items)} заданий)")

    def load_queue(self):
        if not os.path.exists(QUEUE_FILE):
            return
        with open(QUEUE_FILE, "r", encoding="utf-8") as f:
            items = json.load(f)
        self.tree.delete(*self.tree.get_children())
        for item in items:
            km_type = item.get("km_type", "Собственные КМ")
            self.tree.insert("", "end", values=(
                item["product"],
                item["line"],
                item.get("aggregation", "КМ"),
                item["quantity"],
                km_type
            ))
        self.status_var.set(f"Загружено {len(items)} заданий из очереди")

    def auto_load_queue(self):
        if os.path.exists(QUEUE_FILE):
            self.load_queue()

    #Экспорт / Импорт очереди
    def export_queue(self):
        tasks = self.tree.get_children()
        if not tasks:
            messagebox.showinfo("Экспорт", "Очередь пуста, нечего экспортировать.")
            return
        filepath = filedialog.asksaveasfilename(
            title="Экспортировать очередь как...",
            defaultextension=".json",
            filetypes=[("JSON файлы", "*.json"), ("Все файлы", "*.*")]
        )
        if not filepath:
            return
        items = []
        for child in tasks:
            vals = self.tree.item(child, "values")
            items.append({
                "product": vals[0],
                "line": vals[1],
                "aggregation": vals[2],
                "quantity": vals[3],
                "km_type": vals[4] if len(vals) > 4 else "Собственные КМ"
            })
        try:
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            self.status_var.set(f"Очередь экспортирована в {os.path.basename(filepath)}")
            messagebox.showinfo("Экспорт", f"Очередь сохранена в:\n{filepath}")
        except Exception as e:
            messagebox.showerror("Ошибка экспорта", str(e))

    def import_queue(self):
        filepath = filedialog.askopenfilename(
            title="Импортировать очередь из...",
            filetypes=[("JSON файлы", "*.json"), ("Все файлы", "*.*")]
        )
        if not filepath:
            return
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                items = json.load(f)
        except Exception as e:
            messagebox.showerror("Ошибка импорта", f"Не удалось прочитать файл:\n{e}")
            return

        if not isinstance(items, list):
            messagebox.showerror("Ошибка", "Файл должен содержать список заданий.")
            return

        if self.tree.get_children():
            replace = messagebox.askyesno(
                "Импорт очереди",
                "Заменить текущую очередь заданиями из файла?\n\n"
                "«Да» — текущая очередь будет очищена и заменена.\n"
                "«Нет» — задания из файла будут добавлены в конец очереди."
            )
        else:
            replace = True

        if replace:
            self.tree.delete(*self.tree.get_children())

        for item in items:
            product = item.get("product", "")
            line = item.get("line", "")
            aggregation = item.get("aggregation", "КМ")
            quantity = item.get("quantity", "1")
            km_type = item.get("km_type", "Собственные КМ")
            self.tree.insert("", "end", values=(product, line, aggregation, str(quantity), km_type))

        action = "заменена" if replace else "добавлена"
        self.status_var.set(f"Очередь {action} из {os.path.basename(filepath)}")
        messagebox.showinfo("Импорт", f"Задания из файла {os.path.basename(filepath)} успешно {action}.")

    #Парсинг агрегации (для запуска)
    def _parse_aggregation(self, product, agg_display):
        if agg_display == "КМ":
            return None, 0, False, None
        level_display = agg_display.split(" (")[0]
        level_key = LEVEL_MAP.get(level_display)
        if not level_key or product not in self.product_aggregations:
            return None, 0, False, None
        agg_info = self.product_aggregations[product].get(level_key)
        if not agg_info or isinstance(agg_info, str):
            return None, 0, False, None
        button_title = agg_info.get("button_title")
        if not button_title:
            return None, 0, False, None
        unit_search_text = agg_info.get("unit_search_text")
        subtype_steps = 0
        subtype_enter = False
        variants = agg_info.get("variants")
        if variants and "(" in agg_display:
            subtype_name = agg_display.split("(")[1].rstrip(")")
            variant = variants.get(subtype_name)
            if variant:
                subtype_steps = variant.get("steps", 0)
                subtype_enter = variant.get("enter", False)
                unit_search_text = variant.get("unit_search_text", unit_search_text)
        return button_title, subtype_steps, subtype_enter, unit_search_text

    #Запуск
    def _start_task_common(self, product, line, agg_display, quantity):
        is_set = self.product_types.get(product, "normal") == "set"
        button_title, steps, enter, unit_search = self._parse_aggregation(product, agg_display)
        km_type = self.km_type_var.get()
        return button_title, steps, enter, unit_search, is_set, km_type

    def _run_one_task(self, product, line, agg_display, quantity, km_type):
        """Общая логика запуска одного задания: валидация, запуск потока."""
        path = self.path_var.get().strip()
        if not path or not os.path.isfile(path):
            messagebox.showerror("Ошибка", "Укажите правильный путь к DMC Manager.exe")
            return
        try:
            quantity = int(quantity)
            if quantity < 1:
                raise ValueError
        except ValueError:
            messagebox.showerror("Ошибка", "Некорректное количество")
            return
        if not product or not line:
            messagebox.showerror("Ошибка", "Выберите продукт и линию")
            return

        btn_title, steps, enter, unit_search, is_set, km_type_parsed = self._start_task_common(
            product, line, agg_display, quantity
        )
        close_app = self.close_app_var.get()
        self.save_config()
        self.status_var.set("Запуск одиночного задания...")
        self.set_buttons_state("disabled")
        threading.Thread(
            target=self.run_single_thread,
            args=(path, product, line, quantity, btn_title, steps, enter, unit_search, is_set, km_type, close_app),
            daemon=True
        ).start()

    def start_single_task(self):
        selected = self.tree.selection()
        if selected:
            item = selected[0]
            vals = self.tree.item(item, "values")
            product, line, agg_display, quantity, km_type = vals[0], vals[1], vals[2], int(vals[3]), vals[4] if len(
                vals) > 4 else "Собственные КМ"
            self._run_one_task(product, line, agg_display, quantity, km_type)
        else:
            product = self.product_var.get().strip()
            line = self.line_var.get().strip()
            agg_display = self.aggregation_var.get().strip()
            if self.subtype_combo.winfo_ismapped():
                subtype = self.subtype_var.get().strip()
                agg_display = f"{agg_display} ({subtype})" if subtype else agg_display
            quantity = self.quantity_var.get()
            km_type = self.km_type_var.get()
            self._run_one_task(product, line, agg_display, quantity, km_type)

    def run_single_thread(self, path, product, line, quantity, btn_title, steps, enter, unit_search, is_set, km_type, close_app):
        try:
            bot = DMCManagerBot(path)
            bot.start()
            bot.create_task(product, line, quantity,
                            aggregation_button_title=btn_title,
                            subtype_steps=steps,
                            subtype_enter=enter,
                            unit_search_text_override=unit_search,
                            is_set=is_set,
                            km_type=km_type)
            if close_app:
                bot.stop()
            self.after(0, self.on_success)
        except Exception as e:
            self.after(0, self.on_error, str(e))

    def start_queue(self):
        path = self.path_var.get().strip()
        if not path or not os.path.isfile(path):
            messagebox.showerror("Ошибка", "Укажите правильный путь к DMC Manager.exe")
            return
        tasks = self.tree.get_children()
        if not tasks:
            messagebox.showerror("Ошибка", "Очередь пуста")
            return

        self.task_list = []
        for item in tasks:
            vals = self.tree.item(item, "values")
            product, line, agg_display, qty = vals[0], vals[1], vals[2], int(vals[3])
            km_type = vals[4] if len(vals) > 4 else "Собственные КМ"
            btn_title, steps, enter, unit_search, is_set, _ = self._start_task_common(product, line, agg_display, qty)
            self.task_list.append((product, line, qty, btn_title, steps, enter, unit_search, is_set, km_type))

        close_app = self.close_app_var.get()
        self.save_config()
        self.status_var.set(f"Запуск очереди ({len(self.task_list)} заданий)...")
        self.set_buttons_state("disabled")
        self.progress["maximum"] = len(self.task_list)
        self.progress["value"] = 0
        self.task_status.config(text="")
        threading.Thread(target=self.run_queue_thread, args=(path, close_app), daemon=True).start()

    def run_queue_thread(self, path, close_app):
        try:
            bot = DMCManagerBot(path)
            bot.start()
            for idx, (prod, line, qty, btn_title, steps, enter, unit_search, is_set, km_type) in enumerate(self.task_list, 1):
                msg = f"Выполняется {idx}/{len(self.task_list)}: {prod[:50]}"
                self.after(0, self.task_status.configure, {"text": msg})
                bot.create_task(prod, line, qty,
                                aggregation_button_title=btn_title,
                                subtype_steps=steps,
                                subtype_enter=enter,
                                unit_search_text_override=unit_search,
                                is_set=is_set,
                                km_type=km_type)
                self.after(0, self.progress.step)
            if close_app:
                bot.stop()
            self.after(0, self.on_success)
        except Exception as e:
            self.after(0, self.on_error, str(e))

    def on_success(self):
        self.status_var.set("Все задания выполнены успешно!")
        self.task_status.config(text="")
        self.set_buttons_state("normal")
        messagebox.showinfo("Готово", "Задания созданы в DMC Manager")

    def on_error(self, error_msg):
        self.status_var.set("Ошибка")
        self.task_status.config(text="")
        self.set_buttons_state("normal")
        messagebox.showerror("Ошибка", f"Не удалось выполнить:\n{error_msg}")

    def set_buttons_state(self, state):
        self.run_single_btn.config(state=state)
        self.run_queue_btn.config(state=state)

    def open_logs(self):
        log_dir = str(LOG_DIR)
        if not os.path.exists(log_dir):
            os.makedirs(log_dir, exist_ok=True)
        if os.name == "nt":
            os.startfile(log_dir)
        else:
            subprocess.run(["xdg-open", log_dir])

    def clear_log(self):
        if messagebox.askyesno("Очистка лога", "Удалить содержимое файла лога?"):
            try:
                open(LOG_FILE, "w").close()
                self.status_var.set("Лог очищен")
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось очистить лог: {e}")

    def on_close(self):
        if self.tree.get_children():
            if messagebox.askyesno("Выход", "В очереди есть задания. Сохранить перед выходом?"):
                self.save_queue()
        self.save_config()
        self.destroy()

if __name__ == "__main__":
    app = KMTaskerApp()
    app.mainloop()