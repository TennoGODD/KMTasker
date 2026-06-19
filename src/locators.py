from pywinauto import Application
from time import sleep

sleep(2)
app = Application(backend="uia").connect(title="1.0.4.7.b0023 Задания на производство.")
dlg = app.window(title="1.0.4.7.b0023 Задания на производство.")
dlg.print_control_identifiers()


