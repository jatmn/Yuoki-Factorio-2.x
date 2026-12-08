#!/usr/bin/env python3
"""Assemble Factorio release notes and stamp the pending release date.

Player-facing notes for the next release live in changelog/unreleased/*.txt, one
file per change, so ordinary pull requests do not edit changelog.txt. The release
workflow folds those files into changelog.txt and then removes them.

Each refresh stamps the same calendar day on the newest changelog section and on
info.json's top-level "date". The day is today in the configured timezone,
America/Los_Angeles unless tools/release-metadata.json or --config sets another.
A later refresh overwrites that pending day. Older sections are copied through
unchanged, and the published zip uses the committed files with no second date
at merge time.

Copy this file into another mod as-is. Override paths or the timezone with
tools/release-metadata.json, or pass --config. Keys: timezone, info, changelog,
notes, version_file, manifest. Values are paths inside the repository.

This repository assembles the note text with tools/changelog.py. The stamp, the
clock, and this command line match the jatz-distribution release tool. When the
release version is already the newest committed section, a refresh stamps that
section in place and folds fragments into it instead of prepending a duplicate.
changelog/unreleased/README.md and .gitkeep are placeholders, not player notes.
A newer version still prepends a section, matching Yuoki Engines.
"""
import argparse
from collections import namedtuple
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from changelog import collect, validate_latest_section, version_parts

ROOT = Path(__file__).resolve().parents[1]
SEPARATOR = '-' * 99 + '\n'
_GitRun = namedtuple('_GitRun', ('args', 'returncode', 'stdout', 'stderr'))
_TAG_REF_RE = re.compile(r'^refs/tags/[^\s]+$')
PENDING = SEPARATOR + 'Version: Unreleased\n'
# Release Please's simple manifest layout. A copied repo can replace these.
_GIT_REMOTE_TIMEOUT = 30

DEFAULT_CONFIG = {
    'timezone': 'America/Los_Angeles',
    'info': 'info.json',
    'changelog': 'changelog.txt',
    'notes': 'changelog/unreleased',
    'version_file': '.github/version.txt',
    'manifest': '.github/release-please-manifest.json',
}


def load_layout(path=None):
    """Default paths, plus tools/release-metadata.json or an explicit config file."""
    layout = dict(DEFAULT_CONFIG)
    if path is None:
        bundled = Path(__file__).resolve().parent / 'release-metadata.json'
        path = bundled if bundled.is_file() else None
    if path is not None:
        overrides = json.loads(Path(path).read_text())
        if not isinstance(overrides, dict):
            raise ValueError('Release metadata config must be a JSON object')
        unknown = sorted(set(overrides) - set(DEFAULT_CONFIG))
        if unknown:
            raise ValueError('Unknown release metadata setting: ' + ', '.join(unknown))
        layout.update(overrides)
    for key in ('info', 'changelog', 'notes', 'version_file', 'manifest'):
        value = layout[key]
        if (not isinstance(value, str) or not value or Path(value).is_absolute() or '..' in Path(value).parts):
            raise ValueError(f'Release metadata path must stay inside the repository: {key}')
    if not isinstance(layout['timezone'], str) or not layout['timezone']:
        raise ValueError('Release metadata timezone must be a zone name')
    return layout


LAYOUT = load_layout()


def _copyable_day(value):
    """True when `value` is a real calendar day already written as YYYY-MM-DD.

    Factorio accepts any other date text. A parse failure is that text, not an error.
    """
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        return False
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return False
    return parsed.isoformat() == value


def pacific_today(now=None, zone=None):
    """YYYY-MM-DD for an aware instant. The default zone is America/Los_Angeles."""
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('Clock instant must be timezone-aware')
    try:
        resolved = ZoneInfo(zone or LAYOUT['timezone'])
    except ZoneInfoNotFoundError as error:
        raise ValueError('Release metadata timezone must be a zone name') from error
    return now.astimezone(resolved).date().isoformat()


def _read_kept(path):
    """Read text without translating newlines, so a CRLF checkout stays CRLF.

    Path.read_text() translates newlines, and its newline= argument needs Python 3.13.
    """
    return Path(path).read_bytes().decode('utf-8')


def _as_lf(text):
    return text.replace('\r\n', '\n')


