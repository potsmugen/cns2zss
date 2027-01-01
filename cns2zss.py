#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CNS to ZSS Converter

Converts Mugen CNS character state files to Ikemen GO ZSS format.
"""

import os
import re
import stat
import sys
import tempfile
from collections import defaultdict


# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------
# If a controller has more parameters than this, output is split into multiple lines
MAX_PARAMS_ON_LINE = 3

# If one‑line controller body exceeds this length, split into multiple lines
MAX_ONE_LINE_LEN = 100

# Ending of the `:=` warnings, the only ones the user has to fix by hand
MANUAL_FIX_ENDING = 'Manual adjustment required.'

# Like Ikemen, only the first token counts: `[Statedef 200, Punch]` is state 200.
STATEDEF_RE = re.compile(
    r'^\s*\[\s*Statedef\s+'
    r'(\+1|-?\d+|const\s*\(\s*[^)]*?\s*\))'
    r'(?=[\s,\]])[\s,]*([^\]]*?)\s*\]',
    re.IGNORECASE,
)

# Empty values here are valid and mean "none", in CNS and ZSS alike
EMPTY_IS_VALID = {
    'attr', 'hitflag', 'guardflag', 'guardflag.not', 'edge',
    'reversal.attr', 'reversal.guardflag', 'reversal.guardflag.not',
}

# The engine refuses to load the character when one of these is empty
EMPTY_IS_REJECTED = {
    'affectteam', 'air.animtype', 'air.type', 'anim', 'animtype',
    'fall.animtype', 'ground.type', 'guard.sparkno', 'guardsound',
    'helpertype', 'hitsound', 'movetype', 'p2clsncheck', 'p2clsnrequire',
    'physics', 'postype', 'projanim', 'projcancelanim', 'projhitanim',
    'projremanim', 'snd', 'space', 'sparkno', 'spr', 'statetype',
}

# StateDef attributes the engine skips when empty; the others don't load
EMPTY_ATTRIBUTE_IS_IGNORED = {
    'ctrl', 'facep2', 'poweradd', 'sprpriority', 'velset',
}


def parse_state_number(statedef_match):
    number = statedef_match.group(1)

    if number == '+1':
        return number

    if number.lower().startswith('const'):
        return re.sub(r'\s+', '', number)

    return int(number)


# ----------------------------------------------------------------------
# Utility functions
# ----------------------------------------------------------------------

def map_enum_value(param_name: str, value: str) -> str:
    """Convert deprecated CNS enum values to ZSS style."""
    if not value:
        return value

    name = param_name.lower()
    stripped = value.strip()

    if not stripped:
        return stripped

    if 'animtype' in name:
        mapping = {
            'l': 'Light',
            'm': 'Medium',
            'h': 'Hard',
            'b': 'Back',
            'u': 'Up',
            'd': 'Diagup',
        }

        if stripped[0].lower() in mapping:
            return mapping[stripped[0].lower()]

        if stripped.lower() in {
            'light', 'medium', 'hard', 'back', 'up', 'diagup'
        }:
            return stripped.capitalize()

    if name in ('ground.type', 'air.type'):
        mapping = {
            'h': 'High',
            'l': 'Low',
            't': 'Trip',
            'n': 'None',
        }

        if stripped[0].lower() in mapping:
            return mapping[stripped[0].lower()]

        if stripped.lower() in {'high', 'low', 'trip', 'none'}:
            return stripped.capitalize()

    return value


def split_lines(text: str) -> list[str]:
    """Split on real line breaks only; splitlines() also breaks on `…` in some files."""
    return re.split(r'\r\n|\r|\n', text)


def split_code_and_comment(line: str) -> tuple[str, str | None]:
    """Split a line into code and comment."""
    if ';' not in line:
        return line.rstrip(), None

    code, comment = line.split(';', 1)
    return code.rstrip(), comment.rstrip()


def strip_comment_for_parsing(line: str) -> str:
    """Return stripped code without its comment."""
    return split_code_and_comment(line)[0].strip()


def get_comment_for_line(line: str) -> str | None:
    """Return a CNS comment converted to a ZSS comment."""
    comment = split_code_and_comment(line)[1]

    if comment is not None and comment.strip():
        return '#' + comment

    return None


def clean_condition(condition: str) -> str:
    """Remove redundant outer parentheses from a condition."""
    condition = strip_outer_parens(condition)

    # Tidy `word (` to `word(`, but never inside string literals.
    parts = re.split(r'("[^"]*")', condition)

    return ''.join(
        part if index % 2 else re.sub(r'(\w+)\s+\(', r'\1(', part)
        for index, part in enumerate(parts)
    )


def is_always_true(condition: str) -> bool:
    """Return whether the condition is literally 1 (optionally in parentheses)."""
    condition = condition.strip()

    if condition.startswith('(') and condition.endswith(')'):
        condition = condition[1:-1].strip()

    return condition == '1'


def read_flag_number(value: str) -> int:
    """Read persistent/ignorehitpause like the engine: leading number, else 0."""
    match = re.match(r'[+-]?\d+', value)
    return int(match.group()) if match else 0


def parse_varset_assignment(line: str) -> tuple[str, str, str] | None:
    """Parse var(), fvar(), sysvar(), or sysfvar() assignment syntax."""
    match = re.match(
        r'(var|fvar|sysvar|sysfvar)'
        r'\s*\(\s*(.*?)\s*\)\s*=\s*(.*)',
        line,
        re.IGNORECASE,
    )

    if not match:
        return None

    return (
        match.group(1).lower(),
        match.group(2).strip(),
        match.group(3).strip(),
    )


def parse_map_assignment(line: str) -> tuple[str, str] | None:
    """Parse map(name) = value into a quoted map name and value."""
    match = re.match(r'map\s*\(\s*(.*?)\s*\)\s*=\s*(.*)', line, re.IGNORECASE)

    if not match:
        return None

    return '"' + match.group(1).strip('"') + '"', match.group(2).strip()


def drop_text_before_equals(line: str) -> str:
    """Like the engine, use only the first word before `=`: `x y = 3` is `x = 3`."""
    return re.sub(
        r'^([\w.]+|(?:var|fvar|sysvar|sysfvar|map)\s*\([^()]*\))\s+[^=(:]+=',
        r'\1 =',
        line,
        flags=re.IGNORECASE,
    )


def is_controller_header(line: str) -> bool:
    """Return whether a line is a [State ...] controller header."""
    return bool(re.match(
        r'^\s*\[\s*State(?:\s|,|\])',
        line,
        re.IGNORECASE,
    ))


def has_assignment(lines) -> bool:
    """Return whether any line's code uses `:=`, which needs manual adjustment."""
    return any(':=' in split_code_and_comment(line)[0] for line in lines)


