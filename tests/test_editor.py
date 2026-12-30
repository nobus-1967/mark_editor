#!/usr/bin/env python3
"""Tests for Mark Editor 1.3.1 (GTK4)."""

import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
import uuid
from contextlib import suppress
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mark_editor.constants import (
    APP_NAME,
    CONVERT_FORMATS,
    DEFAULT_THEME,
    RELEASE,
    THEMES,
    VERSION,
)
from mark_editor.helpers import (
    add_heading_ids,
    add_toc,
    cleanup_temp_html,
    cleanup_temp_md,
    clear_pending_text,
    ensure_cache_dir,
    get_converter,
    load_font,
    load_theme,
    md_to_html,
    md_to_plain,
    regenerate_toc,
    remove_toc,
    save_font,
    save_theme,
)
from mark_editor.markdown_to_txt import _format_table_block
from mark_editor.pdf_printer import (
    PDF_PRINTER_CHOICES,
    find_pdf_printer,
    load_pdf_printer,
    load_pdf_printer_command,
    md_to_pdf,
    pdf_printer_title,
    resolve_pdf_printer,
    save_pdf_printer,
)
from mark_editor.window import _file_signature, conversion_settings


def _line_iter(buf, line: int):
    """Return a TextIter at the start of a 0-based *line* (GTK returns a tuple)."""
    _, it = buf.get_iter_at_line(line)
    return it


class _IsolatedConfigMixin:
    """Point mark_editor's config and cache dirs at a temporary directory."""

    def setUp(self):
        """Redirect config and cache dirs to a fresh temporary directory."""
        import mark_editor.helpers as mh

        self._orig = (mh.CONFIG_DIR, mh.SETTINGS_FILE, mh.CACHE_DIR)
        self._tmp = Path(tempfile.mkdtemp())
        mh.CONFIG_DIR = self._tmp / ".config"
        mh.SETTINGS_FILE = mh.CONFIG_DIR / "settings.json"
        mh.CACHE_DIR = self._tmp / ".cache"

    def tearDown(self):
        """Restore the original config and cache dirs."""
        import mark_editor.helpers as mh

        mh.CONFIG_DIR, mh.SETTINGS_FILE, mh.CACHE_DIR = self._orig


class TestAppMetadata(unittest.TestCase):
    """Check the application's static metadata constants."""

    def test_app_name(self):
        """APP_NAME is 'Mark Editor'."""
        self.assertEqual(APP_NAME, "Mark Editor")

    def test_version(self):
        """VERSION matches the current release."""
        self.assertEqual(VERSION, "1.3.1")

    def test_release(self):
        """RELEASE is auto-derived as the current year.month."""
        from datetime import datetime

        self.assertEqual(RELEASE, datetime.now().strftime("%Y.%m"))

    def test_themes(self):
        """Both light and dark themes are available, light is the default."""
        self.assertIn("light", THEMES)
        self.assertIn("dark", THEMES)
        self.assertEqual(DEFAULT_THEME, "light")


class TestConvertFormats(unittest.TestCase):
    """Verify export choices and their extension/layout mapping."""

    def test_convert_formats(self):
        """HTML5 landscape is removed; PDF landscape remains."""
        self.assertEqual(
            list(CONVERT_FORMATS),
            [
                "HTML5 file (.html)",
                "Plain text file (.txt)",
                "PDF file portrait (.pdf)",
                "PDF file landscape (.pdf)",
            ],
        )

    def test_conversion_settings(self):
        """Each choice maps to the right extension and page layout."""
        expected = [
            (".html", "portrait"),
            (".txt", "portrait"),
            (".pdf", "portrait"),
            (".pdf", "landscape"),
        ]
        self.assertEqual(
            [conversion_settings(choice) for choice in CONVERT_FORMATS], expected
        )


class TestFontStorage(_IsolatedConfigMixin, unittest.TestCase):
    """Verify the editor font family and size persistence."""

    def test_default_font(self):
        """The default editor font is Noto Sans Mono at size 16."""
        self.assertEqual(load_font(), ("Noto Sans Mono", 16))

    def test_save_and_load_font(self):
        """Saved font settings round-trip through settings.json."""
        save_font("Monospace", 18)
        self.assertEqual(load_font(), ("Monospace", 18))


class TestThemeStorage(_IsolatedConfigMixin, unittest.TestCase):
    """Verify the light/dark theme persistence."""

    def test_save_and_load_theme(self):
        """Saved theme mode round-trips through settings.json."""
        save_theme("dark")
        self.assertEqual(load_theme(), "dark")

    def test_load_default_when_missing(self):
        """A missing theme file yields the default (light) theme."""
        self.assertEqual(load_theme(), DEFAULT_THEME)


class TestCacheDir(_IsolatedConfigMixin, unittest.TestCase):
    """Verify the cache directory helper."""

    def test_ensure_cache_dir(self):
        """ensure_cache_dir creates the cache directory."""
        path = ensure_cache_dir()
        self.assertTrue(path.exists())
        self.assertTrue(path.is_dir())


