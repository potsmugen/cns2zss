#!/usr/bin/env python3
# cns2zss_gui.py - GUI for batch conversion of CNS/ST files to ZSS.
# Requires cns2zss.py in the same folder.

import os
import sys
import subprocess
import threading
import tkinter as tk
from collections import Counter
from tkinter import filedialog, font, messagebox, scrolledtext, ttk

from cns2zss import (
    convert_cns_to_zss,
    read_file_with_encoding,
    write_file_atomically,
)


def resource_path(relative_path):
    """Return a resource path that works from source and PyInstaller builds."""
    base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base_path, relative_path)


def enable_sharp_text():
    """Ask Windows not to stretch (blur) the window on scaled displays."""
    if sys.platform != "win32":
        return

    try:
        import ctypes
        ctypes.OleDLL("shcore").SetProcessDpiAwareness(1)
    except (ImportError, AttributeError, OSError):
        # Already set, or not supported by this Windows version
        pass


# How the converter words the warnings that need fixing by hand
MANUAL_FIX_ENDINGS = (
    "Manual adjustment required.",
    "the engine rejects this controller",
)


class Tooltip:
    """Show a short help text while the mouse rests on a widget."""
    DELAY_MS = 500

    def __init__(self, widget, text):
        self.widget = widget
        self.text = text
        self.timer = None
        self.window = None
        widget.bind("<Enter>", self.schedule, add='+')
        widget.bind("<Leave>", self.hide, add='+')
        widget.bind("<ButtonPress>", self.hide, add='+')
        # Switching to another program also hides it
        widget.winfo_toplevel().bind("<FocusOut>", self.hide, add='+')

    def schedule(self, event=None):
        self.hide()
        self.timer = self.widget.after(self.DELAY_MS, self.show)

    def show(self):
        self.timer = None
        self.window = tk.Toplevel(self.widget)
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)

        windows = sys.platform == "win32"
        label = tk.Label(
            self.window,
            text=self.text,
            justify='left',
            background="SystemInfoBackground" if windows else "#ffffe1",
            foreground="SystemInfoText" if windows else "black",
            relief='solid',
            borderwidth=1,
            padx="4p",
            pady="2p"
        )
        label.pack()

        # Below the widget, or above it if there's no room on the screen
        widget = self.widget
        width = label.winfo_reqwidth()
        height = label.winfo_reqheight()
        right = widget.winfo_vrootx() + widget.winfo_vrootwidth()
        bottom = widget.winfo_vrooty() + widget.winfo_vrootheight()
        x = min(widget.winfo_pointerx(), right - width)
        y = widget.winfo_rooty() + widget.winfo_height() + 2
        if y + height > bottom:
            y = widget.winfo_rooty() - height - 2

        self.window.geometry(f"+{x}+{y}")

    def hide(self, event=None):
        if self.timer is not None:
            self.widget.after_cancel(self.timer)
            self.timer = None
        if self.window is not None:
            self.window.destroy()
            self.window = None