def split_trailing_comments(lines):
    """Split lines into (own, following) at the trailing comment block.

    Comments right after the last code line belong to it; from the first
    blank line on, trailing comments belong to whatever follows.
    """
    end = len(lines)

    while end > 0 and is_comment_or_blank(lines[end - 1]):
        end -= 1

    while end < len(lines) and lines[end].strip():
        end += 1

    return lines[:end], lines[end:]


def is_comment_or_blank(line: str) -> bool:
    """Return whether a line is blank or a standalone comment."""
    return (
        not line.strip()
        or line.lstrip().startswith(';')
    )


# ----------------------------------------------------------------------
# Parsing
# ----------------------------------------------------------------------

def remove_empty_parameters(controller):
    """Drop empty parameters the engine skips in CNS; ZSS won't load with them."""
    params = controller['params']
    controller_type = (controller['type'] or '').lower()

    for key in [key for key, value in params.items() if not value]:
        if key in EMPTY_IS_VALID or (
            controller_type in ('hitby', 'nothitby') and key in ('value', 'value2')
        ):
            continue

        sets_variable = any(name in params for name in ('v', 'fv', 'sysv', 'sysfv'))

        # Left as they are, so ZSS reports the same error as CNS
        if key in EMPTY_IS_REJECTED or (key == 'value' and sets_variable):
            continue

        del params[key]
        controller['trigger_warnings'].append(
            f'# WARNING: empty parameter ignored by the engine: {key}'
        )

        comment = controller['param_comments'].pop(key, None)
        controller['pure_comments'].extend(
            ([comment] if comment else [])
            + controller['comments_after'].pop(key, [])
        )