class TestEditor(_IsolatedConfigMixin, unittest.TestCase):
    """Behavioral tests that instantiate the real GTK4 application."""

    def setUp(self):
        """Isolate config dirs, then instantiate the GTK4 app window."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("GtkSource", "5")

        super().setUp()
        try:
            from gi.repository import Adw, GLib

            self._app = Adw.Application(
                application_id=f"com.github.mark_editor.test.t{uuid.uuid4().hex}"
            )
            self._app.register()
            from mark_editor.window import MarkEditorWindow

            self.app = MarkEditorWindow(application=self._app)
            self.app.present()
            GLib.idle_add(lambda: None)
        except Exception:
            self.skipTest("GTK4 display not available")

    def tearDown(self):
        """Close the window and restore config dirs."""
        if hasattr(self, "app"):
            with suppress(Exception):
                self.app.close()
        super().tearDown()

    def test_title(self):
        """The window title contains the application name."""
        self.assertIn(APP_NAME, self.app.get_title())

    def test_heading(self):
        """Applying a heading level prefixes the line with ## ."""
        self.app._editor.set_text("text")
        self.app._on_heading(2)
        self.assertTrue(self.app._editor.get_text().startswith("## "))

    def test_paragraph(self):
        """Applying a paragraph removes the heading marker."""
        self.app._editor.set_text("## title")
        self.app._on_paragraph()
        self.assertFalse(self.app._editor.get_text().startswith("## "))

    def test_ordered_list(self):
        """Applying an ordered list prefixes the line with '1. '."""
        self.app._editor.set_text("item")
        with unittest.mock.patch(
            "mark_editor.window.OrderedListDialog",
            return_value=unittest.mock.MagicMock(),
        ) as mock_dlg:
            self.app._on_ordered_list()
            callback = mock_dlg.call_args.args[0]
            callback(1)
        self.assertTrue(self.app._editor.get_text().startswith("1. "))

    def test_unordered_list(self):
        """Applying an unordered list prefixes the line with '- '."""
        self.app._editor.set_text("item")
        self.app._on_unordered_list()
        self.assertTrue(self.app._editor.get_text().startswith("- "))

    def test_todo_list(self):
        """Todo List adds/updates the [ ]/[x] marker on list items only."""
        cases = (
            ("- task", False, "- [ ] task"),
            ("- task", True, "- [x] task"),
            ("* task", False, "* [ ] task"),
            ("1. task", False, "1. [ ] task"),
            ("- [ ] task", True, "- [x] task"),
            ("1. [x] task", False, "1. [ ] task"),
            ("[x] task", False, "[ ] task"),
            ("task", False, "task"),
        )
        for text, checked, expected in cases:
            self.app._editor.set_text(text)
            with unittest.mock.patch(
                "mark_editor.window.TodoListDialog",
                return_value=unittest.mock.MagicMock(),
            ) as mock_dlg:
                self.app._on_todo_list()
                callback = mock_dlg.call_args.args[0]
                callback(checked)
            self.assertEqual(self.app._editor.get_text(), expected, msg=(text, checked))

    def test_blockquote(self):
        """Applying a blockquote prefixes the line with '> '."""
        self.app._editor.set_text("quote")
        self.app._on_blockquote()
        self.assertTrue(self.app._editor.get_text().startswith("> "))

    def test_code_block_selection(self):
        """Code Block fences a selection, otherwise wraps the current line."""
        self.app._editor.set_text("code: x = 1")
        self.app._editor.select_all()
        with unittest.mock.patch(
            "mark_editor.window.ask_string",
            return_value=None,
        ) as mock_ask:
            self.app._on_code_block()
            callback = mock_ask.call_args.args[3]
            callback("python")
        self.assertEqual(self.app._editor.get_text(), "```python\ncode: x = 1\n```")

        self.app._editor.set_text("plain text")
        with unittest.mock.patch(
            "mark_editor.window.ask_string",
            return_value=None,
        ) as mock_ask:
            self.app._on_code_block()
            callback = mock_ask.call_args.args[3]
            callback("")
        self.assertEqual(self.app._editor.get_text(), "```\nplain text\n```")

    def test_wrap_selection(self):
        """Wrapping a selection surrounds it with the given marker."""
        self.app._editor.set_text("word")
        self.app._editor.select_all()
        self.app._wrap_selection("**")
        self.assertEqual(self.app._editor.get_text(), "**word**")

    def test_table(self):
        """Applying a table-row insert puts a pipe row on the next line."""
        self.app._editor.set_text("Header")
        with unittest.mock.patch(
            "mark_editor.window.TableRowDialog",
            return_value=unittest.mock.MagicMock(),
        ) as mock_dlg:
            self.app._on_add_table_row()
            callback = mock_dlg.call_args.args[0]
            callback(3)
        self.assertEqual(self.app._editor.get_text(), "Header\n| Cell | Cell | Cell |")

    def test_table_dialog_spins(self):
        """Table dialog spin buttons are usable and build the expected pattern."""
        from mark_editor.dialogs import TableDialog

        callback = unittest.mock.MagicMock()
        dlg = TableDialog(callback)
        self.assertEqual(dlg._cols_spin.get_adjustment().get_step_increment(), 1)
        self.assertEqual(dlg._rows_spin.get_adjustment().get_step_increment(), 1)
        self.assertGreater(dlg._cols_spin.get_climb_rate(), 0)
        dlg._cols_spin.set_value(3)
        dlg._rows_spin.set_value(3)
        dlg._on_insert()
        text = callback.call_args.args[0]
        self.assertIn("| Header | Header | Header |", text)
        self.assertIn("| --- | --- | --- |", text)
        self.assertEqual(text.count("| Cell | Cell | Cell |"), 3)
        self.assertIn("| Footer | Footer | Footer |", text)

    def test_table_align_insert(self):
        """Alignment marker inserts at the cursor when no marker cell is set."""
        self.app._apply_table_align(":---")
        self.assertEqual(self.app._editor.get_text(), ":---")
        self.app._editor.set_text("old")
        self.app._editor.select_all()
        self.app._apply_table_align(":---:")
        self.assertEqual(self.app._editor.get_text(), ":---:")

    def test_table_align_change_cell(self):
        """Alignment marker changes the marker cell under the cursor."""
        row = "| :--- | :---: | ---: |"
        self.app._editor.set_text(row)
        buf = self.app._editor.get_buffer()
        _, cursor = buf.get_iter_at_line(0)
        cursor.forward_chars(17)
        buf.place_cursor(cursor)
        self.app._apply_table_align(":---:")
        self.assertEqual(self.app._editor.get_text(), "| :--- | :---: | :---: |")

    def test_table_align_center_dialog_default(self):
        """The Table Alignment dialog defaults to the ``---`` (none) option."""
        from mark_editor.dialogs import TableAlignDialog

        callback = unittest.mock.MagicMock()
        dlg = TableAlignDialog(callback)
        dlg._on_ok()
        self.assertEqual(callback.call_args.args[0], "---")

    def test_balance_table(self):
        """Balance Table pads every row to equal column widths."""
        table = (
            "| Name       | Age |\n"
            "| :---       | :---: |\n"
            "| Alice      | 30 |\n"
            "| Bob        | 25 |"
        )
        self.app._editor.set_text(table)
        _, cursor = self.app._editor.get_buffer().get_iter_at_line(2)
        self.app._editor.get_buffer().place_cursor(cursor)
        self.app._on_balance_table()
        expected = (
            "| Name  | Age   |\n"
            "| :---  | :---: |\n"
            "| Alice | 30    |\n"
            "| Bob   | 25    |\n"
        )
        self.assertEqual(self.app._editor.get_text(), expected)
        self.assertEqual(
            len(self.app._editor.get_line_text(1).split("|")),
            len(self.app._editor.get_line_text(4).split("|")),
        )

    def test_line_up_single(self):
        """Line Up swaps a single line with the one above."""
        self.app._editor.set_text("first\nsecond\nthird")
        self.app._editor.get_buffer().place_cursor(
            _line_iter(self.app._editor.get_buffer(), 1)
        )
        self.app._on_line_up()
        self.assertEqual(self.app._editor.get_text(), "second\nfirst\nthird")

    def test_line_down_single(self):
        """Line Down swaps a single line with the one below."""
        self.app._editor.set_text("first\nsecond\nthird")
        self.app._editor.get_buffer().place_cursor(
            _line_iter(self.app._editor.get_buffer(), 0)
        )
        self.app._on_line_down()
        self.assertEqual(self.app._editor.get_text(), "second\nfirst\nthird")

    def test_line_up_selection(self):
        """Line Up moves a multi-line selection block up."""
        self.app._editor.set_text("first\nsecond\nthird\nfourth")
        buf = self.app._editor.get_buffer()
        buf.select_range(_line_iter(buf, 1), _line_iter(buf, 3))
        self.app._on_line_up()
        self.assertEqual(self.app._editor.get_text(), "second\nthird\nfirst\nfourth")

    def test_line_down_selection(self):
        """Line Down moves a multi-line selection block down."""
        self.app._editor.set_text("first\nsecond\nthird\nfourth")
        buf = self.app._editor.get_buffer()
        buf.select_range(_line_iter(buf, 0), _line_iter(buf, 2))
        self.app._on_line_down()
        self.assertEqual(self.app._editor.get_text(), "third\nfirst\nsecond\nfourth")

    def test_line_up_boundary(self):
        """Line Up cannot move selection past the first line."""
        self.app._editor.set_text("first\nsecond")
        buf = self.app._editor.get_buffer()
        buf.select_range(_line_iter(buf, 0), _line_iter(buf, 1))
        self.app._on_line_up()
        self.assertEqual(self.app._editor.get_text(), "first\nsecond")

    def test_line_down_boundary(self):
        """Line Down cannot move selection past the last line."""
        self.app._editor.set_text("first\nsecond")
        buf = self.app._editor.get_buffer()
        buf.select_range(_line_iter(buf, 1), _line_iter(buf, 2))
        self.app._on_line_down()
        self.assertEqual(self.app._editor.get_text(), "first\nsecond")

    def test_add_indent_single(self):
        """Add Indent prefixes the current line with two spaces."""
        self.app._editor.set_text("text")
        self.app._on_add_indent()
        self.assertEqual(self.app._editor.get_text(), "  text")

    def test_remove_indent_single(self):
        """Remove Indent strips up to two leading spaces."""
        self.app._editor.set_text("    text")
        self.app._on_remove_indent()
        self.assertEqual(self.app._editor.get_text(), "  text")

    def test_add_indent_selection(self):
        """Add Indent indents all selected lines."""
        self.app._editor.set_text("first\nsecond\nthird")
        buf = self.app._editor.get_buffer()
        buf.select_range(_line_iter(buf, 0), _line_iter(buf, 3))
        self.app._on_add_indent()
        self.assertEqual(self.app._editor.get_text(), "  first\n  second\n  third")

    def test_remove_indent_selection(self):
        """Remove Indent strips spaces from all selected lines."""
        self.app._editor.set_text("  first\n    second\n third")
        buf = self.app._editor.get_buffer()
        buf.select_range(_line_iter(buf, 0), _line_iter(buf, 3))
        self.app._on_remove_indent()
        self.assertEqual(self.app._editor.get_text(), "first\n  second\nthird")

    def test_format_table_block(self):
        """The table block formatter pads columns and aligns the right border."""
        lines = ["| a | bbb |", "| :--- | :---: |", "| x | y |"]
        formatted = _format_table_block(lines)
        self.assertEqual(
            formatted,
            ["| a    | bbb   |", "| :--- | :---: |", "| x    | y     |"],
        )
        widths = {len(line) for line in formatted}
        self.assertEqual(widths, {len(formatted[0])})

    def test_zoom_in_out(self):
        """Zoom in increases the font size, zoom out restores it."""
        size = self.app.editor_font_size
        self.app._on_zoom_in()
        self.assertEqual(self.app.editor_font_size, size + 2)
        self.app._on_zoom_out()
        self.assertEqual(self.app.editor_font_size, size)

    def test_toggle_theme(self):
        """Theme toggle switches between light and dark modes."""
        start = load_theme()
        expected = "dark" if start == "light" else "light"
        self.app._on_toggle_theme()
        self.assertEqual(load_theme(), expected)

    def test_md_to_plain(self):
        """md_to_plain strips Markdown markup and keeps the text."""
        text = md_to_plain("# Title\n\nSome **bold** and [link](https://x.com).")
        self.assertIn("Title", text)
        self.assertIn("Some bold and [link](https://x.com).", text)

    def test_md_to_plain_table(self):
        """md_to_plain normalizes separator rows and keeps footer rows."""
        source = (
            "| Name | Qty | Price |\n"
            "| :--- | :---: | ---: |\n"
            "| A | 1 | 10.0 |\n"
            "| === | === | === |\n"
            "| Total | 1 | 10.0 |"
        )
        text = md_to_plain(source)
        self.assertIn("| ===   | === | ===   |", text)
        self.assertIn("| ---   | --- | ---   |", text)
        self.assertIn("| Total | 1   | 10.0  |", text)

    def test_md_to_plain_blockquote(self):
        """md_to_plain strips quote markers and keeps a blank line before them."""
        text = md_to_plain("Para\n> Quote one\n> Quote two\n\nAfter.")
        self.assertIn("Para\n    Quote one\n    Quote two", text)
        self.assertEqual(text.startswith("Quote"), False)

    def test_md_to_plain_lists_blank(self):
        """md_to_plain keeps list markers (DL becomes ``- ``) and separates."""
        text = md_to_plain("Para\n- a\n- b\n\n1. one\n2. two\n\nTerm\n: def")
        self.assertEqual(text, "Para\n- a\n- b\n\n1. one\n2. two\n\nTerm\n- def\n")

    def test_md_to_plain_toc_blank_after_heading(self):
        """md_to_plain removes TOC blocks, keeping underline heading style."""
        doc = (
            "# Title\n\n[TOC: Begin]: #\n\n## Table of Contents {#toc}\n\n"
            "- [A](#h2-1)\n\n[TOC: End]: #\n\nBody\n"
        )
        text = md_to_plain(doc)
        self.assertEqual(text, "Title\n=====\n\nBody\n")

    def test_md_to_plain_code_blank_after(self):
        """md_to_plain formats fenced code with 80-char rules and language tag."""
        text = md_to_plain("```python\nx = 1\n```\nAfter.")
        lines = text.splitlines()
        self.assertEqual(len(lines[0]), 80)
        self.assertTrue(lines[0].endswith(" python"))
        self.assertIn("x = 1", lines)
        self.assertEqual(lines[-2], "-" * 80)
        self.assertEqual(lines[-1], "After.")

    def test_md_to_plain_footnotes_adjacent(self):
        """md_to_plain formats footnote definitions and keeps paragraph spacing."""
        text = md_to_plain(
            "Text[^1][^2].\n\n[^1]: One.\n\n[^2]: Two.\n\nBody paragraph.\n"
        )
        self.assertEqual(
            text, "Text[1][2].\n\n[1]: One.\n\n[2]: Two.\n\nBody paragraph.\n"
        )

    def test_md_to_html_convert(self):
        """md_to_html produces HTML5 heading markup."""
        self.app._editor.set_text("# Hello")
        html = md_to_html(self.app._editor.get_text())
        self.assertIn("<h1", html)

    def test_md_to_html_page_layout(self):
        """md_to_html selects portrait or landscape print CSS."""
        portrait = md_to_html("# Hello")
        landscape = md_to_html("# Hello", page_layout="landscape")
        self.assertIn("<style>", portrait)
        self.assertNotIn('data-orientation="landscape"', portrait.splitlines()[1])
        self.assertIn('data-orientation="landscape"', landscape.splitlines()[1])

    def test_editor_text_roundtrip(self):
        """Editor text writes to a file and reads back unchanged."""
        tmp = Path(tempfile.mkdtemp()) / "doc.md"
        self.app._editor.set_text("hello world")
        tmp.write_text(self.app._editor.get_text(), encoding="utf-8")
        self.assertEqual(tmp.read_text(encoding="utf-8"), "hello world")

    def test_quick_view(self):
        """Quick view renders HTML5 output with embedded CSS."""
        self.app._editor.set_text("# Hello")
        with unittest.mock.patch(
            "mark_editor.viewer.QuickViewWindow",
            return_value=unittest.mock.MagicMock(),
        ) as mock_view:
            self.app._on_quick_view()
        html = (ensure_cache_dir() / "Temp.html").read_text(encoding="utf-8")
        self.assertIn("<h1", html)
        self.assertIn("<style>", html)
        self.assertEqual(
            mock_view.call_args.kwargs["html_path"], ensure_cache_dir() / "Temp.html"
        )