class CNS2ZSSApp:
    def __init__(self, root):
        self.root = root
        self.cancel_event = threading.Event()
        self.conversion_active = False
        self.worker_thread = None
        self.close_when_done = False
        root.title("CNS to ZSS Converter")

        # Sizes below are for a 100% display; px() scales them for larger ones
        scale = max(1.0, root.winfo_fpixels("1i") / 96)

        def px(size):
            return round(size * scale)

        root.geometry(f"{px(750)}x{px(550)}")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        if sys.platform == "win32":
            root.iconbitmap(resource_path(os.path.join("assets", "icon.ico")))
        else:
            self.window_icon = tk.PhotoImage(
                file=resource_path(os.path.join("assets", "icon.png"))
            )
            root.iconphoto(True, self.window_icon)

        # Margins and gaps follow Microsoft's Win32 layout guide
        margin = px(11)
        gap = px(7)

        main = ttk.Frame(root, padding=margin)
        main.pack(fill='both', expand=True)
        main.columnconfigure(0, weight=1)

        def add_button(parent, text, command, tooltip=None, **options):
            button = ttk.Button(
                parent, text=text, command=command, width=16, **options
            )
            # Gap before every button except the first in its row
            first = not parent.pack_slaves()
            button.pack(side='left', padx=(0 if first else gap, 0))
            if tooltip:
                Tooltip(button, tooltip)
            return button

        # File list
        ttk.Label(main, text="Files to convert:").grid(row=0, sticky='w')

        list_frame = ttk.Frame(main)
        list_frame.grid(row=1, sticky='ew', pady=(px(5), gap))
        list_frame.columnconfigure(0, weight=1)

        # The default row height ignores display scaling and cuts off the text
        line_height = font.nametofont("TkDefaultFont").metrics("linespace")
        ttk.Style(root).configure("Treeview", rowheight=line_height + px(4))

        # Each row's ID is the full path of its file
        self.file_list = ttk.Treeview(
            list_frame,
            columns=("file", "folder"),
            show="headings",
            selectmode="extended",
            height=6
        )
        self.file_list.heading("file", text="File", anchor='w')
        self.file_list.heading("folder", text="Folder", anchor='w')
        self.file_list.column(
            "file", width=px(200), minwidth=px(80), stretch=False
        )
        self.file_list.column("folder", width=px(400), minwidth=px(80))
        self.file_list.grid(row=0, column=0, sticky='ew')
        self.file_list.bind("<Double-Button-1>", self.open_input_file)
        self.file_list.bind(
            "<<TreeviewSelect>>",
            lambda event: self.update_file_buttons()
        )
        Tooltip(self.file_list, "Double-click a file to open it")

        list_scrollbar = ttk.Scrollbar(list_frame, command=self.file_list.yview)
        list_scrollbar.grid(row=0, column=1, sticky='ns')
        self.file_list.configure(yscrollcommand=list_scrollbar.set)

        file_buttons = ttk.Frame(main)
        file_buttons.grid(row=2, sticky='w')
        add_button(file_buttons, "Add files...", self.add_files)
        self.remove_btn = add_button(
            file_buttons,
            "Remove",
            self.remove_selected,
            "Takes the selected files off the list. The files aren't deleted"
        )
        add_button(
            file_buttons,
            "Clear list",
            self.clear_all,
            "Takes all files off the list. The files aren't deleted"
        )
        self.open_folder_btn = add_button(
            file_buttons,
            "Open folder",
            self.open_location
        )
        self.update_file_buttons()

        # "Remove" drops warnings and code the engine ignores; `:=` warnings stay.
        option_frame = ttk.Frame(main)
        option_frame.grid(row=3, sticky='w', pady=margin)
        ttk.Label(option_frame, text="Incorrect code:").pack(side='left')
        self.incorrect_code = tk.StringVar(value="Comment out")
        dropdown = ttk.Combobox(
            option_frame,
            textvariable=self.incorrect_code,
            values=("Comment out", "Remove"),
            state='readonly',
            width=16
        )
        dropdown.pack(side='left', padx=(px(5), 0))
        # Don't leave the chosen text highlighted
        dropdown.bind(
            "<<ComboboxSelected>>",
            lambda event: dropdown.selection_clear()
        )
        Tooltip(
            dropdown,
            "What to do with code the engine ignores.\n"
            "Comment out: keep it as comments, with a warning\n"
            "Remove: leave it out\n"
            "Code that needs manual fixing is always kept"
        )

        # Log area
        ttk.Label(main, text="Log:").grid(row=4, sticky='w')

        self.log_text = scrolledtext.ScrolledText(
            main,
            wrap=tk.WORD,
            height=15,
            state='disabled'
        )
        self.log_text.tag_configure("error", foreground="#c00000")
        self.log_text.tag_configure("manual_fix", foreground="#b35900")
        # Outside Windows, a read-only log needs this for Ctrl+C to work
        self.log_text.bind(
            "<Button-1>",
            lambda event: self.log_text.focus_set()
        )
        self.log_text.grid(row=5, sticky='nsew', pady=(px(5), gap))
        # Only the log grows and shrinks with the window
        main.rowconfigure(5, weight=1)

        bottom_row = ttk.Frame(main)
        bottom_row.grid(row=6, sticky='ew')
        add_button(bottom_row, "Clear log", self.clear_log)

        convert_buttons = ttk.Frame(bottom_row)
        convert_buttons.pack(side='right', padx=(gap, 0))
        self.convert_sel_btn = add_button(
            convert_buttons,
            "Convert selected",
            lambda: self.convert_files(use_selection=True),
            "Saves each selected file as a .zss next to the original"
        )
        self.convert_all_btn = add_button(
            convert_buttons,
            "Convert all",
            lambda: self.convert_files(use_selection=False),
            "Saves every listed file as a .zss next to the original"
        )
        self.cancel_btn = add_button(
            convert_buttons,
            "Stop",
            self.cancel_conversion,
            "Finishes the current file, then stops. Converted files are kept",
            state='disabled'
        )

        # Don't let the window shrink past the buttons; only the log shrinks.
        root.update_idletasks()
        root.minsize(
            root.winfo_reqwidth(),
            root.winfo_reqheight() - self.log_text.winfo_reqheight() + px(60)
        )

    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select CNS files",
            filetypes=[
                ("Mugen extensions", "*.cns *.cmd *.st"),
                ("All files", "*.*")
            ]
        )

        for path in paths:
            if not self.file_list.exists(path):
                folder, name = os.path.split(os.path.normpath(path))
                self.file_list.insert(
                    "", tk.END, iid=path, values=(name, folder)
                )

    def update_file_buttons(self):
        """Grey out the buttons that need a selected file."""
        state = 'normal' if self.file_list.selection() else 'disabled'
        self.remove_btn.config(state=state)
        self.open_folder_btn.config(state=state)

    def remove_selected(self):
        self.file_list.delete(*self.file_list.selection())
        # Some Tk versions don't report a selection change when rows are deleted
        self.update_file_buttons()

    def clear_all(self):
        self.file_list.delete(*self.file_list.get_children())
        self.update_file_buttons()

    def clear_log(self):
        self.log_text.config(state='normal')
        self.log_text.delete(1.0, tk.END)
        self.log_text.config(state='disabled')

    def open_input_file(self, event):
        """Open the double-clicked input file with its default application."""
        filepath = self.file_list.identify_row(event.y)
        if not filepath:
            return "break"

        if not os.path.isfile(filepath):
            messagebox.showerror("Error", f"File does not exist: {filepath}")
            return "break"

        self._open_with_default_app(filepath, "file")
        return "break"

    def _open_with_default_app(self, path, description):
        try:
            if sys.platform == "win32":
                os.startfile(path)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])
            else:
                subprocess.Popen(["xdg-open", path])
        except Exception as error:
            messagebox.showerror(
                "Error",
                f"Could not open {description}: {error}"
            )

    def open_location(self):
        """Open the OS file browser at the folder of the selected file."""
        filepath = self.file_list.selection()[0]
        folder = os.path.dirname(os.path.abspath(filepath))

        if not os.path.exists(folder):
            messagebox.showerror(
                "Error",
                f"Folder does not exist: {folder}"
            )
            return

        self._open_with_default_app(folder, "folder")

    def log(self, msg, tag=None):
        # Schedule on main thread so it's safe to call from worker threads
        self.root.after(0, self._log_impl, msg, tag)

    def _log_impl(self, msg, tag):
        self.log_text.config(state='normal')
        self.log_text.insert(tk.END, msg + "\n", tag or ())
        self.log_text.config(state='disabled')
        self.log_text.see(tk.END)

    def _log_warnings(self, warnings):
        """Log a file's warnings, with identical ones merged into one line."""
        if not warnings:
            return

        total = len(warnings)
        manual = sum(w.endswith(MANUAL_FIX_ENDINGS) for w in warnings)
        summary = f"  {total} warning{'s' if total > 1 else ''}"
        if manual:
            summary += f", {manual} need{'s' if manual == 1 else ''} manual fixing"
        self.log(summary, "manual_fix" if manual else None)

        for warning, count in Counter(warnings).items():
            repeats = f" (x{count})" if count > 1 else ""
            needs_fix = warning.endswith(MANUAL_FIX_ENDINGS)
            self.log(
                f"  WARNING: {warning}{repeats}",
                "manual_fix" if needs_fix else None
            )

    def convert_files(self, use_selection):
        if self.conversion_active:
            return

        if use_selection:
            paths = self.file_list.selection()

            # With a single file listed, there's nothing to choose.
            if not paths and len(self.file_list.get_children()) == 1:
                paths = self.file_list.get_children()

            if not paths:
                messagebox.showwarning(
                    "No selection",
                    "Please select at least one file."
                )
                return
        else:
            paths = self.file_list.get_children()

            if not paths:
                messagebox.showwarning(
                    "No files",
                    "Please add at least one file."
                )
                return

        # Pre-confirm overwrites on the main thread
        approved = []

        for filepath in paths:
            outpath = filepath + ".zss"

            if os.path.exists(outpath):
                answer = messagebox.askyesnocancel(
                    "File exists",
                    f"{os.path.basename(outpath)} already exists.\n"
                    "Overwrite?",
                    icon='warning'
                )

                if answer is None:
                    self.log("Conversion cancelled by user.")
                    return
                elif answer:
                    approved.append(filepath)
            else:
                approved.append(filepath)

        if not approved:
            self.log("Nothing to convert (all skipped or cancelled).")
            return

        self.cancel_event.clear()
        self.conversion_active = True
        self.convert_sel_btn.config(state='disabled')
        self.convert_all_btn.config(state='disabled')
        self.cancel_btn.config(state='normal')
        self.log(f"Starting conversion of {len(approved)} file(s)...")

        # Run the heavy work off the UI thread
        self.worker_thread = threading.Thread(
            target=self._convert_worker,
            args=(approved, self.incorrect_code.get() == "Comment out"),
            daemon=True
        )
        self.worker_thread.start()

    def cancel_conversion(self):
        if not self.conversion_active or self.cancel_event.is_set():
            return

        if self.worker_thread is not None and not self.worker_thread.is_alive():
            return

        self.cancel_event.set()
        self.cancel_btn.config(state='disabled')
        self.log("Stopping after the current file...")

    def on_close(self):
        if not self.conversion_active:
            self.root.destroy()
            return

        close_after_cancel = messagebox.askyesno(
            "Conversion in progress",
            "Stop the batch and close after the current file finishes?",
            parent=self.root
        )
        if close_after_cancel:
            # The batch may have ended while the prompt was open
            if not self.conversion_active:
                self.root.destroy()
                return

            self.close_when_done = True
            self.cancel_conversion()

    def _convert_worker(self, paths, keep_warnings=True):
        converted = 0
        skipped = 0
        failed = 0
        cancelled = False

        for filepath in paths:
            if self.cancel_event.is_set():
                cancelled = True
                break

            outpath = filepath + ".zss"
            self.log(f"Processing: {os.path.basename(filepath)}")

            try:
                data, _ = read_file_with_encoding(filepath)
                warnings = []
                zss_data = convert_cns_to_zss(data, keep_warnings, warnings)

                if zss_data == '(NO_STATEDDEF)':
                    self.log(
                        "  -> Skipped: no [Statedef] found, "
                        "file left unchanged."
                    )
                    skipped += 1
                else:
                    write_file_atomically(outpath, zss_data)
                    self.log(f"  -> Saved: {outpath}")

                    self._log_warnings(warnings)
                    converted += 1

            except Exception as error:
                self.log(f"  ERROR: {error}", "error")
                failed += 1

        # Hand control back to the main thread for UI updates
        self.root.after(
            0,
            self._convert_done,
            converted,
            skipped,
            failed,
            len(paths),
            cancelled
        )

    def _convert_done(self, converted, skipped, failed, total, cancelled):
        status = "Stopped" if cancelled else "Done"
        summary = (
            f"{status}. Converted: {converted}; skipped: {skipped}; "
            f"failed: {failed}"
        )
        if cancelled:
            not_started = total - converted - skipped - failed
            summary += f"; not started: {not_started}"
        summary += f" (of {total} file(s))."
        self.log(summary)

        self.conversion_active = False
        self.worker_thread = None
        self.convert_sel_btn.config(state='normal')
        self.convert_all_btn.config(state='normal')
        self.cancel_btn.config(state='disabled')

        if self.close_when_done:
            self.root.destroy()


if __name__ == "__main__":
    enable_sharp_text()
    root = tk.Tk()
    app = CNS2ZSSApp(root)
    root.mainloop()
