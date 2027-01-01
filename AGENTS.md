# cns2zss — Agent notes

A Python script that converts M.U.G.E.N CNS character state files to Ikemen GO ZSS format. Stdlib-only with a Tkinter GUI. Core is `cns2zss.py`; GUI is `cns2zss_gui.py` and imports the core. No external dependencies.

Read the `.py` files. This doc is invariants and landmines, not a transcript. After a session that changes behavior, update **this file** — keep it short.

## Core invariants

1. **Preserve everything possible.** Comments (standalone, inline, pure comments inside state blocks) must survive. Output should be clean, readable ZSS with the same logical structure.
2. **Mechanical conversion only.** No semantic analysis, no optimization, no control-flow restructuring (e.g., no `else` conversion). Output is a direct translation, not a rewrite.
3. **Real files beat theory.** KFM and user-provided files are the ground truth.
4. **Files that crash MUGEN don't need fixing.** Before fixing or proposing anything, check that the original CNS loads. If it doesn't, leave the output as it is.

## Engine behavior (verified)

Sources: MUGEN 1.1 CNS doc and Ikemen GO `src/compiler.go`. Put reference docs in `working/` (git-ignored). Check claims against these, not memory.

**CNS**
- Controllers run top to bottom; each checks its triggers when reached, so earlier controllers' effects are visible to later triggers.
- Same trigger number = AND; different numbers = OR; `triggerall` is ANDed with everything.
- Trigger numbers must be contiguous from 1. Checking stops at the first gap: `trigger4` without `trigger3` is ignored (Ikemen warns).
- Only the first word before `=` counts: `x y = 3` is `x = 3`, `trigger 1 = A` is the invalid name `trigger`. Lines without `=` are skipped.
- `trigger1` is mandatory, even with `triggerall` (Ikemen: "Missing trigger1").
- A header without the closing `]` (`[State -2, x`) makes Ikemen skip that controller ("State header not closed"); it resumes at the next proper header.
- Controller headers must start with exactly `[State ` (space). `[State]`, `[State,x]`, `[ State 200]` end the state: the engine ignores everything after them until the next `[Statedef]`.
- A trigger number whose value is constant `1` is always true; constant `0` is never true.
- `persistent`: default 1; 0 = once per state entry; N = every Nth time the full condition (triggeralls + triggers) passes. Ignored in negative states and `+1` (Ikemen stores `+1` as -10).
- `persistent` over 128 counts as 1 in CNS (Ikemen), but not in ZSS. Empty `persistent =` counts as 0; empty `ignorehitpause =` counts as not set.
- Empty parameters (`y =`): CNS skips most of them, ZSS won't load. Exceptions: flags/`attr` (and `value` in HitBy/NotHitBy) are valid when empty and mean "none"; anims, sounds, sparks and type names don't load in CNS either, so they are left as they are. See the `EMPTY_*` sets in `cns2zss.py`.
- `ignorehitpause`: default 0. `persistent` and `ignorehitpause` can't be expressions.
- Duplicate parameters, including `type`/`persistent`/`ignorehitpause`: first wins, later ones are ignored. Repeated triggers aren't duplicates (that's AND).
- `var()`, `fvar()`, `sysvar()`, `sysfvar()` and `map()` are valid parameter names. VarSet also takes `v`/`fv`/`sysv`/`sysfv` + `value`; one variable per controller.
- Duplicate `[Statedef N]` in one file: later one skipped with a warning.
- `;` starts a comment. Case-insensitive except command names.
- Operator precedence, high to low: `! ~ -` · `**` · `* / %` · `+ -` · `> >= < <=` · `= !=` intervals · `:=` · `&` · `^` · `|` · `&&` · `^^` · `||`.

**ZSS**
- Same operators and precedence as CNS, but not the same evaluation:
  - In ZSS, `&&`/`||` short-circuit. Inside a single CNS expression they don't: both sides are always evaluated (`c.block != nil` path in `expBoolAnd`/`expBoolOr`). Separate CNS trigger lines do short-circuit.
  - Only matters for side effects (`:=`) and redirects to missing players, e.g. `NumHelper(1) && Helper(1), Var(1)`.
- ZSS is compiled strictly (`ignoreMostErrors = false`). Sloppy syntax that CNS tolerates (e.g. `var (1)`) can fail in ZSS.
- `if cond { ... }` evaluates `cond` once for the whole block.
- `persistent(N)` in a negative state or `+1` is a compile error.
- Duplicate `[StateDef N]` in one file is a compile error.
- Attributes on negative states or `+1` are a compile error in Ikemen builds after v1.0.0; CNS ignores them.
- `varSet`/`varAdd`/`parentVarSet`/`parentVarAdd` still compile, though the wiki calls them obsolete in favor of `:=`.