class TestTempFileCleanup(unittest.TestCase):
    """Verify targeted deletion of temporary ~*.md and ~*.html files."""

    def _make_dir(self) -> Path:
        """Create a temp directory with mixed tilde and plain files."""
        d = Path(tempfile.mkdtemp())
        (d / "~doc.md").write_text("x", encoding="utf-8")
        (d / "~doc.html").write_text("x", encoding="utf-8")
        (d / "~notes").write_text("x", encoding="utf-8")
        (d / "doc.md").write_text("x", encoding="utf-8")
        return d

    def test_cleanup_temp_md_only(self):
        """cleanup_temp_md removes ~*.md but keeps other files."""
        d = self._make_dir()
        cleanup_temp_md(d)
        self.assertFalse((d / "~doc.md").exists())
        self.assertTrue((d / "~doc.html").exists())
        self.assertTrue((d / "~notes").exists())
        self.assertTrue((d / "doc.md").exists())

    def test_cleanup_temp_html_only(self):
        """cleanup_temp_html removes ~*.html but keeps other files."""
        d = self._make_dir()
        cleanup_temp_html(d)
        self.assertFalse((d / "~doc.html").exists())
        self.assertTrue((d / "~doc.md").exists())
        self.assertTrue((d / "~notes").exists())

    def test_clear_pending_text(self):
        """clear_pending_text removes the cached unsaved-buffer file."""
        import mark_editor.helpers as mh

        directory = Path(tempfile.mkdtemp())
        pending = directory / "Temp.md"
        pending.write_text("old", encoding="utf-8")
        with unittest.mock.patch.object(mh, "CACHE_DIR", directory):
            clear_pending_text()
        self.assertFalse(pending.exists())

    def test_file_signature_tracks_changes(self):
        """_file_signature changes when a file is modified on disk."""
        path = Path(tempfile.mkdtemp()) / "doc.md"
        path.write_text("x", encoding="utf-8")
        before = _file_signature(path)
        path.write_text("changed contents", encoding="utf-8")
        self.assertNotEqual(_file_signature(path), before)