def parse_state_block(lines, first_line=1):
    """Parse one complete Statedef block.

    first_line is the block's line number in the input, for warnings.
    """
    state = {
        'no': None,
        'attributes': {},
        'attr_comments': {},
        'controllers': [],
        'pure_comments': [],
        'ignored_tail': [],
        'attr_warnings': [],
    }

    current_controller = None
    carried = []  # comments before a header, separated by a blank line
    index = 0

    while index < len(lines):
        raw_line = lines[index]
        code, comment = split_code_and_comment(raw_line)

        if not code.strip():
            if comment and comment.strip():
                state['pure_comments'].append('#' + comment.strip())

            index += 1
            continue

        stripped = code.strip()

        statedef_match = STATEDEF_RE.match(stripped)
        if statedef_match:
            state['no'] = parse_state_number(statedef_match)
            state['label'] = statedef_match.group(2)

            if comment and comment.strip():
                state['pure_comments'].append('#' + comment.strip())

            index += 1
            continue

        # The engine needs exactly `[State ` (e.g. not `[State]` or `[State,x]`);
        # any other header ends the state, so the rest is never read.
        if is_controller_header(stripped) and stripped.lower()[1:7] != 'state ':
            if current_controller:
                state['controllers'].append(current_controller)
                current_controller = None

            state['ignored_tail'] = carried + lines[index:]
            break

        # An unclosed header (`[State -2, x`) is still parsed, then flagged.
        controller_match = re.match(
            r'\[\s*State\s+(.*?)(?:\]|$)',
            stripped,
            re.IGNORECASE,
        )

        if controller_match:
            if current_controller:
                state['controllers'].append(current_controller)

            header = controller_match.group(1).strip()

            if ',' in header:
                label, controller_comment = header.split(',', 1)
                controller_comment = controller_comment.strip()
            else:
                label = header
                controller_comment = label or None

            controller_lines = []
            header_line = first_line + index
            index += 1

            while index < len(lines):
                next_line = lines[index]
                next_code, _ = split_code_and_comment(next_line)

                if next_code and next_code.strip().startswith('['):
                    break

                controller_lines.append(next_line)
                index += 1

            header_comments = [
                get_comment_for_line(line).strip()
                for line in carried
                if get_comment_for_line(line)
            ]
            raw_block = [line for line in carried if line.strip()] + [raw_line]
            carried = []

            if index < len(lines):
                controller_lines, carried = split_trailing_comments(controller_lines)

            raw_block += controller_lines

            current_controller = {
                'type': None,
                'triggeralls': [],
                'triggers': defaultdict(list),
                'params': {},
                'param_comments': {},
                'comments_after': {},
                'comments_end': [],
                'special_comments': {},
                'duplicates': [],
                'trigger_warnings': [],
                'load_errors': [],
                'persistent': None,
                'ignorehitpause': None,
                'comment': controller_comment,
                'line': header_line,
                'comments_before': header_comments,
                'unclosed': not stripped.endswith(']'),
                'pure_comments': (
                    ['#' + comment.rstrip()] if comment and comment.strip() else []
                ),
                'raw_block': raw_block,
            }

            seen_params = set()
            pending_comments = []

            for controller_line in controller_lines:
                clean_line = strip_comment_for_parsing(controller_line)
                line_comment = get_comment_for_line(controller_line)

                if not clean_line:
                    if line_comment:
                        pending_comments.append(line_comment.strip())
                    continue

                clean_line = drop_text_before_equals(clean_line)

                # Comments between two parameters stay there; others go on top.
                if pending_comments:
                    params = current_controller['params']
                    is_parameter = not re.match(
                        r'(trigger\w*|type|persistent|ignorehitpause)\s*=',
                        clean_line,
                        re.IGNORECASE,
                    )

                    if params and is_parameter:
                        current_controller['comments_after'].setdefault(
                            list(params)[-1], []
                        ).extend(pending_comments)
                    else:
                        current_controller['pure_comments'].extend(pending_comments)

                    pending_comments = []

                trigger_match = re.match(
                    r'(trigger\w*)\s*=\s*(.*)',
                    clean_line,
                    re.IGNORECASE,
                )

                if trigger_match:
                    key = trigger_match.group(1).lower()
                    condition = trigger_match.group(2).strip()

                    # The engine rejects the controller: "trigger1 cannot be empty".
                    if not condition and not current_controller.get('rejected'):
                        current_controller['rejected'] = f'{key} is empty'

                    if key == 'triggerall':
                        current_controller['triggeralls'].append(condition)
                    elif re.fullmatch(r'trigger0*[1-9]\d*', key):
                        number = int(key[7:])
                        current_controller['triggers'][number].append(condition)
                    else:
                        # The engine ignores invalid names like `trigger` or `trigger0`.
                        current_controller['trigger_warnings'].append(
                            f'# WARNING: {key} ignored by the engine '
                            f'(invalid trigger name): {condition}'
                        )

                    # Conditions are rewritten, so keep their comments above the body.
                    if line_comment:
                        current_controller['pure_comments'].append(
                            f'# {key}:{line_comment[1:]}'
                        )

                    continue

                map_assignment = parse_map_assignment(clean_line)

                if map_assignment:
                    map_name, value_expr = map_assignment

                    if 'map' in seen_params:
                        current_controller['duplicates'].extend([
                            ('map', map_name),
                            ('value', value_expr),
                        ])

                        if line_comment:
                            current_controller['pure_comments'].append(line_comment)
                    else:
                        seen_params.update(('map', 'value'))
                        current_controller['params']['map'] = map_name
                        current_controller['params']['value'] = value_expr

                        if line_comment:
                            current_controller['param_comments']['map'] = (
                                line_comment
                            )

                    continue

                varset = parse_varset_assignment(clean_line)

                if varset:
                    var_type, index_expr, value_expr = varset
                    param_name = {
                        'var': 'v',
                        'fvar': 'fv',
                        'sysvar': 'sysv',
                        'sysfvar': 'sysfv',
                    }[var_type]

                    # One variable per controller, whatever its type; keep the first
                    if seen_params & {'v', 'fv', 'sysv', 'sysfv'}:
                        current_controller['duplicates'].extend([
                            (param_name, index_expr),
                            ('value', value_expr),
                        ])

                        if line_comment:
                            current_controller['pure_comments'].append(line_comment)

                        continue

                    seen_params.update((param_name, 'value'))
                    current_controller['params'][param_name] = index_expr
                    current_controller['params']['value'] = value_expr

                    if line_comment:
                        current_controller['param_comments'][param_name] = (
                            line_comment
                        )

                    continue

                parameter_match = re.match(
                    r'([\w\.]+)\s*=\s*(.*)',
                    clean_line,
                )

                if not parameter_match:
                    # `:=` lines already have their own warning
                    if ':=' not in clean_line:
                        current_controller['trigger_warnings'].append(
                            f'# WARNING: line ignored by the engine: {clean_line}'
                        )

                    if line_comment:
                        current_controller['pure_comments'].append(line_comment)

                    continue

                parameter = parameter_match.group(1).lower()
                value = parameter_match.group(2).strip()

                # The engine keeps the first of each, including type/persistent.
                if parameter in seen_params:
                    current_controller['duplicates'].append((parameter, value))

                    if line_comment:
                        current_controller['pure_comments'].append(line_comment)
                elif parameter in ('persistent', 'ignorehitpause', 'type'):
                    seen_params.add(parameter)

                    if parameter == 'persistent':
                        number = read_flag_number(value)

                        # Ikemen treats anything over 128 as 1 in CNS, but not in ZSS
                        current_controller['persistent'] = (
                            None if number > 128 else str(number)
                        )
                    elif parameter == 'ignorehitpause':
                        # An empty value counts as not set
                        if value:
                            current_controller['ignorehitpause'] = (
                                '1' if read_flag_number(value) else '0'
                            )
                    else:
                        value_lower = value.lower()

                        # Parent variants must keep their name or they write the wrong player's vars.
                        type_names = {
                            'varadd': 'varAdd',
                            'varset': 'varSet',
                            'parentvaradd': 'parentVarAdd',
                            'parentvarset': 'parentVarSet',
                        }
                        current_controller['type'] = type_names.get(
                            value_lower,
                            value,
                        )

                    if line_comment:
                        current_controller['special_comments'][parameter] = (
                            line_comment
                        )

                else:
                    seen_params.add(parameter)
                    current_controller['params'][parameter] = map_enum_value(
                        parameter,
                        value,
                    )

                    if line_comment:
                        current_controller['param_comments'][parameter] = (
                            line_comment
                        )

            # Closing comments stay at the end: after the last parameter,
            # or after the controller if it has none.
            if pending_comments and current_controller['params']:
                current_controller['comments_after'].setdefault(
                    list(current_controller['params'])[-1], []
                ).extend(pending_comments)
            else:
                current_controller['comments_end'].extend(pending_comments)

            continue

        if current_controller is None:
            attribute_match = re.match(
                r'(\w+)\s*=\s*(.*)', drop_text_before_equals(stripped)
            )

            if attribute_match:
                attribute = attribute_match.group(1).lower()
                value = attribute_match.group(2).strip()

                # Like the engine, the first occurrence wins.
                if attribute in state['attributes']:
                    state['attr_warnings'].append(
                        f'# WARNING: duplicate attribute: {attribute}: {value}'
                    )
                else:
                    state['attributes'][attribute] = value

                    line_comment = get_comment_for_line(raw_line)
                    if line_comment:
                        state['attr_comments'][attribute] = line_comment
            else:
                state['attr_warnings'].append(
                    f'# WARNING: line ignored by the engine: {stripped}'
                )

                if comment and comment.strip():
                    state['pure_comments'].append('#' + comment.strip())

        index += 1

    if current_controller:
        state['controllers'].append(current_controller)

    is_negative = state['no'] == '+1' or (
        isinstance(state['no'], int) and state['no'] < 0
    )

    for attribute, value in list(state['attributes'].items()):
        # Negative states are never entered; ZSS refuses attributes there
        if is_negative:
            warning = (
                'attribute ignored by the engine in negative states: '
                f'{attribute}: {value}'
            )
        elif not value and attribute in EMPTY_ATTRIBUTE_IS_IGNORED:
            warning = f'empty attribute ignored by the engine: {attribute}'
        else:
            warning = None

        if warning:
            del state['attributes'][attribute]
            state['attr_warnings'].append(f'# WARNING: {warning}'.rstrip())

            if attribute in state['attr_comments']:
                state['pure_comments'].append(state['attr_comments'].pop(attribute))

    # CNS stops checking triggers at the first missing number after trigger1.
    for controller in state['controllers']:
        remove_empty_parameters(controller)
        triggers = controller['triggers']

        if 1 not in triggers:
            controller['load_errors'].append(
                '# WARNING: no trigger1; the engine rejects this controller'
            )
            continue

        gap = 1
        while gap in triggers:
            gap += 1

        for number in sorted(n for n in triggers if n > gap):
            for condition in triggers.pop(number):
                controller['trigger_warnings'].append(
                    f'# WARNING: trigger{number} ignored by the engine '
                    f'(no trigger{gap}): {condition}'
                )

    # ZSS rejects persistent in negative states and +1, so drop it there.
    if is_negative:
        for controller in state['controllers']:
            controller['persistent'] = None
            controller['special_comments'].pop('persistent', None)

    return state