# A Factorio separator is 99 dashes at the start of a line. A bullet may contain
# the same run of dashes without starting a new section.
_LINE_SEPARATOR = re.compile(r'(?m)^-{99}(?=\r?\n|$)')


def _split_on_separator(text, start=0):
    """Return (before, separator, after) for the next line-start 99-dash separator.

    `separator` includes its own newline bytes. When there is no later separator,
    `before` is the remainder and the other two results are empty.
    """
    match = _LINE_SEPARATOR.search(text, start)
    if match is None:
        return text[start:], '', ''
    end = match.end()
    if text.startswith('\r\n', end):
        end += 2
    elif text.startswith('\n', end):
        end += 1
    return text[start:match.start()], text[match.start():end], text[end:]


def _date_line_header(line):
    """True when `line` is a Factorio changelog `Date:` header."""
    return line.startswith('Date:')


def _date_line_value(line):
    """The text after a `Date:` header, or None when `line` is not one.

    Factorio documents `Date: value` with a space after the colon. An unspaced
    `Date:value` form is accepted only so a refresh can replace an existing local
    line without adding a second header. A blank or spaces-only value counts as
    missing, but the header is still recognized.
    """
    if not _date_line_header(line):
        return None
    value = line[5:].lstrip(' ')
    return value if value.strip() else None


def split_notes(text):
    if not text.startswith(PENDING):
        return None, text
    notes, separator, history = _split_on_separator(text, len(PENDING))
    if any(_date_line_header(line) for line in notes.splitlines()):
        raise ValueError('Unreleased notes must not have a date')
    return notes, separator + history


def _history_version(value):
    """A published version tuple, including this repository's zero-padded components.

    1.1.03 is historical text. It is not a version info.json can record, and it is
    not rewritten. The newest section still has to be a canonical version.
    """
    try:
        return version_parts(value)
    except ValueError:
        if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
            raise ValueError('Expected a three-component numeric version') from None
        parts = tuple(int(part) for part in value.split('.'))
        if max(parts) > 65535 or parts == (0, 0, 0):
            raise ValueError('Version is outside Factorio limits')
        return parts


def validate_notes(text, expected):
    """Check the documented Factorio changelog grammar, including numbered history.

    The newest section is strict. Older sections keep published text this
    repository already shipped, including zero-padded versions such as 1.1.03
    and bullets that end with a space. Those lines are not rewritten.
    """
    normalized = _as_lf(text)
    if not normalized.startswith(SEPARATOR):
        raise ValueError('Changelog needs 99-dash section separators')
    sections = []
    rest = normalized
    while rest:
        if not rest.startswith(SEPARATOR):
            raise ValueError('Changelog needs 99-dash section separators')
        body, separator, tail = _split_on_separator(rest[len(SEPARATOR):])
        sections.append(body)
        rest = separator + tail if separator else ''
    if not sections:
        raise ValueError('Changelog needs 99-dash section separators')
    previous = None
    for index, section in enumerate(sections):
        legacy = index > 0
        lines = section.splitlines()
        if not lines or not lines[0].startswith('Version: '):
            raise ValueError('A version must immediately follow each separator')
        version_text = lines.pop(0)[9:]
        version = _history_version(version_text) if legacy else version_parts(version_text)
        if previous is None and version != version_parts(expected):
            raise ValueError('Changelog top version does not match info.json')
        if previous is not None and version >= previous:
            raise ValueError('Changelog versions must be unique and newest first')
        previous = version
        category, has_entry, has_date, entries_seen = None, False, False, set()
        pending, saw_entry = [], False

        def _remember_entry():
            """One entry is the bullet plus its continuations, matching collect()."""
            nonlocal saw_entry
            if not pending:
                return
            key = (category, tuple(pending))
            if key in entries_seen:
                raise ValueError('Duplicate changelog entry')
            entries_seen.add(key)
            pending.clear()
            saw_entry = True

        for line in lines:
            if not line:
                continue
            if _date_line_header(line):
                # Factorio accepts Date:2026-12-07 as well as Date: 2026-12-07.
                # A refresh replaces either form instead of adding a second header.
                # Blank headers (Date:, Date:   ) are cleaned on local retry, not whitespace errors.
                _remember_entry()
                if has_date:
                    raise ValueError('Duplicate changelog date')
                has_date = True
                if _date_line_value(line) is None:
                    if '\t' in line[5:]:
                        raise ValueError('Changelog contains tabs or trailing whitespace')
                    continue
                if '\t' in line or (not legacy and line.rstrip() != line):
                    raise ValueError('Changelog contains tabs or trailing whitespace')
                continue
            if '\t' in line or (not legacy and line.rstrip() != line):
                raise ValueError('Changelog contains tabs or trailing whitespace')
            elif re.fullmatch(r'  \S.*:', line):
                _remember_entry()
                category, has_entry = line[2:-1], False
            elif line.startswith('    - ') or line.startswith('      '):
                if category is None or (line.startswith('      ') and not has_entry):
                    raise ValueError('Changelog entry lacks a category or preceding entry')
                if line.startswith('    - '):
                    if not legacy and not line[6:].strip():
                        raise ValueError('Changelog entry is empty')
                    _remember_entry()
                pending.append(line)
                has_entry = True
            else:
                raise ValueError('Invalid changelog line')
        _remember_entry()
        if not legacy and not saw_entry:
            raise ValueError('Newest changelog section must contain entries')


