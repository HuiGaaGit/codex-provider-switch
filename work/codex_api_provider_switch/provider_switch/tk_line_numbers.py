"""Line numbers for the compatibility UI without changing Text contents."""
from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont


class TextLineNumbers(tk.Canvas):
    def __init__(self, parent, text: tk.Text, scrollbar) -> None:
        super().__init__(parent, width=40, background="#f0f3f5", highlightthickness=0, takefocus=False)
        self.text = text
        self.scrollbar = scrollbar
        self._pending = False
        self.visible_numbers: list[int] = []
        self.text.configure(yscrollcommand=self._on_scroll)
        for event in ("<Configure>", "<KeyRelease>", "<ButtonRelease-1>", "<<Modified>>", "<<Paste>>", "<<Cut>>"):
            self.text.bind(event, self.schedule_redraw, add="+")
        self.schedule_redraw()

    def _on_scroll(self, first, last) -> None:
        self.scrollbar.set(first, last)
        self.schedule_redraw()

    def schedule_redraw(self, *_args) -> None:
        if not self._pending:
            self._pending = True
            self.after_idle(self.redraw)

    def redraw(self) -> None:
        self._pending = False
        self.delete("all")
        font = tkfont.Font(font=self.text.cget("font"))
        digits = max(2, len(self.text.index("end-1c").split(".")[0]))
        width = 14 + font.measure("9") * digits
        self.configure(width=width)
        self.visible_numbers = []
        index = self.text.index("@0,0")
        while self.text.compare(index, "<", "end"):
            info = self.text.dlineinfo(index)
            if info is None:
                break
            line = int(index.split(".")[0])
            self.visible_numbers.append(line)
            self.create_text(width - 7, info[1] + info[3] / 2, anchor="e",
                             text=str(line), font=font, fill="#71818c")
            index = self.text.index(f"{line + 1}.0")