# ----------------------------------------------------------------------
# Controller formatting
# ----------------------------------------------------------------------

def format_controller_body(
    controller_type,
    params,
    param_comments,
    duplicates,
    ignorehitpause_val=None,
    comments_after=None,
):
    """Format one controller body."""
    comments_after = comments_after or {}
    all_params = list(params.items())

    # These also read it as a parameter that isn't 0 by default, so 0 must be kept.
    if (
        ignorehitpause_val is not None
        and controller_type.lower() in (
            'explod',
            'modifyexplod',
            'afterimage',
        )
    ):
        all_params.insert(0, ('ignorehitpause', ignorehitpause_val))

    if not all_params and not duplicates:
        return f'{controller_type}{{}}'

    items = []

    for index, (key, value) in enumerate(all_params):
        suffix = '' if index == len(all_params) - 1 else ';'
        items.append(f'{key}: {value}{suffix}')

    one_line = f'{controller_type}{{{" ".join(items)}}}'
    has_comment = any(key in param_comments for key, _ in all_params)

    if (
        has_comment
        or comments_after
        or duplicates
        or len(all_params) > MAX_PARAMS_ON_LINE
        or len(one_line) > MAX_ONE_LINE_LEN
    ):
        lines = [f'{controller_type}{{']

        for key, value in all_params:
            comment = param_comments.get(key)

            if comment:
                lines.append(f'\t{key}: {value}; {comment}')
            else:
                lines.append(f'\t{key}: {value};')

            lines.extend(f'\t{line}' for line in comments_after.get(key, []))

        for key, value in duplicates:
            lines.append(
                f'\t# WARNING: duplicate parameter: {key}: {value}'
            )

        lines.append('}')
        return '\n'.join(lines)

    return one_line


