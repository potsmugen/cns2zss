import re
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cns2zss
from cns2zss import (
    convert_cns_to_zss,
    read_file_with_encoding,
    write_file_atomically,
)


FIXTURES = Path(__file__).parent / 'fixtures'
SCRIPT = Path(__file__).resolve().parents[1] / 'cns2zss.py'


def read_fixture(name):
    return (FIXTURES / name).read_text(encoding='utf-8')


def kept_states(source):
    """Yield (lines, parsed state) for every non-duplicate state, like the converter."""
    lines = source.splitlines()
    seen = set()
    index = 0

    while index < len(lines):
        match = cns2zss.STATEDEF_RE.match(
            cns2zss.strip_comment_for_parsing(lines[index])
        )

        if not match:
            index += 1
            continue

        end = cns2zss.find_state_end(lines, index)
        number = cns2zss.parse_state_number(match)

        if number not in seen:
            seen.add(number)
            block = lines[index:end]
            yield block, cns2zss.parse_state_block(block)

        index = end


class CNS2ZSSTest(unittest.TestCase):
    def test_comprehensive_fixture(self):
        source = (FIXTURES / 'comprehensive.cns').read_text(
            encoding='utf-8'
        )
        expected = (FIXTURES / 'comprehensive.zss').read_text(
            encoding='utf-8'
        )

        actual = convert_cns_to_zss(source)

        self.assertEqual(actual, expected)

    @staticmethod
    def without_line_numbers(warnings):
        return [re.sub(r' \(input line .*\)$', '', text) for text in warnings]

    def test_comprehensive_fixture_warnings(self):
        warnings = []
        convert_cns_to_zss(read_fixture('comprehensive.cns'), warnings=warnings)

        self.assertEqual(self.without_line_numbers(warnings), [
            'line outside a state ignored by the engine: '
            'author = Someone ; Stray line comment',
            'Removed [Data] section',
            'State 10 [ParentVarAdd]: duplicate parameter: value: 3',
            'State 10 [DuplicateParameter]: duplicate parameter: text: "second"',
            'State 10 [AssignmentInParameter]: assignment operator `:=` found. '
            'Manual adjustment required.',
            'State 20 [EmptyParameter]: empty parameter ignored by the engine: y',
            'State 20 [TwoVariables]: duplicate parameter: fv: 2',
            'State 20 [TwoVariables]: duplicate parameter: value: 6',
            'State 20 [SloppyLines]: trigger ignored by the engine '
            '(invalid trigger name): Time = 5',
            'State 20 [SloppyLines]: line ignored by the engine: z 5',
            'Duplicate state 20 removed',
            'State +1: attribute ignored by the engine in negative states: type: S',
            'Removed [Data] section',
            'State 200: duplicate attribute: type: A',
            'State 200 [Gap]: trigger ignored by the engine (invalid trigger name): C',
            'State 200 [Gap]: trigger0 ignored by the engine (invalid trigger name): D',
            'State 200 [Gap]: trigger3 ignored by the engine (no trigger2): B',
            'State 200 [Params]: duplicate parameter: type: VelSet',
            'State 200 [ShortCircuit]: assignment operator `:=` found. '
            'Manual adjustment required.',
            'State 200 [NoType]: no type; the engine rejects this controller',
            'State 200 [EmptyTrigger]: trigger1 is empty; '
            'the engine rejects this controller',
            'State 200 [NoTrigger1]: no trigger1; the engine rejects this controller',
            'State 200 [Unclosed]: unclosed [State] header; '
            'the engine ignores this controller',
            'State 200: invalid [State] header; '
            'the engine ignores the rest of this state',
            'State -2: attribute ignored by the engine in negative states: type: S',
            'State -2: attribute ignored by the engine in negative states: ctrl: 1',
            'Duplicate state Const(statejump) removed',
            'Duplicate state 200 removed',
            'Removed [Remap] section',
        ])

    # Invariants checked on every fixture, in both modes. These caught real
    # bugs on real characters (silently lost controllers and comments).

    def fixture_sources(self):
        for path in sorted(FIXTURES.glob('*.cns')):
            yield path.name, path.read_text(encoding='utf-8')

    def test_invariant_every_state_header_is_accounted_for(self):
        header = re.compile(r'^\s*\[\s*State(?=[\s,\]])', re.IGNORECASE)

        for name, source in self.fixture_sources():
            for block, state in kept_states(source):
                with self.subTest(fixture=name, state=state['no']):
                    headers = sum(
                        1 for line in block
                        if header.match(cns2zss.strip_comment_for_parsing(line))
                    )
                    in_tail = sum(
                        1 for line in state['ignored_tail']
                        if header.match(cns2zss.strip_comment_for_parsing(line))
                    )
                    self.assertEqual(headers, len(state['controllers']) + in_tail)

    def test_invariant_comments_in_states_are_kept(self):
        for name, source in self.fixture_sources():
            output = convert_cns_to_zss(source)

            for block, _ in kept_states(source):
                for line in block:
                    comment = cns2zss.split_code_and_comment(line)[1]

                    if comment and comment.strip():
                        with self.subTest(fixture=name, comment=comment):
                            self.assertIn(comment.strip(), output)

    def test_invariant_braces_balance(self):
        for name, source in self.fixture_sources():
            for keep in (True, False):
                with self.subTest(fixture=name, keep_warnings=keep):
                    depth = 0

                    for line in convert_cns_to_zss(source, keep).splitlines():
                        code = re.sub(r'"[^"]*"', '', line.split('#', 1)[0])
                        depth += code.count('{') - code.count('}')
                        self.assertGreaterEqual(depth, 0, line)

                    self.assertEqual(depth, 0)

    def test_invariant_removing_keeps_the_same_log(self):
        for name, source in self.fixture_sources():
            with self.subTest(fixture=name):
                kept, removed = [], []
                convert_cns_to_zss(source, True, kept)
                convert_cns_to_zss(source, False, removed)
                self.assertEqual(
                    self.without_line_numbers(kept),
                    self.without_line_numbers(removed),
                )

    def test_invariant_manual_fixes_have_correct_line_numbers(self):
        for name, source in self.fixture_sources():
            for keep in (True, False):
                warnings = []
                output = convert_cns_to_zss(source, keep, warnings)
                source_lines = cns2zss.split_lines(source)
                output_lines = output.split('\n')

                for warning in warnings:
                    if not cns2zss.needs_manual_fix(warning):
                        self.assertNotIn('(input line', warning)
                        continue

                    with self.subTest(fixture=name, keep=keep, warning=warning):
                        match = re.search(
                            r'\[(\w+)\]: (.{7}).* '
                            r'\(input line (\d+), output line (\d+)\)$',
                            warning,
                        )
                        label, text, in_line, out_line = match.groups()
                        header = source_lines[int(in_line) - 1]
                        self.assertTrue(header.startswith('[State '))
                        self.assertIn(label, header)
                        self.assertIn(
                            f'# WARNING: {text}', output_lines[int(out_line) - 1]
                        )

    def test_no_output_line_if_a_comment_looks_like_a_warning(self):
        warnings = []
        convert_cns_to_zss(
            '; WARNING: Manual adjustment required.\n'
            '[Statedef 1]\n[State 1, a]\ntype = Null\n'
            'trigger1 = var(1) := 1\n',
            warnings=warnings,
        )

        self.assertEqual(warnings, [
            'State 1 [a]: assignment operator `:=` found. '
            'Manual adjustment required. (input line 3)',
        ])

    def test_invariant_removing_only_keeps_manual_fixes(self):
        allowed = ('assignment operator `:=`', 'the engine rejects this controller')

        for name, source in self.fixture_sources():
            output = convert_cns_to_zss(source, keep_warnings=False)

            for line in output.splitlines():
                if '# WARNING' in line or '# Removed [' in line:
                    with self.subTest(fixture=name, line=line):
                        self.assertTrue(any(text in line for text in allowed))

    def test_cli_no_warnings_removes_code_but_prints_warnings(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input.cns'
            output = Path(directory) / 'output.zss'
            source.write_text(
                '[Data]\nlife = 1\n[Statedef 0]\n', encoding='utf-8'
            )

            result = subprocess.run(
                [sys.executable, str(SCRIPT), '--no-warnings', str(source), str(output)],
                capture_output=True,
                text=True,
                check=True,
            )

            self.assertIn('WARNING: Removed [Data] section', result.stdout)
            self.assertNotIn('Removed', output.read_text(encoding='utf-8'))

    def test_cli_missing_file_prints_a_short_error(self):
        with tempfile.TemporaryDirectory() as folder:
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(Path(folder) / 'missing.cns')],
                capture_output=True, text=True,
            )

        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stdout.startswith('Error: '))
        self.assertEqual(result.stderr, '')

    def test_no_statedef_returns_sentinel(self):
        source = '[Data]\nlife = 1000\n'

        self.assertEqual(
            convert_cns_to_zss(source),
            '(NO_STATEDDEF)',
        )

    def test_literal_plus_one_is_distinct_from_unsigned_one(self):
        source = (
            '[Statedef +1]\ntype = S\n'
            '[Statedef 1]\ntype = S\n'
            '[Statedef +1]\ntype = A\n'
        )

        output = convert_cns_to_zss(source)

        self.assertEqual(output.count('[StateDef +1]'), 1)
        self.assertEqual(output.count('[StateDef 1;'), 1)
        self.assertIn('# WARNING: Duplicate state +1 removed', output)

    def test_persistent_stripped_in_negative_and_plus_one_states(self):
        controller = (
            '[State x]\ntype = Null\ntrigger1 = 1\n'
            'persistent = 0 ; keep\n'
        )

        for number in ('-2', '-1', '+1'):
            with self.subTest(number=number):
                output = convert_cns_to_zss(
                    f'[Statedef {number}]\n' + controller
                )
                self.assertNotIn('persistent', output)
                self.assertNotIn('# keep', output)

        output = convert_cns_to_zss('[Statedef 0]\n' + controller)
        self.assertIn('persistent(0)', output)

    def test_always_true_trigger_kept_unless_all_triggers_are_one(self):
        header = '[Statedef 200]\n[State 200, End]\ntype = Null\n'

        output = convert_cns_to_zss(
            header + 'trigger1 = AnimTime = 0\ntrigger2 = 1\n'
        )
        self.assertIn('if AnimTime = 0\n|| 1 {', output)

        output = convert_cns_to_zss(
            header + 'triggerall = 1\ntrigger1 = 1\ntrigger2 = (1)\n'
        )
        self.assertNotIn('if', output)
        self.assertIn('\nNull{}\n', output)

    def test_always_true_dropped_from_and_groups(self):
        header = '[Statedef 200]\n[State 200, End]\ntype = Null\n'
        cases = {
            'trigger1 = 1\ntrigger1 = A\n': 'if A {',
            'triggerall = 1\ntrigger1 = X\n': 'if X {',
            'triggerall = X\ntrigger1 = 1\n': 'if X {',
            'trigger1 = A\ntrigger2 = 1\ntrigger2 = B\n': 'if A\n|| B {',
        }

        for triggers, expected in cases.items():
            with self.subTest(triggers=triggers):
                output = convert_cns_to_zss(header + triggers)
                self.assertIn(expected, output)
                self.assertNotIn('1\n&&', output)

    def test_controllers_with_identical_triggers_are_not_merged(self):
        source = (
            '[Statedef 200]\n'
            '[State 200, set]\ntype = VarSet\ntrigger1 = var(1) = 0\nvar(1) = 1\n'
            '[State 200, add]\ntype = VarAdd\ntrigger1 = var(1) = 0\nvar(2) = 1\n'
        )

        output = convert_cns_to_zss(source)

        self.assertEqual(output.count('if var(1) = 0 {'), 2)

    def test_triggers_after_gap_become_warnings(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'trigger1 = A\ntrigger3 = B\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('if A {', output)
        self.assertNotIn('|| B', output)
        self.assertIn(
            '# WARNING: trigger3 ignored by the engine (no trigger2): B',
            output,
        )

    def test_xor_is_wrapped_when_joined_with_and(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'trigger1 = A ^^ B\ntrigger1 = C\n'
        )

        self.assertIn('(A ^^ B)\n&& C', convert_cns_to_zss(source))

    def test_separate_paren_pairs_are_not_stripped(self):
        result = convert_cns_to_zss(
            '[Statedef 1]\n[State 1, A]\ntype = Null\n'
            'trigger1 = (Time % 4) = (0)\n'
            '[State 1, B]\ntype = Null\ntrigger1 = (A) || (B)\ntrigger1 = C\n'
        )

        self.assertIn('if (Time % 4) = (0) {', result)
        self.assertIn('if ((A) || (B))\n&& C {', result)

    def test_ignorehitpause_zero_is_kept_where_it_is_a_parameter(self):
        for name in ('Explod', 'ModifyExplod', 'AfterImage'):
            with self.subTest(type=name):
                result = convert_cns_to_zss(
                    f'[Statedef 1]\n[State 1, x]\ntype = {name}\n'
                    'trigger1 = A\nignorehitpause = 0\ntime = 1\n'
                )

                self.assertIn(
                    f'\nif A {{\n\t{name}{{ignorehitpause: 0; time: 1}}', result
                )

        result = convert_cns_to_zss(
            '[Statedef 1]\n[State 1, x]\ntype = VelSet\n'
            'trigger1 = A\nignorehitpause = 0\nx = 1\n'
        )
        self.assertNotIn('ignorehitpause', result)

    def test_persistent_and_ignorehitpause_are_read_like_the_engine(self):
        def convert(line, name='VelSet'):
            return convert_cns_to_zss(
                f'[Statedef 1]\n[State 1, x]\ntype = {name}\n'
                f'trigger1 = A\n{line}\nx = 1\n'
            )

        for line, expected in (
            ('persistent = 128', '\npersistent(128) if A {'),
            ('persistent = 129', '\nif A {'),
            ('persistent =', '\npersistent(0) if A {'),
            ('ignorehitpause = 1', '\nignorehitpause if A {'),
            ('ignorehitpause =', '\nif A {'),
        ):
            with self.subTest(line=line):
                self.assertIn(expected, convert(line))

        self.assertNotIn(
            'ignorehitpause', convert('ignorehitpause =', 'ModifyExplod')
        )

    def test_ellipsis_byte_is_not_a_line_break(self):
        source = (
            '[Statedef 1]\r\ntype = S ; standing\u2026 ctrl = 1\r\n'
            '[State 1, x]\r\ntype = VelSet\r\ntrigger1 = 1\r\n'
            'x = 1 ; slow\u2026 y = 2\r\n'
        ).encode('cp1252')

        with tempfile.TemporaryDirectory() as folder:
            # 0x81 isn't valid in cp1252, so the second file falls back to latin-1
            for name, data, char in (
                ('cp1252', source, '\u2026'),
                ('latin-1', b'; \x81 \r\n' + source, '\x85'),
            ):
                with self.subTest(encoding=name):
                    path = Path(folder) / 'test.cns'
                    path.write_bytes(data)
                    text, encoding = read_file_with_encoding(path)
                    result = convert_cns_to_zss(text)

                    self.assertEqual(encoding, name)
                    self.assertIn(f'type: S; # standing{char} ctrl = 1\n]', result)
                    self.assertIn(f'x: 1; # slow{char} y = 2\n}}', result)

    def test_empty_parameters_follow_the_engine(self):
        def convert(controller, line, keep_warnings=True, attribute=''):
            return convert_cns_to_zss(
                f'[Statedef 1]\n{attribute}\n[State 1, x]\ntype = {controller}\n'
                f'trigger1 = 1\n{line}\n', keep_warnings
            )

        self.assertIn(
            '# WARNING: empty parameter ignored by the engine: y\nVelSet{x: 2}',
            convert('VelSet', 'x = 2\ny ='),
        )
        self.assertNotIn('WARNING', convert('VelSet', 'x = 2\ny =', False))
        self.assertIn('HitDef{guardflag: }', convert('HitDef', 'guardflag ='))
        self.assertIn('NotHitBy{value: }', convert('NotHitBy', 'value ='))

        # CNS doesn't load with these either, so they are left as they are
        self.assertIn('Explod{postype: }', convert('Explod', 'postype ='))
        self.assertIn('varSet{v: 1; value: }', convert('VarSet', 'var(1) ='))

        result = convert('VelSet', 'x = 1', attribute='ctrl =\nsprpriority = 1')
        self.assertIn('[StateDef 1;\n\tsprpriority: 1;\n]', result)
        self.assertIn('empty attribute ignored by the engine: ctrl', result)

    def test_attributes_are_removed_from_negative_and_plus_one_states(self):
        for number in ('-2', '+1'):
            with self.subTest(number=number):
                source = f'[Statedef {number}]\ntype = S\nctrl =\n'
                result = convert_cns_to_zss(source)

                self.assertIn(f'[StateDef {number}]\n', result)
                self.assertIn('in negative states: type: S\n', result)
                self.assertNotIn('WARNING', convert_cns_to_zss(source, False))

        self.assertIn('\ttype: S;', convert_cns_to_zss('[Statedef 1]\ntype = S\n'))

    def test_only_the_first_variable_of_a_varset_is_kept(self):
        for second in ('var(2) = 6', 'fvar(2) = 6', 'sysvar(2) = 6'):
            with self.subTest(second=second):
                result = convert_cns_to_zss(
                    '[Statedef 1]\n[State 1, x]\ntype = VarSet\n'
                    f'trigger1 = 1\nvar(1) = 5\n{second}\n', False
                )

                self.assertIn('varSet{v: 1; value: 5}', result)

    def test_stray_lines_before_the_first_section_are_not_copied(self):
        source = '; Banner\nauthor = Someone ; me\n\n[Statedef 1]\n'

        self.assertTrue(convert_cns_to_zss(source).startswith(
            '# Banner\n'
            '# WARNING: line outside a state ignored by the engine: '
            'author = Someone ; me\n'
        ))
        self.assertNotIn('author', convert_cns_to_zss(source, False))
        self.assertIn('# Banner\n', convert_cns_to_zss(source, False))

    def test_sloppy_lines_are_read_like_the_engine(self):
        def convert(line, attribute=''):
            return convert_cns_to_zss(
                f'[Statedef 1]\n{attribute}\n[State 1, x]\ntype = VelSet\n{line}\n'
            )

        self.assertIn('VelSet{x: 3}', convert('trigger1 = 1\nx y = 3'))
        self.assertIn('if 5 {', convert('trigger1 Time = 5'))
        self.assertIn('{v: 1; value: 3}', convert('trigger1 = 1\nvar(1) y = 3'))
        self.assertIn('if Time = 5 {', convert('trigger1 = Time = 5'))

        for line in ('x 5', 'foo-bar = 3'):
            with self.subTest(line=line):
                self.assertIn(
                    f'# WARNING: line ignored by the engine: {line}\n',
                    convert(f'trigger1 = 1\n{line}'),
                )

        result = convert('trigger1 = 1', attribute='type S ; note\nctrl x = 1')
        self.assertIn('[StateDef 1;\n\tctrl: 1;\n]', result)
        self.assertIn('#note\n# WARNING: line ignored by the engine: type S\n', result)

    def test_map_assignment_becomes_map_and_value(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = MapSet\n'
            'trigger1 = A\nmap(foo) = 5\n'
        )

        self.assertIn('MapSet{map: "foo"; value: 5}', convert_cns_to_zss(source))

    def test_first_type_wins_like_the_engine(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'type = ChangeState\ntrigger1 = A\nvalue = 0\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('Null{', output)
        self.assertIn('# WARNING: duplicate parameter: type: ChangeState', output)

    def test_spaces_in_string_literals_are_kept(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'trigger1 = command = "a (b)" && var (1)\n'
        )

        self.assertIn(
            'if command = "a (b)" && var(1) {',
            convert_cns_to_zss(source),
        )

    def test_missing_trigger1_is_warned(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'triggerall = A\n'
        )

        self.assertIn(
            '# WARNING: no trigger1; the engine rejects this controller',
            convert_cns_to_zss(source),
        )

    def test_statedef_with_label_or_constant_is_kept(self):
        source = (
            '[Statedef 200, Punch]\ntype = S\n'
            '[Statedef const(StateJump)]\ntype = A\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('# State 200, Punch', output)
        self.assertIn('[StateDef 200;', output)
        self.assertIn('[StateDef const(StateJump);', output)
        self.assertNotIn('Removed', output)

    def test_header_and_trigger_comments_are_kept(self):
        source = (
            '[Statedef 200] ; Punch state\n'
            '[State 200, x] ; header note\n'
            'type = Null\n'
            'trigger1 = A ; only when A\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('#Punch state', output)
        self.assertIn('# header note', output)
        self.assertIn('# trigger1: only when A', output)

    def test_invalid_trigger_names_become_warnings(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'trigger1 = A\ntrigger = B\ntrigger0 = C\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('if A {', output)
        self.assertIn(
            '# WARNING: trigger ignored by the engine (invalid trigger name): B',
            output,
        )
        self.assertIn(
            '# WARNING: trigger0 ignored by the engine (invalid trigger name): C',
            output,
        )

    def test_first_statedef_attribute_wins_like_the_engine(self):
        output = convert_cns_to_zss('[Statedef 200]\ntype = S\ntype = A\n')

        self.assertIn('\ttype: S;', output)
        self.assertNotIn('type: A;', output)
        self.assertIn('# WARNING: duplicate attribute: type: A', output)

    def test_controller_without_type_is_kept_as_comments(self):
        source = (
            '[Statedef 200]\n[State 200, x] ; important\n'
            'trigger1 = A\nvalue = 1\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('# WARNING: no type; the engine rejects this controller', output)
        self.assertIn('# [State 200, x] ; important', output)
        self.assertIn('# value = 1', output)
        self.assertNotIn('if A', output)

    def test_nested_condition_continuation_is_indented(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'triggerall = Ctrl\ntrigger1 = A\ntrigger2 = B\n'
        )

        self.assertIn(
            'if Ctrl {\n\tif A\n\t|| B {\n\t\tNull{}',
            convert_cns_to_zss(source),
        )

    def test_persistent_goes_on_inner_if_with_triggerall(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\n'
            'triggerall = Ctrl\ntrigger1 = A\npersistent = 0\nignorehitpause = 1\n'
        )

        self.assertIn(
            'ignorehitpause if Ctrl {\n\tpersistent(0) if A {',
            convert_cns_to_zss(source),
        )

    def test_comments_after_removed_section_are_kept(self):
        source = (
            '[Data]\nlife = 1000\n\n'
            ';===== States =====\n; Standing\n'
            '[Statedef 0]\ntype = S\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('#===== States =====\n# Standing', output)

    def test_empty_trigger_is_kept_as_comments(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = Null\ntrigger1 =\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn(
            '# WARNING: trigger1 is empty; the engine rejects this controller',
            output,
        )
        self.assertIn('# trigger1 =', output)
        self.assertNotIn('if ', output)

    def test_duplicate_state_removal_stops_at_the_state(self):
        source = (
            '[Statedef 1]\n[Statedef 1]\ntype = S\n\n'
            '; next section\n[Data]\nlife = 1\n[Statedef 2]\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('# WARNING: Duplicate state 1 removed', output)
        self.assertIn('# next section', output)
        self.assertIn('# Removed [Data] section', output)

    def test_duplicate_const_states_ignore_case(self):
        output = convert_cns_to_zss(
            '[Statedef const(StateJump)]\ntype = A\n'
            '[Statedef Const( statejump )]\ntype = S\n'
            '[Statedef const(StateLand)]\ntype = S\n'
        )

        self.assertIn('[StateDef const(StateJump);', output)
        self.assertIn(
            '# WARNING: Duplicate state Const(statejump) removed', output
        )
        self.assertNotIn('[StateDef Const(statejump)', output)
        self.assertIn('[StateDef const(StateLand);', output)

    def test_invalid_state_header_ends_the_state(self):
        source = (
            '[Statedef 200]\n'
            '[State 200, a]\ntype = Null\ntrigger1 = A\n'
            '[State]\ntype = PosAdd\ntrigger1 = B\n'
            '[State 200, c]\ntype = Null\ntrigger1 = C\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('if A {', output)
        self.assertIn(
            '# WARNING: invalid [State] header; '
            'the engine ignores the rest of this state',
            output,
        )
        self.assertIn('# [State 200, c]', output)
        self.assertNotIn('if B', output)
        self.assertNotIn('if C', output)

    def test_no_warnings_drops_ignored_code_but_keeps_assignments(self):
        source = (
            '[Data]\nlife = 1\n'
            '[Statedef 200]\ntype = S\ntype = A\n'
            '[State 200, a]\ntype = Null\ntrigger1 = A\ntrigger3 = B\n'
            'x = 1\nx = 2\n'
            '[State 200, b]\ntrigger1 = C\n'
            '[State 200, c]\ntype = Null\ntrigger1 = D\nx = var(0) := 1\n'
            '[State]\ntype = Null\ntrigger1 = E\n'
            '[Statedef 200]\n'
        )

        output = convert_cns_to_zss(source, keep_warnings=False)

        self.assertNotIn('Removed', output)
        self.assertNotIn('# WARNING: duplicate', output)
        self.assertNotIn('ignored by the engine', output)
        self.assertNotIn('invalid [State] header', output)
        self.assertNotIn('Duplicate state', output)
        self.assertIn('assignment operator `:=`', output)

    def test_no_warnings_keeps_load_errors(self):
        source = (
            '[Statedef 200]\n[State 200, a]\ntrigger1 = A\n'
            '[State 200, b]\ntype = Null\ntriggerall = B\n'
        )

        output = convert_cns_to_zss(source, keep_warnings=False)

        self.assertIn('# WARNING: no type; the engine rejects this controller', output)
        self.assertIn('# WARNING: no trigger1; the engine rejects this controller', output)

    def test_comments_between_parameters_stay_in_place(self):
        source = (
            '[Statedef 200]\n[State 200, x]\ntype = PosAdd\n'
            'trigger1 = A\nx = 1\n;y = 2\nz = 3\n'
        )

        self.assertIn(
            '\t\tx: 1;\n\t\t#y = 2\n\t\tz: 3;',
            convert_cns_to_zss(source),
        )

    def test_comments_on_duplicate_lines_are_kept(self):
        for first, second in (
            ('x = 1', 'x = 2'),
            ('type = PosAdd', 'type = VelSet'),
            ('persistent = 0', 'persistent = 2'),
            ('map(a) = 1', 'map(b) = 2'),
        ):
            source = (
                '[Statedef 200]\n[State 200, a]\ntrigger1 = A\n'
                f'{first} ; one\n{second} ; two\n'
                + ('' if 'type' in first else 'type = Null\n')
            )

            for keep in (True, False):
                with self.subTest(second=second, keep=keep):
                    output = convert_cns_to_zss(source, keep)
                    self.assertEqual(output.count('# one'), 1)
                    self.assertEqual(output.count('# two'), 1)

    def test_warnings_are_collected_even_when_removed(self):
        source = (
            '[Data]\nlife = 1\n'
            '[Statedef 200]\n[State 200, a]\ntype = Null\n'
            'trigger1 = A\ntrigger3 = B\n'
        )
        warnings = []

        output = convert_cns_to_zss(source, keep_warnings=False, warnings=warnings)

        self.assertNotIn('WARNING', output)
        self.assertEqual(warnings, [
            'Removed [Data] section',
            'State 200 [a]: trigger3 ignored by the engine (no trigger2): B',
        ])

    def test_blank_line_decides_where_trailing_comments_go(self):
        source = (
            '[Statedef 200]\n'
            '[State 200, a]\ntype = PosAdd\ntrigger1 = A\nx = 1\n;y = 2\n\n'
            '; Now jump\n'
            '[State 200, b]\ntype = Null\ntrigger1 = B\n; end of b\n\n'
            '; Next state\n[Statedef 210]\n'
        )

        output = convert_cns_to_zss(source)

        self.assertIn('\t\tx: 1;\n\t\t#y = 2\n\t}', output)
        self.assertIn('# Now jump\n# b\nif B {\n\tNull{}\n\t# end of b\n}', output)
        self.assertIn('# Next state\n\n#=====', output)

    def test_unclosed_state_header_is_ignored_with_warning(self):
        source = (
            '[Statedef 200]\n'
            '[State 200, a\ntype = Null\ntrigger1 = A\n\n'
            '[State 200, b]\ntype = Null\ntrigger1 = B\n'
        )
        warnings = []

        output = convert_cns_to_zss(source, warnings=warnings)

        self.assertIn(
            '# WARNING: unclosed [State] header; the engine ignores this controller\n'
            '# [State 200, a\n# type = Null',
            output,
        )
        self.assertNotIn('if A', output)
        self.assertIn('if B {', output)
        self.assertEqual(len(warnings), 1)
        self.assertNotIn(
            'unclosed', convert_cns_to_zss(source, keep_warnings=False)
        )

    def test_other_plus_prefixed_statedef_numbers_are_not_accepted(self):
        for number in ('+0', '+2', '+01'):
            with self.subTest(number=number):
                source = f'[Statedef {number}]\ntype = S\n'
                self.assertEqual(
                    convert_cns_to_zss(source),
                    '(NO_STATEDDEF)',
                )

    def test_atomic_write_leaves_existing_file_on_replace_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'output.zss'
            path.write_text('original', encoding='utf-8')

            with (
                patch(
                    'cns2zss.os.replace',
                    side_effect=OSError('replace failed'),
                ),
                self.assertRaisesRegex(OSError, 'replace failed'),
            ):
                write_file_atomically(path, 'replacement')

            self.assertEqual(path.read_text(encoding='utf-8'), 'original')
            self.assertEqual(list(Path(directory).glob('.cns2zss-*.tmp')), [])

    def test_read_file_with_encoding_handles_utf8_bom(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'bom.cns'
            path.write_bytes('\ufeff[Statedef 0]'.encode('utf-8'))

            content, encoding = read_file_with_encoding(path)

        self.assertEqual(content, '[Statedef 0]')
        self.assertEqual(encoding, 'utf-8-sig')

    def test_read_file_with_encoding_handles_shift_jis(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'shift_jis.cns'
            path.write_bytes('日本語'.encode('shift_jis'))

            content, encoding = read_file_with_encoding(path)

        self.assertEqual(content, '日本語')
        self.assertEqual(encoding, 'shift_jis')


if __name__ == '__main__':
    unittest.main()