class TestTableOfContents(unittest.TestCase):
    """Verify TOC generation: IDs, links, placement, removal and regeneration."""

    DOC = "# My Title\n\n## First 2\n\nText.\n\n## Second 2\n\n### Deep 3\n\nMore.\n"

    def test_add_toc_headings_numbered_and_ids_added(self):
        """Level-2+ headings get per-level ordinal IDs; H1 keeps no ID."""
        out = add_toc(self.DOC)
        self.assertIn("## First 2 {#h2-1}", out)
        self.assertIn("## Second 2 {#h2-2}", out)
        self.assertIn("### Deep 3 {#h3-1}", out)
        self.assertNotIn("# My Title {#", out)

    def test_toc_placed_after_first_h1(self):
        """The TOC block sits right after the first Level 1 heading."""
        out = add_toc(self.DOC)
        self.assertLess(out.index("## Table of Contents"), out.index("## First 2"))
        self.assertTrue(out.startswith("# My Title\n\n[TOC: Begin]: #"))

    def test_toc_link_format_and_indent(self):
        """Links list headings in order; deeper levels are not indented."""
        out = add_toc(self.DOC)
        self.assertIn("- [First 2](#h2-1)", out)
        self.assertIn("- [Second 2](#h2-2)", out)
        self.assertIn("- [Deep 3](#h3-1)", out)

    def test_toc_hr_separator(self):
        """The TOC block ends with an *** rule followed by the document."""
        out = add_toc(self.DOC)
        self.assertIn("[TOC: End]: #\n\n***\n", out)

    def test_toc_without_h1_goes_to_start(self):
        """Without an H1 the TOC block is inserted at the document start."""
        out = add_toc("## A\n\n## B\n")
        self.assertTrue(
            out.startswith("[TOC: Begin]: #\n\n## Table of Contents {#toc}")
        )
        self.assertIn("## A {#h2-1}", out)
        self.assertIn("## B {#h2-2}", out)

    def test_toc_after_yaml_front_matter(self):
        """With no H1 and YAML front matter, the TOC follows the closing ---."""
        doc = "---\ntitle: X\n---\n\n## A\n"
        out = add_toc(doc)
        self.assertTrue(out.startswith("---\ntitle: X\n---\n\n[TOC: Begin]: #"))

    def test_existing_ids_reused(self):
        """An existing header ID is kept and reused in the TOC link."""
        out = add_toc(self.DOC)
        out2 = add_toc(out)
        self.assertEqual(out.count("## First 2 {#h2-1}"), 1)
        self.assertIn("- [First 2](#h2-1)", out2)

    def test_regenerate_renumbers_auto_ids(self):
        """Regenerate refreshes hX-Y ordinals even without deletions."""
        out = regenerate_toc(add_toc(self.DOC))
        self.assertIn("### Deep 3 {#h3-1}", out)
        self.assertIn("- [Second 2](#h2-2)", out)

    def test_remove_toc_keeps_ids(self):
        """Removing the TOC block keeps the heading IDs from earlier."""
        out = remove_toc(add_toc(self.DOC))
        self.assertNotIn("[TOC: Begin]", out)
        self.assertNotIn("## Table of Contents", out)
        self.assertIn("## First 2 {#h2-1}", out)

    def test_add_ids_only_skips_h1_and_toc(self):
        """IDs-only mode numbers level-2+ headings and ignores the TOC block."""
        full = add_toc(self.DOC)
        out = add_heading_ids(full)
        self.assertIn("## Table of Contents {#toc}", out)
        self.assertNotIn("# My Title {#", out)
        self.assertIn("## First 2 {#h2-1}", out)

    def test_code_fenced_headings_ignored(self):
        """Headings inside fenced code blocks get no ID and no TOC entry."""
        doc = "## Real\n\n```markdown\n## Fake\n```\n"
        out = add_toc(doc)
        self.assertIn("## Real {#h2-1}", out)
        self.assertNotIn("## Fake {#", out)
        self.assertIn("- [Real](#h2-1)", out)