def notes_dir(root, layout=None):
    return root / (layout or LAYOUT)['notes']


def fragment_files(directory):
    """Regular *.txt note files, or an empty list when the directory is absent."""
    # A dangling symlink does not exist. Reject it before that check.
    if directory.is_symlink():
        raise ValueError('changelog/unreleased must be a directory')
    if not directory.exists():
        return []
    if not directory.is_dir():
        raise ValueError('changelog/unreleased must be a directory')
    files = []
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        # Placeholder files keep the empty folder in git. They are not player notes.
        if path.name in {'README.md', '.gitkeep'}:
            continue
        if path.is_symlink() or not path.is_file() or path.suffix != '.txt':
            raise ValueError(f'Player notes must be .txt files in changelog/unreleased: {path.name}')
        files.append(path)
    return files


def released_history(text):
    """Return the published changelog, including its original newline bytes."""
    notes, _history = split_notes(_as_lf(text))
    if notes is not None:
        raise ValueError('Move player notes out of changelog.txt into changelog/unreleased/<name>.txt')
    return text


def collect_notes(directory):
    files = fragment_files(directory)
    if not files:
        return None
    return collect(files)


def load_pending(root, source, layout=None):
    layout = layout or LAYOUT
    if source is None:
        return collect_notes(notes_dir(root, layout)), released_history(_read_kept(root / layout['changelog']))
    source = Path(source)
    if source.is_symlink() or not source.is_dir():
        raise ValueError('--notes-from must be a directory')
    changelog = source / layout['changelog']
    if changelog.is_symlink() or not changelog.is_file():
        raise ValueError('--notes-from must contain changelog.txt')
    return collect_notes(source / layout['notes']), released_history(_read_kept(changelog))


def clear_fragments(root, layout=None):
    for path in fragment_files(notes_dir(root, layout)):
        path.unlink()


def _section_day(section):
    for line in section.splitlines():
        value = _date_line_value(line)
        if value is not None:
            return value
    return None


def _assert_newer(version, history, source, layout):
    """The release version must follow the published changelog. Older text is not relinted."""
    published = None
    normalized = _as_lf(history)
    if source is not None:
        info_path = Path(source) / layout['info']
        if info_path.is_file() and not info_path.is_symlink():
            published = json.loads(info_path.read_text())['version']
            validate_latest_section(history, published)
    if published is None:
        if not normalized.startswith(SEPARATOR):
            raise ValueError('Changelog must begin with the Factorio 99-dash separator')
        line = normalized[len(SEPARATOR):].split('\n', 1)[0]
        if not line.startswith('Version: '):
            raise ValueError('Published changelog must start with a version')
        published = line[len('Version: '):]
    if version_parts(version) <= version_parts(published):
        raise ValueError('Release version must be newer than the published changelog')


def read_info(root, layout=None):
    layout = layout or LAYOUT
    info = json.loads((root / layout['info']).read_text())
    version_parts(info['version'])
    if not re.fullmatch(r'[A-Za-z0-9_-]+', info['name']):
        raise ValueError('Invalid mod name')
    if 'date' in info:
        if not isinstance(info['date'], str) or date.fromisoformat(info['date']).isoformat() != info['date']:
            raise ValueError('info.json date must be YYYY-MM-DD')
    manifest = json.loads((root / layout['manifest']).read_text())
    recorded = (root / layout['version_file']).read_text().strip()
    if manifest.get('.') != info['version'] or recorded != info['version']:
        raise ValueError('Release version records must match info.json')
    return info