def get_conditions(controller):
    """Return cleaned triggeralls and numbered trigger groups."""
    triggeralls = [
        clean_condition(condition)
        for condition in controller['triggeralls']
    ]
    numbered = [
        [clean_condition(condition) for condition in controller['triggers'][number]]
        for number in sorted(controller['triggers'])
    ]

    # Fold to no condition only when every trigger is literally always-true.
    if all(
        is_always_true(condition)
        for condition in triggeralls + [c for group in numbered for c in group]
    ):
        return [], []

    # `1 && X` is `X`: drop 1s from AND groups, but never drop a whole OR term.
    triggeralls = [c for c in triggeralls if not is_always_true(c)]
    numbered = [
        [c for c in group if not is_always_true(c)] or group[:1]
        for group in numbered
    ]

    # A lone all-1 trigger group is just ANDed with the triggeralls.
    if (
        triggeralls
        and len(numbered) == 1
        and all(is_always_true(c) for c in numbered[0])
    ):
        numbered = []

    return triggeralls, numbered


def strip_outer_parens(condition):
    """Remove one redundant pair of outer parentheses."""
    condition = condition.strip()

    if not (
        condition.startswith('(')
        and condition.endswith(')')
    ):
        return condition

    depth = 0

    for index, char in enumerate(condition):
        if char == '(':
            depth += 1
        elif char == ')':
            depth -= 1

            if depth == 0:
                if index == len(condition) - 1:
                    return condition[1:-1].strip()
                break

    return condition


# ----------------------------------------------------------------------
# ZSS generation
# ----------------------------------------------------------------------