## Architecture

**Entry point:** `convert_cns_to_zss(content: str, keep_warnings: bool = True) -> str`. Returns the sentinel string `'(NO_STATEDDEF)'` if the input contains no `[Statedef]` block (caller should skip writing and log).

**State parser:** `parse_state_block(lines)` parses a `[Statedef ...]` block into:
- `no`: numeric state number (int), except literal `+1` and `const(Name)` are kept as strings
- `label`: text after the number (`[Statedef 200, Punch]` → `Punch`), shown in the state banner
- `attributes`: dict of state-level keys (insertion order preserved)
- `attr_comments`: dict of inline comments for attributes
- `controllers`: list of parsed controller dicts
- `pure_comments`: list of comment lines with no code

**Controller parser:** each `[State ...]` becomes a dict with:
- `type`, `triggeralls`, `triggers` (dict mapping num → list of conds), `params`, `param_comments`, `special_comments` (comments on `type`/`persistent`/`ignorehitpause` lines), `pure_comments`, `duplicates`, `trigger_warnings` (ignored/invalid/missing trigger warnings), `persistent`, `ignorehitpause`, `comment`, `raw_block`

**Map assignment:** `parse_map_assignment()` turns `map(name) = value` into `map: "name"; value: value`.

**Variable assignment:** `parse_varset_assignment()` matches `var()`, `fvar()`, `sysvar()`, `sysfvar()` and maps to `v`, `fv`, `sysv`, `sysfv` in ZSS. `parentvaradd`/`parentvarset` use the same parsing and keep their parent names (`parentVarAdd`/`parentVarSet`).

**ZSS generation:** `generate_zss_state(state)`:
- Attributes → `[StateDef N; ... ]`
- Pure comments → after the state block
- Each controller gets its own block; controllers are never merged (see Landmines)
- Conditions: triggerall → outer `if`; numbered triggers → inner `if` with `&&`/`||` chains
- `persistent` → `persistent(N)` prefix, except in negative states and `+1` (stripped; see below). With both triggerall and numbered triggers it goes on the inner `if`; `ignorehitpause` stays on the outer one.
- Formatting: one‑line vs multi‑line based on `MAX_PARAMS_ON_LINE` and `MAX_ONE_LINE_LEN`

**Main conversion loop:** `convert_cns_to_zss()` buffers standalone comments and blank lines, flushing them as prelude when a `[Statedef]` is found. It skips duplicate state definitions by numeric state number, except literal `+1` remains distinct from `1`. Non‑state sections (`[Data]`, `[Cmd]`, etc.) are replaced with `# Removed [...]`; their trailing comments are kept for what follows, like a state's. If the file contains no `[Statedef]`, the sentinel is returned and the file is left untouched; section stripping only applies once at least one `[Statedef]` exists.

## Keep warnings option

`keep_warnings` (default on; GUI "Incorrect code" dropdown set to "Remove" and CLI `--no-warnings` turn it off). Off drops the converter's warnings and the code the engine ignores anyway: removed-section notes, duplicate state/attribute/parameter warnings, ignored triggers (gap, invalid name), invalid `[State]` tails.

Never removed:
- `:=` warnings and original blocks, since they need manual adjustment. An invalid `[State]` tail containing `:=` is kept whole.
- Load errors: controllers the engine rejects (no `type`, empty trigger, no `trigger1`) make the character fail to load. Don't "fix" broken input by dropping them; always keep the warning.

Ordinary source comments are never affected.

Every warning is always logged (GUI log, CLI output), kept in the file or not: pass a list as `warnings=` and the converter appends `State N [label]: text` messages to it. The `:=` ones (`needs_manual_fix()`) also get `(input line N, output line M)`: the `[State]` header in the CNS and the `# WARNING` comment in the ZSS.

## Generation philosophy

The script is rule‑based, not heuristic. No semantic analysis.

**What it does not do:**
- Optimise for ZSS features (loops, etc.)
- Check if trigger names or controller parameters are valid
- Convert `:=` assignment syntax — it warns and preserves the block structure
- Convert complementary trigger pairs into `else` blocks
- Resolve or evaluate expressions — they pass through unchanged

## Configuration

Constants in `cns2zss.py`:

| Constant | Default | Purpose |
| :--- | :--- | :--- |
| `MAX_PARAMS_ON_LINE` | 3 | Force multi‑line if more params, or if any inline comment |
| `MAX_ONE_LINE_LEN` | 100 | Force multi‑line if one‑line body exceeds this length |