def _replace_text(path, text):
    """Write `text` beside `path`, then replace the file. A failed write leaves the original."""
    descriptor, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            mode = path.stat().st_mode & 0o777
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _info_indent(text):
    """The indent of the first nested line, or two spaces when the file shows none."""
    for line in text.splitlines():
        if not line.strip():
            continue
        prefix = line[:len(line) - len(line.lstrip(' \t'))]
        if not prefix:
            continue
        if set(prefix) == {' '}:
            return len(prefix)
        if set(prefix) == {'\t'}:
            return prefix
        break
    return 2


def _render_info(info, indent=2):
    if not isinstance(info, dict):
        raise ValueError('info.json must be a JSON object')
    return json.dumps(info, indent=indent, ensure_ascii=False) + '\n'


def write_info_date(root, day, layout=None):
    """Set info.json's top-level date, keeping every other field. The key sits after version."""
    if not _copyable_day(day):
        raise ValueError('info.json date must be YYYY-MM-DD')
    layout = layout or LAYOUT
    path = root / layout['info']
    original = path.read_text()
    info = json.loads(original)
    if not isinstance(info, dict):
        raise ValueError('info.json must be a JSON object')
    ordered = {}
    for key, value in info.items():
        if key == 'date':
            continue
        ordered[key] = value
        if key == 'version':
            ordered['date'] = day
    if 'date' not in ordered:
        ordered['date'] = day
    rendered = _render_info(ordered, _info_indent(original))
    if original != rendered:
        _replace_text(path, rendered)


def clear_info_date(root, layout=None):
    """Remove info.json's top-level date when a prepared section has none to copy."""
    layout = layout or LAYOUT
    path = root / layout['info']
    original = path.read_text()
    info = json.loads(original)
    if not isinstance(info, dict):
        raise ValueError('info.json must be a JSON object')
    if 'date' not in info:
        return
    rendered = _render_info({key: value for key, value in info.items() if key != 'date'}, _info_indent(original))
    if original != rendered:
        _replace_text(path, rendered)


def require_stable_dates(info, text):
    """A stable package's newest changelog date must be publishable.

    The newest section needs a Date line. A YYYY-MM-DD value must be a real
    calendar day and must equal info.json's date. Other date text Factorio
    accepts, such as 06. 12. 2026, stays in the changelog and must not be
    paired with an info.json date. Older sections are not rewritten or relinted.
    """
    normalized = _as_lf(text) if isinstance(text, str) else ''
    if not isinstance(text, str) or not normalized.startswith(SEPARATOR):
        raise ValueError('Changelog must begin with the Factorio 99-dash separator')
    section, _separator, _older = _split_on_separator(normalized[len(SEPARATOR):])
    dates = []
    date_headers = 0
    for line in section.splitlines():
        if not _date_line_header(line):
            continue
        date_headers += 1
        if date_headers > 1:
            raise ValueError('Duplicate changelog date')
        if not line.startswith('Date: '):
            raise ValueError('Stable release date header must use "Date: " spacing')
        value = _date_line_value(line)
        if value is None:
            continue
        if line != line.rstrip() or '\t' in line:
            raise ValueError('Changelog contains tabs or trailing whitespace')
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', value) and not _copyable_day(value):
            raise ValueError('Stable release date is not a real calendar day')
        dates.append(value)
    if date_headers == 0 or not dates:
        raise ValueError('Stable release newest changelog section has no date')
    stamped = dates[0]
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', stamped):
        if not _copyable_day(stamped):
            raise ValueError('Stable release date is not a real calendar day')
        if info.get('date') != stamped:
            raise ValueError('info.json date does not match the newest changelog section')
    elif 'date' in info:
        raise ValueError('info.json date does not match the newest changelog section')


def package_metadata(root, layout=None):
    """Read a stable package's committed info.json and changelog.

    Pending notes are packaged by tools/package.py, which leaves date out of the
    snapshot because that new section has no date.
    """
    layout = layout or LAYOUT
    info = read_info(root, layout)
    text = _read_kept(root / layout['changelog'])
    if collect_notes(notes_dir(root, layout)) is not None:
        raise ValueError('Finalize and remove player changelog fragments before building a release')
    require_stable_dates(info, text)
    return info, text