class TestMarkdownConversion(unittest.TestCase):
    """Verify the Markdown converter is importable and functional."""

    def test_converter_importable(self):
        """get_converter returns a converter that emits HTML5 heading markup."""
        html = get_converter().convert("# Title")
        self.assertIn("<h1", html)


class TestPDFConversion(unittest.TestCase):
    """Verify the PDF export pipeline using the configured printer."""

    def setUp(self):
        """Create a source Markdown file and output path for each test."""
        self.directory = Path(tempfile.mkdtemp())
        self.source = self.directory / "report.md"
        self.source.write_text("# Hello", encoding="utf-8")
        self.output = self.directory / "report.pdf"
        self.html = self.directory / "report.html"

    def test_md_to_pdf_uses_configured_printer_and_removes_temp_html(self):
        """A temporary HTML file is printed by the configured printer, then removed."""
        observed = {}

        def fake_run(args, **kwargs):
            observed["args"] = args
            html_path = next(Path(a) for a in args if str(a).endswith(".html"))
            observed["html"] = html_path.read_text(encoding="utf-8")
            observed["exists"] = html_path.exists()
            return unittest.mock.MagicMock()

        with unittest.mock.patch(
            "mark_editor.pdf_printer.subprocess.run", side_effect=fake_run
        ) as run:
            md_to_pdf(
                "# Hello",
                str(self.output),
                source_file=self.source,
                page_layout="landscape",
                printer="cef-pdf-printer",
            )

        run.assert_called_once()
        args = observed["args"]
        self.assertEqual(args[0], "cef-pdf-printer")
        self.assertIn("--landscape", args)
        html_arg = next(Path(a) for a in args if str(a).endswith(".html"))
        self.assertEqual(html_arg, self.html)
        self.assertTrue(observed["exists"])
        self.assertIn("<h1", observed["html"])
        self.assertIn('data-orientation="landscape"', observed["html"])
        self.assertFalse(self.html.exists())

    def test_md_to_pdf_cleans_html_after_printer_failure(self):
        """A failed printer run still removes the temporary HTML file."""
        error = subprocess.CalledProcessError(
            1, "cef-pdf-printer", output="", stderr="print failed"
        )
        with (
            unittest.mock.patch(
                "mark_editor.pdf_printer.subprocess.run", side_effect=error
            ),
            self.assertRaisesRegex(RuntimeError, "print failed"),
        ):
            md_to_pdf(
                "# Hello",
                str(self.output),
                source_file=self.source,
                printer="cef-pdf-printer",
            )
        self.assertFalse(self.html.exists())

    def test_md_to_pdf_uses_fallback_temp_name(self):
        """A colliding HTML export is preserved; PDF uses ~~name.html instead."""
        self.html.write_text("user data", encoding="utf-8")
        fallback = self.directory / "~~report.html"
        observed = {}

        def fake_run(args, **kwargs):
            html_path = next(Path(a) for a in args if str(a).endswith(".html"))
            observed["path"] = html_path
            observed["exists"] = html_path.exists()
            return unittest.mock.MagicMock()

        with unittest.mock.patch(
            "mark_editor.pdf_printer.subprocess.run", side_effect=fake_run
        ):
            md_to_pdf(
                "# Hello",
                str(self.output),
                source_file=self.source,
                printer="cef-pdf-printer",
            )

        self.assertEqual(observed["path"], fallback)
        self.assertTrue(observed["exists"])
        self.assertFalse(fallback.exists())
        self.assertEqual(self.html.read_text(encoding="utf-8"), "user data")