def generate_zss_state(state, keep_warnings=True, warnings=None):
    """Generate ZSS for one parsed state.

    keep_warnings=False drops warnings and code the engine ignores anyway.
    `:=` warnings are always kept, since they need manual adjustment.
    Every warning is also appended to `warnings`, kept in the output or not.
    """
    def log(text, controller=None):
        if warnings is None:
            return

        where = f"State {state['no']}"
        if controller and controller.get('comment'):
            where += f" [{controller['comment']}]"

        message = f"{where}: {text.strip().removeprefix('# WARNING: ')}"

        if message.endswith(MANUAL_FIX_ENDING):
            message += f" (input line {controller['line']})"

        warnings.append(message)

    for text in state['attr_warnings']:
        log(text)

    output = [
        '#============================================================',
        f"# State {state['no']}"
        + (f", {state['label']}" if state.get('label') else ''),
        '#============================================================',
        '',
    ]

    attributes = []

    for key, value in state['attributes'].items():
        comment = state['attr_comments'].get(key)

        if comment:
            attributes.append(f'\t{key}: {value}; {comment}')
        else:
            attributes.append(f'\t{key}: {value};')

    if attributes:
        output.append(
            f"[StateDef {state['no']};\n"
            + '\n'.join(attributes)
            + '\n]'
        )
    else:
        output.append(f"[StateDef {state['no']}]")

    for comment in state.get('pure_comments', []):
        output.append(comment)

    if keep_warnings:
        output.extend(state['attr_warnings'])

    if state['controllers']:
        output.append('')

    for controller in state['controllers']:
        # Ikemen skips a controller whose header lacks `]` ("State header not closed").
        if controller['unclosed']:
            log('unclosed [State] header; the engine ignores this controller', controller)

            if keep_warnings or has_assignment(controller['raw_block']):
                output.extend(controller['comments_before'])
                output.append(
                    '# WARNING: unclosed [State] header; '
                    'the engine ignores this controller'
                )
                output.extend(
                    '# ' + raw_line.rstrip()
                    for raw_line in controller['raw_block']
                    if raw_line.strip()
                )
                output.append('')

            continue

        # Controllers the engine rejects are kept as comments.
        reason = 'no type' if not controller['type'] else controller.get('rejected')

        if reason:
            log(f'{reason}; the engine rejects this controller', controller)
            output.append(
                f'# WARNING: {reason}; the engine rejects this controller'
            )
            output.extend(
                '# ' + raw_line.rstrip()
                for raw_line in controller['raw_block']
                if raw_line.strip()
            )
            output.append('')
            continue

        triggeralls, numbered = get_conditions(controller)

        body_lines = list(controller.get('pure_comments', []))

        for name in ('type', 'persistent', 'ignorehitpause'):
            comment = controller.get('special_comments', {}).get(name)

            if comment:
                body_lines.append(comment.strip())

        for text in controller['load_errors'] + controller['trigger_warnings']:
            log(text, controller)

        for key, value in controller['duplicates']:
            log(f'duplicate parameter: {key}: {value}', controller)

        # Load errors need manual fixing, so they are never dropped.
        body_lines.extend(controller.get('load_errors', []))

        if keep_warnings:
            body_lines.extend(controller.get('trigger_warnings', []))

        raw_block = controller.get('raw_block', [])

        if has_assignment(raw_block):
            log('assignment operator `:=` found. Manual adjustment required.', controller)
            body_lines.extend([
                '# WARNING: assignment operator `:=` found in expression. '
                'Manual adjustment required.',
                '# Original CNS block:',
            ])
            body_lines.extend('# ' + raw_line.rstrip() for raw_line in raw_block)

        body_lines.extend(split_lines(format_controller_body(
            controller['type'],
            controller['params'],
            controller.get('param_comments', {}),
            controller.get('duplicates', []) if keep_warnings else [],
            controller.get('ignorehitpause'),
            controller.get('comments_after'),
        )))
        body_lines.extend(controller.get('comments_end', []))

        # Wrap operators that bind looser than &&, so joining with && is safe.
        def wrap(expression):
            if re.search(r'&&|\|\||\^\^', expression):
                return f'({expression})'
            return expression

        outer = None
        if triggeralls:
            parts = [wrap(condition) for condition in triggeralls]
            outer = '\n'.join(
                [parts[0]] + [f'&& {part}' for part in parts[1:]]
            )
            outer = strip_outer_parens(outer)

        inner = None
        if numbered:
            terms = []

            for conditions in numbered:
                if len(conditions) == 1:
                    terms.append(wrap(conditions[0]))
                else:
                    parts = [wrap(condition) for condition in conditions]
                    terms.append('(' + '\n'.join(
                        [parts[0]] + [f'&& {part}' for part in parts[1:]]
                    ) + ')')

            inner = terms[0] if len(terms) == 1 else '\n'.join(
                [terms[0]] + [f'|| {term}' for term in terms[1:]]
            )
            inner = strip_outer_parens(inner)

        persistent = controller.get('persistent')
        ignorehitpause = controller.get('ignorehitpause')
        modifiers = []

        if persistent is not None:
            modifiers.append(f'persistent({persistent})')

        if ignorehitpause not in (None, '0'):
            modifiers.append('ignorehitpause')

        prefix = ' '.join(modifiers)
        prefix = f'{prefix} ' if prefix else ''

        def indent_line(line, level):
            if not line:
                return ''
            return '\t' * level + line

        # Comments that sat above the [State] header go above the label.
        output.extend(controller['comments_before'])

        if controller.get('comment') is not None:
            output.append(f"# {controller['comment']}")

        if outer is None and inner is None:
            if prefix:
                output.append(f'{prefix}{{')

                for line in body_lines:
                    output.append(indent_line(line, 1))

                output.append('}')
            else:
                output.extend(body_lines)
        elif outer is None:
            output.append(f'{prefix}if {inner} {{')
            output.extend(indent_line(line, 1) for line in body_lines)
            output.append('}')
        elif inner is None:
            output.append(f'{prefix}if {outer} {{')
            output.extend(indent_line(line, 1) for line in body_lines)
            output.append('}')
        else:
            # persistent counts runs of its own block, so it must sit on the
            # inner if; on the outer one, triggerall alone would consume it.
            outer_prefix = 'ignorehitpause ' if 'ignorehitpause' in modifiers else ''
            inner_prefix = (
                f'persistent({persistent}) ' if persistent is not None else ''
            )
            output.append(f'{outer_prefix}if {outer} {{')
            # Indent the nested condition's continuation lines with it.
            nested = inner.replace('\n', '\n\t')
            output.append(f'\t{inner_prefix}if {nested} {{')
            output.extend(indent_line(line, 2) for line in body_lines)
            output.append('\t}')
            output.append('}')

        output.append('')

    if state['ignored_tail']:
        log('invalid [State] header; the engine ignores the rest of this state')

    if state['ignored_tail'] and (
        keep_warnings or has_assignment(state['ignored_tail'])
    ):
        output.append(
            '# WARNING: invalid [State] header; '
            'the engine ignores the rest of this state'
        )
        output.extend(
            '# ' + line.rstrip() for line in state['ignored_tail'] if line.strip()
        )
        output.append('')

    return '\n'.join(output)


