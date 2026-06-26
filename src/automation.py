import time
import re
from pathlib import Path
import subprocess
import pyautogui
from pywinauto import Desktop
from pywinauto.findwindows import find_windows
from pywinauto.timings import Timings

Timings.window_find_timeout = 30

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(exist_ok=True)
LOG_FILE = str(LOG_DIR / "kmtasker_log.txt")

def log(message):
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%H:%M:%S')} - {message}\n")

class DMCManagerBot:
    def __init__(self, dmc_manager_path):
        self.dmc_manager_path = dmc_manager_path
        self.main_window = None
        self.target_re = ".*Задания на производство.*"

    def start(self):
        log("Запуск бота DMC Manager")
        try:
            found = find_windows(title_re=self.target_re, backend="uia", visible_only=True)
            if found:
                hwnd = found[0]
                self.main_window = Desktop(backend="uia").window(handle=hwnd)
                self.main_window.wait("visible", timeout=10)
                log(f"Подключились к существующему окну: '{self.main_window.window_text()}'")
        except Exception as e:
            log(f"Ошибка при поиске окна: {e}")

        if not self.main_window:
            log("Окно не найдено, запускаем DMC Manager...")
            try:
                subprocess.Popen(self.dmc_manager_path, shell=False)
                log("DMC Manager запущен")
            except Exception as e:
                log(f"Ошибка запуска: {e}")
                raise RuntimeError(f"Не удалось запустить DMC Manager: {e}")

            start = time.time()
            timeout = 60
            while time.time() - start < timeout:
                try:
                    found = find_windows(title_re=self.target_re, backend="uia", visible_only=True)
                    if found:
                        hwnd = found[0]
                        self.main_window = Desktop(backend="uia").window(handle=hwnd)
                        self.main_window.wait("visible", timeout=10)
                        log(f"Окно найдено: '{self.main_window.window_text()}'")
                        break
                except:
                    pass
                time.sleep(0.7)

            if not self.main_window:
                raise RuntimeError("Главное окно не обнаружено (поиск по 'Задания на производство')")

        try:
            self.main_window.maximize()
            log("Окно максимизировано")
        except Exception as e:
            log(f"Ошибка максимизации: {e}")
        time.sleep(0.7)

    def _extract_unit_prefix(self, button_title):
        return re.sub(r'\s*\[\d+\]$', '', button_title).strip()

    def _click_subtype_arrow(self, agg_btn):
        rect = agg_btn.rectangle()
        win_rect = self.main_window.rectangle()

        screen_x = win_rect.left + rect.right - 15
        screen_y = win_rect.top + rect.top - 15 + int(rect.height() / 2)
        log(f"Абсолютные координаты клика: ({screen_x}, {screen_y})")
        pyautogui.click(screen_x, screen_y)
        time.sleep(0.4)

    def create_task(self, product_name, line_name, quantity,
                    aggregation_button_title=None, subtype_steps=0, subtype_enter=False,
                    unit_search_text_override=None, is_set=False,
                    km_type="Собственные КМ"):
        log(f"Создание задания: продукт={product_name}, линия={line_name}, кол-во={quantity}, "
            f"агрегация={aggregation_button_title}, subtype_steps={subtype_steps}, набор={is_set}, "
            f"тип_КМ={km_type}")

        add_btn = self.main_window.child_window(title="Добавить задание", control_type="Button")
        add_btn.wait("enabled", timeout=15)
        add_btn.click()
        log("Клик 'Добавить задание'")
        time.sleep(0.7)

        # NEW: Выбор "Честный Знак" сразу после создания задания
        cz_radio = self.main_window.child_window(
            title="Честный Знак",
            control_type="RadioButton"
        )
        cz_radio.wait("visible", timeout=10)
        cz_radio.click()
        log("Выбран 'Честный Знак'")
        time.sleep(0.3)

        # Ввод продукта
        combo = self.main_window.child_window(
            auto_id="QApplication.MainWindow.centralwidget.Form.frmTasks.scrollArea.qt_scrollarea_viewport.sca.Form.main_frame.edit_frame.edit_task_main_frame.cbxProduct",
            control_type="ComboBox"
        )
        combo.wait("visible", timeout=15)
        edit = combo.child_window(control_type="Edit")
        edit.wait("enabled", timeout=10)
        edit.set_focus()
        edit.set_edit_text("")
        edit.type_keys(product_name, with_spaces=True)
        time.sleep(0.4)
        edit.type_keys("{DOWN}")
        time.sleep(0.2)
        edit.type_keys("{ENTER}")
        log(f"Продукт выбран: {product_name}")

        # Ожидание нужного чекбокса (старая логика) — только для НЕ наборов
        if not is_set:
            try:
                checkbox = self.main_window.child_window(
                    auto_id="QApplication.MainWindow.centralwidget.Form.frmTasks.scrollArea.qt_scrollarea_viewport.sca.Form.main_frame.edit_frame.edit_task_main_frame.btnUsePrintedDM",
                    control_type="CheckBox"
                )
                target_checkbox_text = "Типографские КМ"
                log(f"Ожидаем чекбокс '{target_checkbox_text}'...")
                for _ in range(35):
                    if checkbox.window_text() == target_checkbox_text:
                        log("Чекбокс переключился")
                        break
                    time.sleep(0.3)
                else:
                    log("Чекбокс не переключился вовремя")
                time.sleep(0.4)
            except Exception as e:
                log(f"Ошибка проверки чекбокса: {e}")

        unit_search_text = unit_search_text_override
        if aggregation_button_title:
            log(f"Выбираем агрегацию: {aggregation_button_title}")
            agg_btn = self.main_window.child_window(title=aggregation_button_title, control_type="Button")
            agg_btn.wait("visible", timeout=10)
            agg_btn.click()
            time.sleep(0.3)

            if not unit_search_text_override:
                unit_search_text = self._extract_unit_prefix(aggregation_button_title)
                log(f"Ожидаемый префикс единицы измерения: '{unit_search_text}'")

            if subtype_steps > 0:
                log(f"Выбираем подтип: {subtype_steps} нажатий Down, enter={subtype_enter}")
                self._click_subtype_arrow(agg_btn)
                for _ in range(subtype_steps):
                    self.main_window.type_keys("{DOWN}")
                    time.sleep(0.05)
                if subtype_enter:
                    self.main_window.type_keys("{ENTER}")
                    time.sleep(0.1)
        else:
            unit_search_text = "НБР" if is_set else " шт."

        # Выбор линии
        line_combo = self.main_window.child_window(
            auto_id="QApplication.MainWindow.centralwidget.Form.frmTasks.scrollArea.qt_scrollarea_viewport.sca.Form.main_frame.edit_frame.edit_task_main_frame.cbxLine",
            control_type="ComboBox"
        )
        line_combo.wait("visible", timeout=15)
        log("ComboBox линии найден")
        line_combo.set_focus()
        line_combo.expand()
        time.sleep(0.3)

        safe_name = line_name.replace('{', '{{}')
        safe_name = safe_name.replace('}', '{}}')
        safe_name = safe_name.replace('(', '{(}')
        safe_name = safe_name.replace(')', '{)}')

        line_combo.type_keys(safe_name)
        time.sleep(0.3)
        line_combo.type_keys("{ENTER}")
        log(f"Линия '{line_name}' выбрана клавиатурным поиском")

        time.sleep(0.5)

        # Проверка и переключение типа КМ — только для НЕ наборов
        if not is_set:
            km_checkbox = self.main_window.child_window(
                auto_id="QApplication.MainWindow.centralwidget.Form.frmTasks.scrollArea.qt_scrollarea_viewport.sca.Form.main_frame.edit_frame.edit_task_main_frame.btnUsePrintedDM",
                control_type="CheckBox"
            )
            km_checkbox.wait("visible", timeout=10)
            current_km = km_checkbox.window_text()
            log(f"Текущий тип КМ на форме: '{current_km}', требуется: '{km_type}'")

            if current_km != km_type:
                log(f"Переключаем чекбокс с '{current_km}' на '{km_type}'")
                km_checkbox.click()
                for _ in range(20):
                    if km_checkbox.window_text() == km_type:
                        log("Чекбокс переключился успешно")
                        break
                    time.sleep(0.1)
                else:
                    log("Внимание: не удалось подтвердить переключение чекбокса")
                time.sleep(0.3)
            else:
                log(f"Тип КМ уже '{km_type}', переключение не требуется")

        # Поиск спиннера количества
        spinners = [s for s in self.main_window.descendants(control_type="Spinner") if unit_search_text in s.window_text()]
        if not spinners:
            spinners = [s for s in self.main_window.descendants(control_type="Spinner") if " шт." in s.window_text()]
        if not spinners:
            raise RuntimeError(f"Spinner с текстом '{unit_search_text}' не найден")
        spinner = spinners[0]
        log(f"Найден Spinner: '{spinner.window_text()}'")

        spinner.set_focus()
        try:
            spinner.click()
        except:
            pass

        spinner.type_keys("{DELETE}")
        spinner.type_keys("^a")
        spinner.type_keys(str(quantity), with_spaces=True)
        log(f"Установлено количество: {quantity}")

        save_btn = self.main_window.child_window(title="Сохранить", control_type="Button")
        save_btn.wait("enabled", timeout=15)
        save_btn.click()
        log("Задание сохранено")
        time.sleep(0.15)

    def stop(self):
        if self.main_window:
            try:
                self.main_window.close()
                log("DMC Manager закрыт")
            except Exception as e:
                log(f"Ошибка при закрытии: {e}")