def _newest_version(history):
    normalized = _as_lf(history)
    if not normalized.startswith(SEPARATOR):
        raise ValueError('Changelog must begin with the Factorio 99-dash separator')
    line = normalized[len(SEPARATOR):].split('\n', 1)[0]
    if not line.startswith('Version: '):
        raise ValueError('Published changelog must start with a version')
    return line[len('Version: '):]


def _section_categories(body):
    """Category order and the original lines under each category."""
    order = []
    grouped = {}
    current = None
    for line in body.splitlines():
        if not line:
            continue
        if line.startswith('  ') and line.endswith(':') and not line.startswith('   '):
            current = line[2:-1]
            if current not in grouped:
                order.append(current)
                grouped[current] = []
            continue
        if current is None:
            raise ValueError('Changelog section must start with a category')
        grouped[current].append(line)
    return order, grouped


def _render_categories(order, grouped):
    return ''.join(
        f'  {name}:\n' + '\n'.join(grouped[name]) + '\n' for name in order if grouped[name]
    )


def _logical_entries(lines):
    """Group a bullet with its continuation lines. Other lines stand alone."""
    entries = []
    current = None
    for line in lines:
        if re.match(r'    - \S', line):
            if current:
                entries.append(tuple(current))
            current = [line]
        elif current is not None and re.match(r'      \S', line):
            current.append(line)
        else:
            if current:
                entries.append(tuple(current))
                current = None
            if line:
                entries.append((line,))
    if current:
        entries.append(tuple(current))
    return entries


def _merge_section_body(section, notes):
    """Keep the pending section's lines. Fragment lines join the matching category."""
    lines = section.splitlines()
    if not lines or not lines[0].startswith('Version: '):
        raise ValueError('Published changelog must start with a version')
    body_lines = []
    skipped_date = False
    for line in lines[1:]:
        if not skipped_date and _date_line_header(line):
            skipped_date = True
            continue
        body_lines.append(line)
    order, grouped = _section_categories('\n'.join(body_lines) + ('\n' if body_lines else ''))
    if notes and notes.strip():
        extra_order, extra = _section_categories(notes)
        for name in extra_order:
            seen = set(_logical_entries(grouped.get(name, [])))
            for entry in _logical_entries(extra[name]):
                if entry in seen:
                    label = entry[0][6:] if entry[0].startswith('    - ') else entry[0]
                    raise ValueError(f'Duplicate changelog line in {name}: {label}')
                grouped.setdefault(name, []).extend(entry)
                seen.add(entry)
            if name not in order:
                order.append(name)
    return lines[0], _render_categories(order, grouped)


def _section_slice(text):
    """The newest section, and the unchanged bytes from the next separator on."""
    if _LINE_SEPARATOR.match(text) is None:
        raise ValueError('Changelog must begin with the Factorio 99-dash separator')
    second = _LINE_SEPARATOR.search(text, _LINE_SEPARATOR.match(text).end())
    if second is None:
        return text, ''
    return text[:second.start()], text[second.start():]


def _reject_unspaced_date_headers(section):
    """Stable packaging requires Factorio's spaced `Date: ` header form."""
    for line in section.splitlines():
        if not _date_line_header(line):
            continue
        if _date_line_value(line) is None:
            continue
        if not line.startswith('Date: '):
            raise ValueError('Stable release date header must use "Date: " spacing')


def _strip_blank_pending_date(head):
    """Remove a blank `Date:` header from the newest section."""
    match = re.search(r'(?m)^Date:[^\r\n]*(?:\r?\n)?', head)
    if match is None:
        return head
    line_end = match.end()
    line = head[match.start():line_end].splitlines()[0]
    if _date_line_value(line) is not None:
        return head
    return head[:match.start()] + head[line_end:]


def _replace_pending_date(head, day):
    """Replace the newest section's Date line. Every other byte in `head` stays."""
    # Do not let `.` consume a carriage return, or a CRLF date line becomes LF.
    match = re.search(r'(?m)^Date:[^\r\n]*', head)
    if match:
        return head[:match.start()] + f'Date: {day}' + head[match.end():]
    version = re.search(r'(?m)^Version:[^\r\n]*', head)
    if version is None:
        raise ValueError('Published changelog must start with a version')
    newline = head.find('\n', version.end())
    if newline < 0:
        return head + f'\nDate: {day}\n'
    return head[:newline + 1] + f'Date: {day}\n' + head[newline + 1:]