class TestPDFPrinterConfig(_IsolatedConfigMixin, unittest.TestCase):
    """Verify PDF printer choice persistence and executable detection."""

    def test_first_choice_is_cef_pdf_printer(self):
        """CEF PDF Printer is listed first as the recommended backend."""
        self.assertEqual(PDF_PRINTER_CHOICES[0][0], "cef-pdf-printer")
        self.assertEqual(pdf_printer_title("cef-pdf-printer"), "CEF PDF Printer")

    def test_default_unset_and_roundtrip(self):
        """Printer+command are unset by default and persist in settings.json."""
        import mark_editor.helpers as mh

        self.assertIsNone(load_pdf_printer())
        self.assertIsNone(load_pdf_printer_command())
        mh.save_theme("dark")
        save_pdf_printer("cef-pdf-printer", "cef-pdf-printer")
        self.assertEqual(load_pdf_printer(), "cef-pdf-printer")
        self.assertEqual(load_pdf_printer_command(), "cef-pdf-printer")
        self.assertEqual(mh.load_theme(), "dark")
        data = mh._read_config()
        self.assertEqual(data["pdf_printer"], "cef-pdf-printer")
        self.assertEqual(data["pdf_printer_command"], "cef-pdf-printer")
        self.assertEqual(mh.SETTINGS_FILE.name, "settings.json")

    def test_invalid_value_is_ignored(self):
        """Unknown saved printer names do not break startup."""
        import mark_editor.helpers as mh

        mh.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        mh.SETTINGS_FILE.write_text(
            '{"pdf_printer": "not-a-printer"}', encoding="utf-8"
        )
        self.assertIsNone(load_pdf_printer())

    def test_find_pdf_printer_probes_name_variants(self):
        """Distribution-specific binary names are resolved via shutil.which."""
        with (
            unittest.mock.patch(
                "mark_editor.pdf_printer.shutil.which",
                side_effect=lambda name: (
                    "/usr/bin/google-chrome-stable"
                    if name == "google-chrome-stable"
                    else None
                ),
            ),
            unittest.mock.patch(
                "mark_editor.pdf_printer.Path.is_file", return_value=False
            ),
        ):
            self.assertEqual(find_pdf_printer("google-chrome"), "google-chrome-stable")
            self.assertIsNone(find_pdf_printer("chromium"))
            self.assertIsNone(find_pdf_printer("cef-pdf-printer"))

    def test_resolve_pdf_printer_errors(self):
        """Missing configuration and missing executables produce actionable hints."""
        with self.assertRaisesRegex(RuntimeError, "No PDF printer is configured"):
            resolve_pdf_printer()
        with (
            unittest.mock.patch(
                "mark_editor.pdf_printer.find_pdf_printer", return_value=None
            ),
            self.assertRaisesRegex(RuntimeError, "Chromium is not installed"),
        ):
            resolve_pdf_printer("chromium")