## Key parser behavior

### Comment handling

- **Standalone comments:** Lines starting with `;` (after spaces) → `#` and preserved.
- **Pure comments inside states:** Collected into `state['pure_comments']` and output after the `[StateDef ...]` block.
- **Inline comments:** Kept as `# comment` on the same line in ZSS.
- **Trailing comments (blank-line rule):** comments right after a controller's last code line (no blank line) belong to it: after its last parameter, or after the controller if it has none. From the first blank line on, trailing comments belong to what follows: above the next controller's `# label` (`comments_before`), or outside the state (banners for the next state/section). `split_trailing_comments()` implements this for controllers and `find_state_end()`.
- **Comments between parameters:** stay between them (`comments_after` on the preceding parameter; forces multi-line). Comments before the first parameter or before trigger/type lines go above the body.
- **Header and trigger comments:** `[Statedef]` header comments join the state's pure comments; `[State]` header comments and trigger-line comments (as `# trigger1: text`) go above the controller body, since conditions are rewritten.
- **Empty `;` lines:** Skipped (no comment text → not emitted).

### State block collection

A state block runs from one `[Statedef]` to the next `[Statedef]` or non-state section. Trailing comments/blank lines are left for whatever follows. Comment lines — including those containing `<...>` — never terminate the block; those before the first controller go to `state['pure_comments']`, later ones stay with their controller.

### Condition formatting

- `triggerall` → outer `if` (indented with `&&` for multiple).
- Numbered triggers → inner `if` (`||` between trigger numbers, `&&` inside a single trigger).
- The inner `wrap()` helper adds parentheses around terms containing `&&`, `^^` or `||` (once — no double wrapping).
- `strip_outer_parens()` removes redundant outer parentheses.

### Duplicate handling

- **Duplicate controller parameters** (including `type`, `persistent`, `ignorehitpause`): Keep first occurrence, like the engine; add warning comment: `# WARNING: duplicate parameter: key: value`. A comment on the duplicate line goes above the controller body.
- **Duplicate StateDef attributes:** Keep first occurrence, like the engine; warning after the header and its comments: `# WARNING: duplicate attribute: key: value`.
- **Duplicate state definitions:** Skip later occurrences with warning: `# WARNING: Duplicate state X removed`. Only the state itself is skipped (`find_state_end()`, same bounds as a normal state); following sections and trailing comments are processed normally. `+1` and `1` are distinct (`+1` is kept as a string, other numbers as ints). `const()` names are compared ignoring case, like the engine, but written as in the source.

### Unclosed `[State]` headers

Parsed like a normal controller, then flagged `unclosed`: output as comments under `# WARNING: unclosed [State] header; the engine ignores this controller` (removable with `keep_warnings=False`). Found in a real character (CVS Gouki, `[State -2, Blocking-12`).

### Invalid `[State]` headers

From the invalid header to the end of the state, lines go to `state['ignored_tail']` and are output as comments under `# WARNING: invalid [State] header; the engine ignores the rest of this state`.

### Controllers the engine rejects

No `type`, or an empty trigger (`trigger1 =`). They aren't converted: the original block is output as comments under `# WARNING: <reason>; the engine rejects this controller`.

### `:=` assignment detection

Scans every line of every controller (triggers and parameters). If `:=` found, adds warning comment and outputs original block as comment for manual adjustment.

### persistent stripping

ZSS refuses to compile `persistent` in negative states and `[Statedef +1]` (CNS ignores it there). At the end of `parse_state_block`, if `no` is `'+1'` or a negative int, every controller's `persistent` (and its inline comment) is dropped.

### ignorehitpause insertion

In `format_controller_body`, if the CNS sets `ignorehitpause` on `explod`, `modifyexplod` or `afterimage`, it is inserted as the first parameter (`0` or `1`). The engine reads it twice for these: as the generic flag (default 0) and as a parameter. The parameter defaults to 1 for `explod`/`afterimage` and to "unchanged" for `modifyexplod`, so an explicit `0` must be kept.

## Output formatting

- **Indentation:** Tabs (`\t`).
- **One‑line vs multi‑line:** Split if any inline comment, `len(all_params) > MAX_PARAMS_ON_LINE`, or `len(one_line_body) > MAX_ONE_LINE_LEN`.
- **Blank lines:** Single blank lines preserved; multiple collapsed to one.
- **State header:** `[StateDef N;` on its own line, attributes indented, `]` on its own line. If no attributes, `[StateDef N]` (no semicolon).
- **Pure comments:** Immediately after `[StateDef ...]` block, no blank line; blank line added if controllers follow.
- **Controllers:** Each block separated by a blank line; body indented one level per enclosing `if` / modifier block. Continuation lines of a nested `if` condition are indented with it.
- **Encoding:** Output is always written as UTF‑8. Input is tried as UTF‑8, Shift-JIS, cp932, Windows-1252, then latin-1. Known limit: a Western file whose accents all happen to be valid Shift-JIS is misread (`ação` → `a鈬o`). Left as is on purpose; guessing could break real Japanese files.

