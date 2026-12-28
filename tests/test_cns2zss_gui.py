import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cns2zss import convert_cns_to_zss
from cns2zss_gui import CNS2ZSSApp


class CNS2ZSSGuiTest(unittest.TestCase):
    def test_cancel_stops_batch_after_current_file(self):
        app = CNS2ZSSApp.__new__(CNS2ZSSApp)
        app.cancel_event = threading.Event()
        app.root = Mock()
        app.log = Mock()

        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / 'first.cns'
            second = Path(directory) / 'second.cns'
            first.write_text('first input', encoding='utf-8')
            second.write_text('second input', encoding='utf-8')

            def read_first_file(path):
                app.cancel_event.set()
                return 'input', 'utf-8'

            with patch(
                'cns2zss_gui.read_file_with_encoding',
                side_effect=read_first_file,
            ), patch(
                'cns2zss_gui.convert_cns_to_zss',
                return_value='converted output',
            ) as convert:
                app._convert_worker([str(first), str(second)])

            self.assertEqual(convert.call_count, 1)
            self.assertEqual(
                Path(str(first) + '.zss').read_text(encoding='utf-8'),
                'converted output',
            )
            self.assertFalse(Path(str(second) + '.zss').exists())

        callback_args = app.root.after.call_args.args
        self.assertEqual(callback_args[1], app._convert_done)
        self.assertEqual(callback_args[2:], (1, 0, 0, 2, True))

    def test_batch_summary_counts_converted_skipped_and_failed(self):
        app = CNS2ZSSApp.__new__(CNS2ZSSApp)
        app.cancel_event = threading.Event()
        app.root = Mock()
        app.log = Mock()

        with tempfile.TemporaryDirectory() as directory:
            paths = [
                str(Path(directory) / name)
                for name in ('converted.cns', 'skipped.cns', 'failed.cns')
            ]

            def read_input(path):
                return Path(path).stem, 'utf-8'

            def convert_input(content, keep_warnings=True, warnings=None):
                if content == 'skipped':
                    return '(NO_STATEDDEF)'
                if content == 'failed':
                    raise ValueError('invalid input')
                return 'converted output'

            with patch(
                'cns2zss_gui.read_file_with_encoding',
                side_effect=read_input,
            ), patch(
                'cns2zss_gui.convert_cns_to_zss',
                side_effect=convert_input,
            ):
                app._convert_worker(paths)

            self.assertTrue(Path(paths[0] + '.zss').exists())
            self.assertFalse(Path(paths[1] + '.zss').exists())
            self.assertFalse(Path(paths[2] + '.zss').exists())

        callback_args = app.root.after.call_args.args[2:]
        self.assertEqual(callback_args, (1, 1, 1, 3, False))

        app.conversion_active = True
        app.worker_thread = Mock()
        app.convert_sel_btn = Mock()
        app.convert_all_btn = Mock()
        app.cancel_btn = Mock()
        app.close_when_done = False
        app._convert_done(*callback_args)
        self.assertEqual(
            app.log.call_args.args[0],
            'Done. Converted: 1; skipped: 1; failed: 1 (of 3 file(s)).',
        )

    def test_close_waits_for_cancelled_batch_to_finish(self):
        app = CNS2ZSSApp.__new__(CNS2ZSSApp)
        app.cancel_event = threading.Event()
        app.conversion_active = True
        app.worker_thread = None
        app.close_when_done = False
        app.root = Mock()
        app.cancel_btn = Mock()

        with patch('cns2zss_gui.messagebox.askyesno', return_value=True):
            app.on_close()

        self.assertTrue(app.cancel_event.is_set())
        self.assertTrue(app.close_when_done)
        app.root.destroy.assert_not_called()

        app.log = Mock()
        app.worker_thread = Mock()
        app.convert_sel_btn = Mock()
        app.convert_all_btn = Mock()
        app._convert_done(0, 0, 0, 2, True)

        app.root.destroy.assert_called_once_with()

    def test_close_works_if_batch_ends_while_the_prompt_is_open(self):
        app = CNS2ZSSApp.__new__(CNS2ZSSApp)
        app.conversion_active = True
        app.close_when_done = False
        app.root = Mock()

        def finish_batch_then_answer_yes(*args, **kwargs):
            app.conversion_active = False
            return True

        with patch(
            'cns2zss_gui.messagebox.askyesno',
            side_effect=finish_batch_then_answer_yes
        ):
            app.on_close()

        app.root.destroy.assert_called_once_with()
        self.assertFalse(app.close_when_done)

    def test_worker_passes_keep_warnings_to_converter(self):
        app = CNS2ZSSApp.__new__(CNS2ZSSApp)
        app.cancel_event = threading.Event()
        app.root = Mock()
        app.log = Mock()

        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / 'input.cns')

            def convert_input(content, keep_warnings, warnings):
                warnings.append('State 1: something')
                return 'converted output'

            with patch(
                'cns2zss_gui.read_file_with_encoding',
                return_value=('input', 'utf-8'),
            ), patch(
                'cns2zss_gui.convert_cns_to_zss',
                side_effect=convert_input,
            ) as convert:
                app._convert_worker([path], False)

        self.assertEqual(convert.call_args.args[:2], ('input', False))
        app.log.assert_any_call('  WARNING: State 1: something', None)

    def test_log_merges_repeated_warnings_and_marks_manual_fixes(self):
        # Real converter output, so a change in its wording fails here
        warnings = []
        convert_cns_to_zss(
            '[Command]\n[Command]\n[Statedef 1]\n'
            '[State 1, A]\ntype = Null\ntrigger1 = var(1) := 1\n'
            '[State 1, B]\ntrigger1 = 1\n'
            '[State 1, C]\ntype = Null\n'
            '[State 1, D]\ntype = Null\ntrigger1 =\n',
            True,
            warnings,
        )
        app = CNS2ZSSApp.__new__(CNS2ZSSApp)
        app.log = Mock()

        app._log_warnings(warnings)

        rejects = 'the engine rejects this controller'
        self.assertEqual(app.log.call_args_list, [
            call('  6 warnings, 4 need manual fixing', 'manual_fix'),
            call('  WARNING: Removed [Command] section (x2)', None),
            call('  WARNING: State 1 [A]: assignment operator `:=` found. '
                 'Manual adjustment required. (input line 4, output line 11)',
                 'manual_fix'),
            call(f'  WARNING: State 1 [B]: no type; {rejects} '
                 '(input line 7, output line 19)', 'manual_fix'),
            call(f'  WARNING: State 1 [C]: no trigger1; {rejects} '
                 '(input line 9, output line 24)', 'manual_fix'),
            call(f'  WARNING: State 1 [D]: trigger1 is empty; {rejects} '
                 '(input line 11, output line 27)', 'manual_fix'),
        ])

    def test_convert_selected_uses_the_only_file_when_none_selected(self):
        app = CNS2ZSSApp.__new__(CNS2ZSSApp)
        app.conversion_active = False
        app.cancel_event = threading.Event()
        app.file_list = Mock()
        app.file_list.selection.return_value = ()
        app.file_list.get_children.return_value = ('only.cns',)
        app.incorrect_code = Mock()
        app.incorrect_code.get.return_value = 'Comment out'
        app.convert_sel_btn = Mock()
        app.convert_all_btn = Mock()
        app.cancel_btn = Mock()
        app.log = Mock()

        with patch('cns2zss_gui.threading.Thread') as thread, patch(
            'cns2zss_gui.messagebox.showwarning'
        ) as warning:
            app.convert_files(use_selection=True)

        warning.assert_not_called()
        self.assertEqual(thread.call_args.kwargs['args'], (['only.cns'], True))

    def test_file_buttons_need_a_selected_file(self):
        for selection, state in ((('a.cns',), 'normal'), ((), 'disabled')):
            with self.subTest(selection=selection):
                app = CNS2ZSSApp.__new__(CNS2ZSSApp)
                app.file_list = Mock()
                app.file_list.selection.return_value = selection
                app.remove_btn = Mock()
                app.open_folder_btn = Mock()

                app.update_file_buttons()

                app.remove_btn.config.assert_called_once_with(state=state)
                app.open_folder_btn.config.assert_called_once_with(state=state)

    def test_incorrect_code_dropdown_sets_keep_warnings(self):
        for choice, keep in (('Comment out', True), ('Remove', False)):
            with self.subTest(choice=choice):
                app = CNS2ZSSApp.__new__(CNS2ZSSApp)
                app.conversion_active = False
                app.cancel_event = threading.Event()
                app.file_list = Mock()
                app.file_list.get_children.return_value = ('missing.cns',)
                app.incorrect_code = Mock()
                app.incorrect_code.get.return_value = choice
                app.convert_sel_btn = Mock()
                app.convert_all_btn = Mock()
                app.cancel_btn = Mock()
                app.log = Mock()

                with patch('cns2zss_gui.threading.Thread') as thread:
                    app.convert_files(use_selection=False)

                self.assertEqual(
                    thread.call_args.kwargs['args'], (['missing.cns'], keep)
                )


if __name__ == '__main__':
    unittest.main()