class TestUnsavedOpenGuard(_IsolatedConfigMixin, unittest.TestCase):
    """Unsaved-change prompts before replacing the current document."""

    def setUp(self):
        """Isolate config dirs, then instantiate the GTK4 app window."""
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("GtkSource", "5")

        super().setUp()
        try:
            from gi.repository import Adw

            self._app = Adw.Application(
                application_id=f"com.github.mark_editor.test.t{uuid.uuid4().hex}"
            )
            self._app.register()
            from mark_editor.window import MarkEditorWindow

            self.app = MarkEditorWindow(application=self._app)
            self.app.present()
        except Exception:
            self.skipTest("GTK4 display not available")

    def tearDown(self):
        """Close the window and restore config dirs."""
        if hasattr(self, "app"):
            with suppress(Exception):
                self.app.close()
        super().tearDown()

    def test_open_discard_save_cancel_and_external_open(self):
        """Open/%F honor Save/Discard/Cancel before replacing dirty content."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target.md"
            target.write_text("opened")
            existing = Path(tmp) / "existing.md"
            existing.write_text("old")

            def make_dialog(response):
                captured = {}

                class FakeDialog:
                    def set_message(self, value):
                        captured["message"] = value

                    def set_detail(self, value):
                        captured["detail"] = value

                    def set_buttons(self, value):
                        captured["buttons"] = value

                    def set_cancel_button(self, value):
                        captured["cancel"] = value

                    def set_default_button(self, value):
                        captured["default"] = value

                    def choose(self, parent, _cancellable, callback):
                        captured["parent"] = parent
                        callback(self, response)

                    def choose_finish(self, result):
                        return result

                return FakeDialog(), captured

            self.app._editor.set_text("dirty")
            self.app.is_modified = True
            dialog, captured = make_dialog(1)
            chooser = unittest.mock.MagicMock()
            with (
                unittest.mock.patch(
                    "mark_editor.window.Gtk.AlertDialog", return_value=dialog
                ),
                unittest.mock.patch(
                    "mark_editor.window.Gtk.FileDialog", return_value=chooser
                ),
            ):
                self.app._on_open()
            self.assertEqual(captured["message"], "Save changes?")
            self.assertEqual(captured["parent"], self.app)
            chooser.open.assert_called_once()

            self.app._editor.set_text("dirty2")
            self.app.is_modified = True
            dialog, _ = make_dialog(0)
            chooser = unittest.mock.MagicMock()
            with (
                unittest.mock.patch(
                    "mark_editor.window.Gtk.AlertDialog", return_value=dialog
                ),
                unittest.mock.patch(
                    "mark_editor.window.Gtk.FileDialog", return_value=chooser
                ),
            ):
                self.app._on_open()
            chooser.open.assert_not_called()

            self.app.load_file(existing)
            self.app._editor.set_text("changed")
            self.app.is_modified = True
            dialog, _ = make_dialog(2)
            with unittest.mock.patch(
                "mark_editor.window.Gtk.AlertDialog", return_value=dialog
            ):
                self.app.open_path(target)
            self.assertEqual(existing.read_text(encoding="utf-8"), "changed")
            self.assertEqual(self.app._editor.get_text(), "opened")
            self.assertEqual(self.app.current_file, target)

            self.app._editor.set_text("dirty3")
            self.app.is_modified = True
            dialog, _ = make_dialog(1)
            with unittest.mock.patch(
                "mark_editor.window.Gtk.AlertDialog", return_value=dialog
            ):
                self.app.open_path(existing)
            self.assertEqual(self.app.current_file, existing)
            self.assertEqual(self.app._editor.get_text(), "changed")

    def test_open_save_as_cancel_keeps_current_document(self):
        """Save from Open guard must not open target when Save As is canceled."""
        from gi.repository import GLib

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "target.md"
            target.write_text("opened")
            self.app._editor.set_text("unsaved draft")
            self.app.is_modified = True
            self.app.current_file = None

            class FakeDialog:
                def set_message(self, value):
                    pass

                def set_detail(self, value):
                    pass

                def set_buttons(self, value):
                    pass

                def set_cancel_button(self, value):
                    pass

                def set_default_button(self, value):
                    pass

                def choose(self, _parent, _cancellable, callback):
                    callback(self, 2)

                def choose_finish(self, result):
                    return result

            save_dialog = unittest.mock.MagicMock()
            save_dialog.save.side_effect = lambda _p, _c, cb: cb(save_dialog, None)
            save_dialog.save_finish.side_effect = GLib.Error()

            with (
                unittest.mock.patch(
                    "mark_editor.window.Gtk.AlertDialog", return_value=FakeDialog()
                ),
                unittest.mock.patch(
                    "mark_editor.window.Gtk.FileDialog", return_value=save_dialog
                ),
            ):
                self.app.open_path(target)

            self.assertEqual(self.app._editor.get_text(), "unsaved draft")
            self.assertIsNone(self.app.current_file)
            self.assertTrue(self.app.is_modified)


if __name__ == "__main__":
    unittest.main()

