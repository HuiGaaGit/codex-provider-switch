from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtGui import QFont, QTextCursor
    from PySide6.QtWidgets import QApplication
    from provider_switch.code_editor import CodeEditor
except ImportError:
    QApplication = None


@unittest.skipUnless(QApplication is not None, "PySide6 is not installed")
class LineNumberEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.editor = CodeEditor()
        self.editor.resize(440, 230)
        self.editor.show()
        self.app.processEvents()

    def tearDown(self) -> None:
        self.editor.close()
        self.editor.deleteLater()
        self.app.processEvents()

    def test_empty_document_starts_at_line_one(self) -> None:
        self.assertEqual([1], [n for n, _, _ in self.editor.visible_line_numbers()])
        self.assertGreater(self.editor.viewportMargins().left(), 0)

    def test_numbers_never_modify_export_selection_or_modified_state(self) -> None:
        original = '# 配置预览\nmodel = "test-model"\n[features]\nfast_mode = true\n'
        self.editor.setPlainText(original)
        self.editor.document().setModified(False)
        self.editor.selectAll()
        self.editor.update_line_number_width()
        self.editor.line_number_area.update()
        self.app.processEvents()
        self.assertEqual(original, self.editor.toPlainText())
        self.assertEqual(original, self.editor.textCursor().selectedText().replace("\u2029", "\n"))
        self.assertFalse(self.editor.document().isModified())

    def test_gutter_grows_for_more_digits_and_font_changes(self) -> None:
        small = self.editor.line_number_width()
        self.editor.setPlainText("\n".join(str(i) for i in range(1200)))
        self.app.processEvents()
        wider = self.editor.line_number_width()
        self.assertGreater(wider, small)
        font = QFont(self.editor.font())
        font.setPointSize(22)
        self.editor.setFont(font)
        self.app.processEvents()
        self.assertGreater(self.editor.line_number_width(), wider)
        self.assertEqual(self.editor.line_number_width(), self.editor.viewportMargins().left())

    def test_vertical_scrolling_tracks_visible_document_lines(self) -> None:
        self.editor.setPlainText("\n".join(f"line-{n}" for n in range(1500)))
        self.app.processEvents()
        self.editor.verticalScrollBar().setValue(self.editor.verticalScrollBar().maximum())
        self.app.processEvents()
        lines = [n for n, _, _ in self.editor.visible_line_numbers()]
        self.assertGreater(lines[0], 1)
        self.assertEqual(1500, lines[-1])

    def test_horizontal_scrolling_does_not_move_gutter(self) -> None:
        self.editor.setPlainText("x" * 2000 + "\nsecond")
        self.app.processEvents()
        geometry = self.editor.line_number_area.geometry()
        self.editor.horizontalScrollBar().setValue(self.editor.horizontalScrollBar().maximum())
        self.app.processEvents()
        self.assertEqual(geometry, self.editor.line_number_area.geometry())
        self.assertEqual([1, 2], [n for n, _, _ in self.editor.visible_line_numbers()])

    def test_undo_redo_preserve_real_line_count(self) -> None:
        self.editor.setPlainText("first")
        self.editor.moveCursor(QTextCursor.End)
        self.editor.insertPlainText("\nsecond")
        self.assertEqual(2, self.editor.blockCount())
        self.editor.undo()
        self.assertEqual("first", self.editor.toPlainText())
        self.assertEqual(1, self.editor.blockCount())
        self.editor.redo()
        self.assertEqual(2, self.editor.blockCount())


class TkLineNumberTests(unittest.TestCase):
    def test_compatibility_gutter_scrolls_without_changing_text(self) -> None:
        import tkinter as tk
        from tkinter import ttk
        from provider_switch.tk_line_numbers import TextLineNumbers

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display is unavailable")
        try:
            root.attributes("-alpha", 0)
            root.geometry("500x240")
            text = tk.Text(root, wrap="none", font=("Cascadia Mono", 10))
            scrollbar = ttk.Scrollbar(root, command=text.yview)
            gutter = TextLineNumbers(root, text, scrollbar)
            gutter.pack(side="left", fill="y")
            scrollbar.pack(side="right", fill="y")
            text.pack(fill="both", expand=True)
            original = "\n".join(f"model-{i}" for i in range(1300))
            text.insert("1.0", original)
            text.edit_modified(False)
            root.update()
            self.assertEqual(1, gutter.visible_numbers[0])
            text.yview_moveto(1)
            root.update()
            gutter.redraw()
            self.assertGreater(gutter.visible_numbers[0], 1)
            self.assertEqual(original, text.get("1.0", "end-1c"))
            self.assertFalse(text.edit_modified())
        finally:
            root.destroy()