# ----------------------------------------------------------------------
# Main conversion
# ----------------------------------------------------------------------

def find_state_end(lines, index):
    """Return the index after the state starting at lines[index].

    A state ends at the next [Statedef] or non-state section. Trailing
    comments and blank lines are left for whatever follows.
    """
    end = index + 1

    while end < len(lines):
        next_stripped = strip_comment_for_parsing(lines[end])

        if next_stripped and (
            STATEDEF_RE.match(next_stripped)
            or (
                next_stripped.startswith('[')
                and not is_controller_header(next_stripped)
            )
        ):
            break

        end += 1

    own, _ = split_trailing_comments(lines[index + 1:end])
    return index + 1 + len(own)


def needs_manual_fix(warning: str) -> bool:
    """True if a logged warning is about something to fix by hand."""
    return MANUAL_FIX_ENDING in warning


def add_output_lines(warnings, start, zss):
    """Add the ZSS line number to the manual-fix warnings from `start` on."""
    logged = [
        index for index in range(start, len(warnings))
        if needs_manual_fix(warnings[index])
    ]
    written = [
        number for number, line in enumerate(zss.split('\n'), 1)
        if line.strip().startswith('# WARNING: ')
        and line.rstrip().endswith(MANUAL_FIX_ENDING)
    ]

    # A source comment can look like a warning; better no number than a wrong one
    if len(logged) != len(written):
        return

    for index, number in zip(logged, written):
        warnings[index] = f'{warnings[index][:-1]}, output line {number})'