def _commit_changelog_and_info(path, text, write_info):
    """Replace the changelog, then update info.json. Restore the changelog if info.json fails."""
    original = _read_kept(path)
    _replace_text(path, text)
    try:
        write_info()
    except Exception:
        _replace_text(path, original)
        raise


def stamp_current_section(text, notes, day):
    """Replace only the newest section's date, and fold `notes` into that section.

    Bytes from the second 99-dash separator onward are copied through unchanged.
    With no new notes, the newest section's other bytes stay too. Used when the
    release version is already that committed section.
    """
    head, older = _section_slice(text)
    if not notes or not str(notes).strip():
        return _replace_pending_date(head, day) + older
    normalized = _as_lf(head)
    section = normalized[len(SEPARATOR):] if normalized.startswith(SEPARATOR) else normalized
    version_line, body = _merge_section_body(section, notes)
    if _as_lf(head).endswith('\n\n') and not body.endswith('\n\n'):
        body += '\n'
    return SEPARATOR + version_line + '\n' + f'Date: {day}\n' + body + older


def _commit_validated_notes(path, text, info, write_info, root, layout):
    """Apply the package grammar before replacing either file or deleting fragments.

    A rejection leaves changelog.txt, info.json, and the note files as they were.
    """
    validate_notes(text, info['version'])
    _replace_text(path, text)
    write_info()
    clear_fragments(root, layout)


def _release_please_config_root(root):
    """The checkout root whose Release Please config and tags define a release."""
    root = Path(root)
    top = _git(root, 'rev-parse', '--show-toplevel')
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip())
    return root


def _release_please_package_key(root):
    """Release Please ``packages`` key for a nested ``--root`` path."""
    root = Path(root).resolve()
    config_root = _release_please_config_root(root).resolve()
    try:
        rel = root.relative_to(config_root)
    except ValueError:
        return '.'
    if not rel.parts:
        return '.'
    return rel.as_posix()


def _git_metadata_on_path(path):
    """True when `path` or a parent directory holds git metadata."""
    current = Path(path).resolve()
    while True:
        git_entry = current / '.git'
        if git_entry.is_symlink() or git_entry.exists():
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent


def release_tag(root, version):
    """The tag Release Please would publish for `version`.

    This repository's config sets include-component-in-tag to false, so a simple
    release tag is v<version>, the same form as the release workflow. A package
    entry inherits a missing include-component-in-tag flag from the top level.
    Config is read from the enclosing checkout root so a nested ``--root`` still
    matches release tags.
    """
    tag = f'v{version}'
    config_path = _release_please_config_root(root) / '.github' / 'release-please-config.json'
    if not config_path.is_file():
        return tag
    config = json.loads(config_path.read_text())
    if not isinstance(config, dict):
        raise ValueError('release-please config must be a JSON object')
    packages = config.get('packages')
    package_key = _release_please_package_key(root)
    package = packages.get(package_key) if isinstance(packages, dict) else None
    if package is None and isinstance(packages, dict) and package_key != '.':
        package = packages.get('.')
    include = None
    if isinstance(package, dict):
        include = package.get('include-component-in-tag')
    if include is None:
        include = config.get('include-component-in-tag')
    component = package.get('component') if isinstance(package, dict) else None
    if include is False:
        return tag
    if include is not True:
        # Release Please includes the component in the tag when one is set and the
        # flag is omitted at both levels. Only an explicit false keeps v<version>.
        if include is None and isinstance(component, str) and component.strip():
            include = True
        else:
            return tag
    if not isinstance(component, str) or not component.strip() or re.search(r'\s', component):
        raise ValueError('release-please include-component-in-tag needs a component name')
    tag_separator = config.get('tag-separator', '-')
    if isinstance(package, dict):
        package_separator = package.get('tag-separator')
        if package_separator is not None:
            tag_separator = package_separator
    return f'{component.strip()}{tag_separator}v{version}'


