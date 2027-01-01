"""Takes the README screenshot: python .github/screenshot.py <new demo folder> <image>

Converts made-up characters in the real window, so it shows no personal paths
"""
import os
import sys
import time
import tkinter as tk

from PIL import ImageGrab

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import cns2zss_gui as gui

TIMEOUT_SECONDS = 30

# One clean file, one with an ordinary warning and one that needs manual fixing
DEMO_FILES = {
    "disco_grandpa": """\
[Statedef 200]
type = S
anim = 200

[State 200, End]
type = ChangeState
trigger1 = AnimTime = 0
value = 0
""",
    "kung_fu_goose": """\
[Statedef 1000]
type = S

[State 1000, Honk]
type = PlaySnd
trigger1 = Time = 0
value = 1000, 0
value = 1000, 1
""",
    "ninja_intern": """\
[Statedef 3000]
type = A

[State 3000, Coffee break]
type = Null
trigger1 = var(5) := 1
""",
}


def make_demo(folder):
    # Fails if the folder exists, so it can't write into a real game
    os.makedirs(folder)
    paths = []
    for name, text in DEMO_FILES.items():
        char_folder = os.path.join(folder, "chars", name)
        os.makedirs(char_folder)
        path = os.path.join(char_folder, f"{name}.cns")
        with open(path, "w", encoding="utf-8") as file:
            file.write(text)
        paths.append(path)
    return paths


def window_area(root):
    if sys.platform != "win32":
        x, y = root.winfo_rootx(), root.winfo_rooty()
        return x, y, x + root.winfo_width(), y + root.winfo_height()

    import ctypes
    from ctypes import wintypes
    # Includes the title bar but not the invisible border around the window
    area = wintypes.RECT()
    window = wintypes.HWND(int(root.wm_frame(), 16))
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(
        window, 9, ctypes.byref(area), ctypes.sizeof(area)
    ):
        sys.exit("Could not get the window position")
    return area.left, area.top, area.right, area.bottom


def fail(root, kind, error, trace):
    # Otherwise Tkinter prints the error and keeps the window open
    sys.excepthook(kind, error, trace)
    os._exit(1)


def main():
    folder, image = map(os.path.abspath, sys.argv[1:3])
    paths = make_demo(folder)
    gui.enable_sharp_text()
    tk.Tk.report_callback_exception = fail
    # The mouse could be over a button
    gui.Tooltip.schedule = lambda *_: None
    # The demo files replace the ones picked in the dialog
    gui.filedialog.askopenfilenames = lambda **_: paths

    root = tk.Tk()
    app = gui.CNS2ZSSApp(root)
    root.geometry("+20+20")
    root.attributes("-topmost", True)
    root.focus_force()
    deadline = time.monotonic() + TIMEOUT_SECONDS

    def convert():
        app.add_files()
        app.convert_files(use_selection=False)
        root.after(100, wait_until_done)

    def wait_until_done():
        if not app.conversion_active:
            # Gives the window time to draw the last lines
            root.after(1000, take_picture)
        elif time.monotonic() > deadline:
            sys.exit("The conversion took too long")
        else:
            root.after(100, wait_until_done)

    def take_picture():
        missing = [path for path in paths if not os.path.exists(path + ".zss")]
        if missing:
            sys.exit(f"Not converted: {missing}")
        area = window_area(root)
        screen = root.winfo_screenwidth(), root.winfo_screenheight()
        print(f"Window: {area}, screen: {screen}")
        if area[2] > screen[0] or area[3] > screen[1]:
            sys.exit("The screen is too small for the whole window")
        ImageGrab.grab(area).save(image, optimize=True)
        root.destroy()

    # The conversion runs in a thread that needs a real mainloop()
    root.after(1000, convert)
    root.mainloop()


if __name__ == "__main__":
    main()