def convert_cns_to_zss(
    content: str,
    keep_warnings: bool = True,
    warnings: list | None = None,
) -> str:
    """Convert complete CNS content to ZSS.

    keep_warnings=False drops warnings and code the engine ignores anyway.
    `:=` warnings are always kept, since they need manual adjustment.
    If `warnings` is a list, every warning is appended to it for logging.
    Those that need manual fixing also get their input and output line.
    """
    if not any(
        STATEDEF_RE.match(strip_comment_for_parsing(line))
        for line in split_lines(content)
    ):
        return '(NO_STATEDDEF)'

    lines = split_lines(content)
    output = []
    pending = []
    first_warning = len(warnings) if warnings is not None else 0
    seen_states = set()
    index = 0

    while index < len(lines):
        raw_line = lines[index]

        if raw_line.lstrip().startswith(';'):
            text = raw_line.lstrip()[1:].rstrip()

            if text:
                pending.append('#' + text)

            index += 1
            continue

        if not raw_line.strip():
            pending.append('')
            index += 1
            continue

        stripped = strip_comment_for_parsing(raw_line)

        statedef_match = STATEDEF_RE.match(stripped)

        if statedef_match:
            state_number = parse_state_number(statedef_match)
            # The engine ignores case in const() names
            state_key = str(state_number).lower()

            if state_key in seen_states:
                if pending:
                    output.extend(pending)
                    pending = []

                if warnings is not None:
                    warnings.append(f'Duplicate state {state_number} removed')

                if keep_warnings:
                    output.append(
                        f'# WARNING: Duplicate state {state_number} removed'
                    )

                # Skip only the state itself; later sections and comments stay.
                index = find_state_end(lines, index)
                continue

            seen_states.add(state_key)

            if pending:
                while pending and pending[-1] == '':
                    pending.pop()

                output.extend(pending)
                output.append('')
                pending = []

            next_index = find_state_end(lines, index)
            state = parse_state_block(lines[index:next_index], index + 1)
            output.append(generate_zss_state(state, keep_warnings, warnings))
            index = next_index
            continue

        if stripped.startswith('['):
            if pending:
                output.extend(pending)
                pending = []

            if warnings is not None:
                warnings.append(f'Removed [{stripped[1:-1]}] section')

            if keep_warnings:
                output.append(f'# Removed [{stripped[1:-1]}] section')

            end = index + 1

            while end < len(lines):
                next_stripped = strip_comment_for_parsing(lines[end])

                if next_stripped and next_stripped.startswith('['):
                    break

                end += 1

            # Like states, leave trailing comments for whatever follows.
            while end > index + 1 and is_comment_or_blank(lines[end - 1]):
                end -= 1

            index = end
            continue

        if pending:
            output.extend(pending)
            pending = []

        # The engine skips stray lines before the first section; ZSS won't load with them
        text = f'line outside a state ignored by the engine: {raw_line.strip()}'

        if warnings is not None:
            warnings.append(text)

        if keep_warnings:
            output.append(f'# WARNING: {text}')

        index += 1

    if pending:
        output.extend(pending)

    # Collapse multiple consecutive blank lines that are represented as
    # separate output lines. Embedded blank lines in generated state strings
    # are intentionally preserved.
    result = []
    previous_blank = False

    for line in output:
        if line == '':
            if not previous_blank:
                result.append(line)

            previous_blank = True
        else:
            result.append(line)
            previous_blank = False

    # Always terminate generated ZSS files with one standard LF line break.
    final_result = '\n'.join(result).rstrip('\n') + '\n'

    if warnings is not None:
        add_output_lines(warnings, first_warning, final_result)

    return final_result


# ----------------------------------------------------------------------
# File I/O and command-line entry point
# ----------------------------------------------------------------------

def write_file_atomically(filepath, content):
    """Write UTF-8 text to a sibling temporary file, then replace the target."""
    output_path = os.path.realpath(os.fspath(filepath))
    output_dir = os.path.dirname(output_path)

    try:
        output_mode = stat.S_IMODE(os.stat(output_path).st_mode)
    except FileNotFoundError:
        # Restore the mask immediately so new files match normal open() permissions.
        current_umask = os.umask(0)
        os.umask(current_umask)
        output_mode = 0o666 & ~current_umask

    descriptor, temporary_path = tempfile.mkstemp(
        prefix='.cns2zss-',
        suffix='.tmp',
        dir=output_dir,
    )

    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8') as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())

        os.chmod(temporary_path, output_mode)
        os.replace(temporary_path, output_path)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass

        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass

        raise


def read_file_with_encoding(filepath):
    """Read a file trying common encodings."""
    for encoding in (
        'utf-8-sig',
        'shift_jis',
        'cp932',
        'cp1252',
        'latin-1',
    ):
        try:
            with open(filepath, 'r', encoding=encoding) as file:
                return file.read(), encoding
        except (UnicodeDecodeError, LookupError):
            continue

    raise UnicodeError(f'Could not decode file: {filepath}')


def confirm_overwrite(filepath):
    """Ask user for confirmation before overwriting an existing file."""
    while True:
        answer = input(
            f"File '{filepath}' already exists. Overwrite? (y/N): "
        ).strip().lower()

        if answer in ('y', 'yes'):
            return True

        if answer in ('n', 'no', ''):
            return False

        print("Please answer 'y' or 'n'.")


if __name__ == '__main__':
    arguments = [argument for argument in sys.argv[1:] if argument != '--no-warnings']
    keep_warnings = '--no-warnings' not in sys.argv[1:]

    if not arguments:
        print('Usage: python cns2zss.py [--no-warnings] input.cns [output.zss]')
        sys.exit(1)

    infile = arguments[0]
    outfile = arguments[1] if len(arguments) > 1 else infile + '.zss'

    if os.path.exists(outfile) and not confirm_overwrite(outfile):
        print('Conversion cancelled.')
        sys.exit(0)

    try:
        cns_data, _ = read_file_with_encoding(infile)
        warnings = []
        zss_data = convert_cns_to_zss(cns_data, keep_warnings, warnings)

        if zss_data == '(NO_STATEDDEF)':
            print(
                f'Skipped {infile}: no [Statedef] found, '
                'file left unchanged.'
            )
        else:
            write_file_atomically(outfile, zss_data)
            print(f'Converted {infile} -> {outfile} (encoding: utf-8)')

            for warning in warnings:
                print(f'  WARNING: {warning}')

    except Exception as error:
        print(f'Error: {error}')
        sys.exit(1)