def _git(root, *args, timeout=None):
    argv = ('git',) + args
    if shutil.which('git') is None:
        return _GitRun(argv, 127, '', 'git executable not found')
    run_kw = {'cwd': root, 'capture_output': True, 'text': True, 'timeout': timeout}
    if args == ('rev-parse', '--show-toplevel'):
        try:
            completed = subprocess.run(('git', 'rev-parse', '--show-toplevel'), **run_kw)
        except subprocess.TimeoutExpired:
            return _GitRun(('git', 'rev-parse', '--show-toplevel'), 124, '', 'git command timed out')
        return _GitRun(completed.args, completed.returncode, completed.stdout, completed.stderr)
    if args == ('remote',):
        try:
            completed = subprocess.run(('git', 'remote'), **run_kw)
        except subprocess.TimeoutExpired:
            return _GitRun(('git', 'remote'), 124, '', 'git command timed out')
        return _GitRun(completed.args, completed.returncode, completed.stdout, completed.stderr)
    if args == ('rev-parse', '--is-inside-work-tree'):
        try:
            completed = subprocess.run(('git', 'rev-parse', '--is-inside-work-tree'), **run_kw)
        except subprocess.TimeoutExpired:
            return _GitRun(('git', 'rev-parse', '--is-inside-work-tree'), 124, '', 'git command timed out')
        return _GitRun(completed.args, completed.returncode, completed.stdout, completed.stderr)
    if len(args) == 4 and args[:3] == ('show-ref', '--verify', '--quiet'):
        ref = args[3]
        if not _TAG_REF_RE.fullmatch(ref):
            return _GitRun(argv, 128, '', 'invalid tag ref')
        try:
            completed = subprocess.run(('git', 'show-ref', '--verify', '--quiet', ref), **run_kw)
        except subprocess.TimeoutExpired:
            return _GitRun(('git', 'show-ref', '--verify', '--quiet', ref), 124, '', 'git command timed out')
        return _GitRun(completed.args, completed.returncode, completed.stdout, completed.stderr)
    if len(args) == 4 and args[:3] == ('ls-remote', '--exit-code', 'origin'):
        ref = args[3]
        if not _TAG_REF_RE.fullmatch(ref):
            return _GitRun(argv, 128, '', 'invalid tag ref')
        try:
            completed = subprocess.run(('git', 'ls-remote', '--exit-code', 'origin', ref), **run_kw)
        except subprocess.TimeoutExpired:
            return _GitRun(('git', 'ls-remote', '--exit-code', 'origin', ref), 124, '', 'git command timed out')
        return _GitRun(completed.args, completed.returncode, completed.stdout, completed.stderr)
    return _GitRun(argv, 1, '', 'unsupported git invocation')


def _origin_configured(root):
    listed = _git(root, 'remote')
    if listed.returncode != 0:
        raise ValueError('Could not list git remotes')
    return 'origin' in listed.stdout.split()


def _refuse_released_restamp(root, version, *, require_git=True):
    """Refuse to stamp a version that already has a release tag.

    The release workflow never passes --date. A directory with no git metadata has
    no tag to check unless an explicit ``--date`` restamp was requested.
    A nested ``--root`` inside a work tree still sees local and remote tags.
    """
    if shutil.which('git') is None:
        if require_git or _git_metadata_on_path(root):
            raise ValueError('git is required for a local --date restamp')
        return
    inside = _git(root, 'rev-parse', '--is-inside-work-tree')
    if inside.returncode != 0:
        if _git_metadata_on_path(root):
            raise ValueError('Could not read this checkout as a git work tree; --date cannot restamp')
        return
    if inside.stdout.strip() != 'true':
        return
    tag = release_tag(root, version)
    ref = f'refs/tags/{tag}'
    local = _git(root, 'show-ref', '--verify', '--quiet', ref)
    if local.returncode == 0:
        raise ValueError(
            f'Release tag {tag} already exists; --date cannot restamp a version that has been released'
        )
    if local.returncode != 1:
        raise ValueError(f'Could not check local release tag {tag}')
    if not _origin_configured(root):
        return
    remote = _git(root, 'ls-remote', '--exit-code', 'origin', ref, timeout=_GIT_REMOTE_TIMEOUT)
    if remote.returncode == 124:
        raise ValueError(f'Could not check origin for release tag {tag}')
    if remote.returncode == 2:
        return
    if remote.returncode == 0:
        for line in remote.stdout.splitlines():
            found = line.split('\t', 1)[1] if '\t' in line else ''
            if found == ref or found == ref + '^{}':
                raise ValueError(
                    f'Release tag {tag} exists on origin; --date cannot restamp a version that has been released'
                )
        raise ValueError(f'Could not check origin for release tag {tag}')
    if (remote.returncode == 128
            and 'does not appear to be a git repository' in remote.stderr
            and not _origin_configured(root)):
        return
    raise ValueError(f'Could not check origin for release tag {tag}')