## GUI behavior

- One file list (name and folder columns; the row ID is the full path). "Convert selected" converts only selected (or the only file, if just one is listed and none is selected); "Convert all" converts all. Double-click opens an input in its OS-default application.
- Conversion runs off the UI thread; the log reports converted, skipped, failed, and (when stopped) unstarted files. No completion popup.
- The log is read-only. Identical warnings in a file are merged with a count (`(x158)`), in the GUI log only. Red = failed file, orange = needs manual fixing (`:=` only; files with rejected controllers never loaded, so don't ask the user to fix them). `MANUAL_FIX_ENDING` in `cns2zss.py` must match the wording of the `:=` warnings.
- "Stop" stops before the next file; the current file finishes and converted files stay. Closing during conversion asks to stop and waits for that file before exiting.
- Overwrite confirmation: Yes / No / Cancel. Prompts are a main-thread pre-pass before the worker starts.
- "Remove" and "Open folder" are greyed out until a file is selected. "Open folder" opens the OS file browser; the file picker accepts `*.cns *.cmd *.st`.
- Layout and labels follow Microsoft's Win32 UX guide: sentence case, main actions bottom right, other buttons below their control, "..." when more input is needed. Only the log's height changes with the window.
- Tooltips (`Tooltip` class) only where they add something the label doesn't say. Keep their text in sync with behavior.
- `enable_sharp_text()` must run before `tk.Tk()`. It turns off Windows' stretching, so pixel sizes must go through `px()`.
- Window title is "CNS to ZSS Converter". The same icon artwork is in `assets/icon.png` (macOS/Linux) and `assets/icon.ico` (Windows and executable packaging). Source runs on Windows, macOS, Linux, while the pre-built executable is Windows only.

## Release process

- Source and assets are kept in the repository; generated `.exe` files are never committed.
- `.github/workflows/releases.yaml` serializes builds on pushes to `main`, moves the `latest` tag to that commit, and recreates the GitHub Release so its published date and generated source archives stay current. The release title is the build date (`Version 2027.01.01`); the app itself shows no version.
- The release ZIP contains the executable, both Python scripts, and both formats of the same app icon; the workflow verifies those ZIP entries before publishing.
- The README screenshot is taken by `.github/screenshot.py` during that build and uploaded to the release. It converts made-up files in the real window, so update it if the GUI names it uses change. If it fails, the release keeps the last one. Pillow is only installed for this step.
- Versioned releases are not built by this workflow.

## Tests

- `tests/fixtures/comprehensive.cns` is the single golden fixture: one controller or state per rule. When fixing a bug, add a case to it and regenerate `comprehensive.zss` only after reviewing the diff.
- Invariant tests run on every fixture: every `[State` header is accounted for, comments inside states survive, braces balance in both modes, the warning log is identical in both modes (except output line numbers), and remove mode only keeps `:=` / load-error warnings.
- Before a release, also run real characters (KFM from the Ikemen screenpack repo, anything in `working/`) and check controller counts and warnings. That's how the unclosed-header bug was found.
- CI (`releases.yaml`) runs `python -m unittest discover -s tests` on Windows.

## Landmines (do not reintroduce)

- **Don't merge controllers into one block.** CNS checks each controller's triggers when it runs; a merged ZSS block checks once, so an earlier controller's effect (vars, position, anim…) can't stop a later one.
- **Don't add `else` conversion.** Requires Boolean algebra, out of scope.
- **Don't treat `+1` as duplicate of `1`.** `+1` stays a string, so they are distinct.
- **Don't put `persistent` on the outer `if` of a nested pair.** A ZSS block consumes its persistence whenever its own condition passes, so the outer `if` would be used up by the triggeralls alone. MUGEN counts the times the controller would run, i.e. the full condition, which is the inner `if`.
- **Don't emit `persistent` in negative states or `+1`.** ZSS won't compile it.
- **Don't check `:=` only in triggers.** Scan every line of every controller.
- **Don't drop empty `guardflag`/`hitflag`/`attr`.** `hitflag =` means "hits nobody"; without it the default applies.
- **Don't hardcode `100` for line limit.** Use `MAX_ONE_LINE_LEN` constant.
- **Don't add runtime dependencies.** GUI is stdlib-only; PyInstaller is a build‑time exception.
- **Don't use `tkinter` in core.** Core is pure text processing; GUI imports it.
- **Don't forget `ignorehitpause` insertion for explod/modifyexplod/afterimage.** It is automatic in `format_controller_body`.
- **Don't add a `<...>` separator heuristic.** Any comment with angle brackets is an ordinary comment; the old version truncated states.
- **Don't echo input encoding on write.** Always write UTF‑8.
- **Don't map `parentVarSet`/`parentVarAdd` to `varSet`/`varAdd`.** It silently writes the helper's own vars instead of the parent's.
- **Don't drop a whole OR term that is `1`.** Dropping `trigger2 = 1` made an always-firing controller conditional. Keep `|| 1`; dropping `1` inside an AND group is fine.

## Regressions

Only fixes not described elsewhere in this file; the tests cover all of them. Don't add a line here if a section above already states the rule.

- Answering Yes to the GUI close prompt closes the app even if the batch ended while the prompt was open; before, it closed after the next batch.
- Stray lines before the first section become warnings instead of being copied as they are; the engine skips them, but ZSS refuses to load with them.
- Two variables of different types in one VarSet (`var(1)` + `fvar(2)`) keep the first, like two of the same type; ZSS refuses to load with both. Ikemen's CNS doesn't guarantee which one it sets.
- Attributes on negative states and `+1` are removed with a warning; newer Ikemen builds refuse to load a ZSS that has them.
- Lines are split with `split_lines()`, never `str.splitlines()`: the latter also breaks on byte 0x85 (`…` in Windows-1252), which turned the rest of a comment into code. Windows-1252 is tried before latin-1.
- `(A) = (B)` and `(A) || (B)` no longer lose their first and last parentheses; the first broke the ZSS, the second lost its grouping when joined with `&&`.
- Controllers without `trigger1` get a warning (the engine rejects them).
- `word (` → `word(` tidying no longer touches string literals (it renamed commands like `"a (b)"`).
- Negative and unsigned integer state numbers are supported; literal `+1` is the only accepted plus-prefixed value and remains distinct from `1`.
- CLI and GUI output writes use a sibling temporary file and atomic replace, preserving an existing output if writing fails.

## Parked / don't do unless asked

- `else` block conversion — semantic analysis required.
- ZSS‑to‑CNS conversion — not the purpose.
- GUI tabs for different file types — keep one window.
- GUI keyboard shortcuts, progress bar (conversion takes under a second), remembering the last folder, dark mode, drag and drop, clicking a warning to open the file at that line.
- Shipped pip dependencies — stdlib only.
- Full expression evaluation — pass through unchanged.
- `parentvar`/`parentfvar` as variable types — use `var`/`fvar` for assignment; parent controller type handles namespace.

## Trigger conversion blueprint

Mechanical, blind translation — no semantic cleanup:

```
if (triggerall)
&& (triggerall)
&& (triggerall) {
	if ((trigger1)
	&& (trigger1)
	|| (trigger2
	&& trigger2)) {
		controllers
	}
}
```

Rules:
- All `triggerall =` lines → outer `if`, joined with `&&`.
- Within a single trigger number (e.g. two `trigger1 =` lines) → joined with `&&`.
- Across different trigger numbers → joined with `||`.
- Trigger lines may appear OUT OF ORDER in the CNS source (e.g. a `trigger4` line can appear between two `trigger1` lines). MUGEN groups by trigger number, not by source order, so the converter MUST group by integer key and ignore source position.
- Invalid trigger names (`trigger`, `trigger0`, `trigger1x`) are not converted; each becomes a `# WARNING: ... invalid trigger name` comment.
- Trigger numbers after the first gap (e.g. `trigger3` with no `trigger2`) are not converted; each becomes a `# WARNING: ... ignored by the engine` comment before the controller.
- Duplicate same-number triggers (e.g. `trigger4 = A` then `trigger4 = B`) are preserved as `A && B` even if logically impossible — no deduplication, no semantic cleanup.
- Always-true `1`:
  - Every trigger is `1` → no `if`.
  - `1` next to other conditions in an AND group (same trigger number, or triggeralls) → dropped (`1 && X` is `X`).
  - A lone `1` trigger number with triggeralls → dropped (ANDed with them).
  - A `1` trigger number among other trigger numbers → kept as `|| 1`, so the other triggers stay visible.
- Exact line-wrapping and parenthesis style for single-condition groups is governed by the formatting rules (MAX_PARAMS_ON_LINE / MAX_ONE_LINE_LEN), NOT this blueprint. This blueprint defines logical grouping only.