def finalize(root, day=None, source=None, now=None, layout=None):
    """Write the pending section. `day` wins; otherwise `now` (or the current instant) supplies the configured day."""
    layout = layout or LAYOUT
    root = Path(root)
    info = read_info(root, layout)
    explicit_day = day is not None
    # fromisoformat accepts ISO week dates and YYYYMMDD, then isoformat rewrites
    # them. 2026-W01-1 would otherwise become 2025-12-29.
    if day is None:
        day = pacific_today(now, layout['timezone'])
    elif not _copyable_day(day):
        raise ValueError('Release day must be YYYY-MM-DD')
    if explicit_day:
        _refuse_released_restamp(root, info['version'], require_git=True)
    path = root / layout['changelog']
    text = _read_kept(path)
    normalized = _as_lf(text)
    header = SEPARATOR + f'Version: {info["version"]}\n'
    notes, history = load_pending(root, source, layout)
    fragment_files(notes_dir(root, layout))  # Reject a symlink note directory before writing.
    if source is None and notes is None and normalized.startswith(header):
        if explicit_day:
            # `--date` wins over a date already written on the pending section.
            _commit_validated_notes(
                path, stamp_current_section(text, None, day), info,
                lambda: write_info_date(root, day, layout), root, layout)
            return
        # A retry with no explicit day copies a prepared YYYY-MM-DD into info.json
        # and does not pick a new day. Any other date text stays in the changelog.
        # A stale info.json date is removed so packaging agrees. The changelog
        # bytes stay, but they still have to be publishable before info.json changes.
        validate_notes(text, info['version'])
        section, _separator, _older = _split_on_separator(normalized[len(header):])
        stamped = _section_day(section)
        _reject_unspaced_date_headers(section)
        if _copyable_day(stamped):
            write_info_date(root, stamped, layout)
        else:
            head, older = _section_slice(text)
            cleaned = _strip_blank_pending_date(head)
            if cleaned != head:
                _commit_changelog_and_info(
                    path, cleaned + older, lambda: clear_info_date(root, layout))
            else:
                clear_info_date(root, layout)
        clear_fragments(root, layout)
        return
    # PFW already committed the pending section (0.5.1). A refresh stamps that
    # section in place and folds fragments into it. Older section bytes stay put.
    # A newer release version still prepends, which is the shared Engines path below.
    if source is not None and _newest_version(history) == info['version']:
        _refuse_released_restamp(root, info['version'], require_git=False)
        _commit_validated_notes(
            path, stamp_current_section(history, notes, day), info,
            lambda: write_info_date(root, day, layout), root, layout)
        return
    # An explicit source is authoritative, including when its last note was withdrawn.
    # `history` is every older section, unchanged. Only this newest section gets `day`.
    _assert_newer(info['version'], history, source, layout)
    _refuse_released_restamp(root, info['version'], require_git=False)
    body = notes if notes and notes.strip() else '  Info:\n    - No player-facing changes.\n'
    result = header + f'Date: {day}\n' + body + history
    _commit_validated_notes(
        path, result, info, lambda: write_info_date(root, day, layout), root, layout)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=ROOT, help='Mod repository root')
    parser.add_argument('--date', help='Release day YYYY-MM-DD. Default: today in the configured timezone')
    parser.add_argument('--now', help='Timezone-aware ISO-8601 instant used when --date is omitted')
    parser.add_argument('--notes-from', type=Path,
                        help='Directory with the trusted changelog and unreleased note files')
    parser.add_argument('--config', type=Path, help='JSON overrides for paths and timezone')
    args = parser.parse_args()
    layout = load_layout(args.config) if args.config is not None else LAYOUT
    instant = None
    if args.now is not None:
        instant = datetime.fromisoformat(args.now.replace('Z', '+00:00'))
        if instant.tzinfo is None or instant.utcoffset() is None:
            raise SystemExit('--now must include a timezone offset')
    finalize(args.root, args.date, args.notes_from, now=instant, layout=layout)
