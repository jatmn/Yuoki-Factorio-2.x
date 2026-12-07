#!/usr/bin/env python3
"""Stamp the pending Factorio release date.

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

Yuoki assembles the note text with tools/release_changelog.py, including notes
carried forward from an abandoned release. The stamp, the clock, and this
command line match the shared Factorio release tool.
"""
import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo

from release_changelog import (
    NO_CHANGES, SEPARATOR, agreed_version, compose, fragment_paths, notes_for_version, split_changelog,
)

ROOT = Path(__file__).resolve().parents[1]
# Release Please's simple manifest layout. A copied repo can replace these.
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
        overrides = json.loads(Path(path).read_text(encoding='utf-8'))
        if not isinstance(overrides, dict):
            raise ValueError('Release metadata config must be a JSON object')
        unknown = sorted(set(overrides) - set(DEFAULT_CONFIG))
        if unknown:
            raise ValueError('Unknown release metadata setting: ' + ', '.join(unknown))
        layout.update(overrides)
    for key in ('info', 'changelog', 'notes', 'version_file', 'manifest'):
        value = layout[key]
        if not isinstance(value, str) or not value or Path(value).is_absolute() or '..' in Path(value).parts:
            raise ValueError(f'Release metadata path must stay inside the repository: {key}')
    if not isinstance(layout['timezone'], str) or not layout['timezone']:
        raise ValueError('Release metadata timezone must be a zone name')
    ZoneInfo(layout['timezone'])
    return layout


LAYOUT = load_layout()


def iso_day(value):
    """A real YYYY-MM-DD day, or None for any other Factorio date text.

    Compact text such as 20310203 and an impossible day such as 2031-02-31 are
    not copied into info.json. The changelog keeps that text as written.
    """
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return value if parsed.isoformat() == value else None


def pacific_today(now=None, zone=None):
    """YYYY-MM-DD for an aware instant. The default zone is America/Los_Angeles."""
    if now is None:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('Clock instant must be timezone-aware')
    return now.astimezone(ZoneInfo(zone or LAYOUT['timezone'])).date().isoformat()


def _replace_text(path, text):
    """Write text beside path, then replace the file. A failed write leaves the original."""
    path = Path(path)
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


def _render_info(path, info):
    """Render info.json without reformatting a tab-indented file."""
    existing = path.read_text(encoding='utf-8') if path.exists() else ''
    indent = '\t' if existing.startswith('{\n\t') else 2
    return json.dumps(info, indent=indent, ensure_ascii=False) + '\n'


def write_info_date(root, day, layout=None):
    """Set info.json's top-level date, keeping every other field. The key sits after version."""
    layout = layout or LAYOUT
    path = Path(root) / layout['info']
    info = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(info, dict):
        raise ValueError('info.json must be a JSON object')
    if iso_day(day) is None:
        raise ValueError('info.json date must be YYYY-MM-DD')
    ordered = {}
    for key, value in info.items():
        if key == 'date':
            continue
        ordered[key] = value
        if key == 'version':
            ordered['date'] = day
    if 'date' not in ordered:
        ordered['date'] = day
    rendered = _render_info(path, ordered)
    if path.read_text(encoding='utf-8') != rendered:
        _replace_text(path, rendered)


def clear_info_date(root, layout=None):
    """Remove a stale top-level date. Every other info.json field stays."""
    layout = layout or LAYOUT
    path = Path(root) / layout['info']
    info = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(info, dict):
        raise ValueError('info.json must be a JSON object')
    if 'date' not in info:
        return
    rendered = _render_info(path, {key: value for key, value in info.items() if key != 'date'})
    if path.read_text(encoding='utf-8') != rendered:
        _replace_text(path, rendered)


def require_stable_dates(info, changelog_text):
    """Require a stable package's info.json date to agree with its newest section.

    Only that newest section is read. Older sections keep whatever they were
    published with, including no date at all. An undated newest section cannot
    be published. A Date line with no text is undated. A real YYYY-MM-DD newest
    date must be present in info.json. Text that looks like YYYY-MM-DD but is
    not a calendar day, such as 2026-02-30, cannot be published. Another
    Factorio date such as 30. 10. 2026 stays on the changelog and does not
    require info.json to gain a date; a different info.json date is still a
    mismatch.
    """
    section, _ = split_changelog(changelog_text)
    stamped = next((line[6:] for line in section.splitlines() if line.startswith('Date: ')), None)
    if stamped is None or not stamped.strip():
        raise ValueError('Stable release newest changelog section has no date')
    stamped = stamped.strip()
    recorded = info.get('date') if isinstance(info, dict) else None
    if isinstance(stamped, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', stamped):
        if iso_day(stamped) is None:
            raise ValueError('Stable release date is not a real calendar day')
        if recorded != stamped:
            raise ValueError('info.json date does not match the newest changelog section')
        return
    if recorded is not None and recorded != stamped:
        raise ValueError('info.json date does not match the newest changelog section')


def _consume(root, layout):
    for relative in fragment_paths(root, layout['notes']):
        path = Path(root) / relative
        if path.is_symlink():
            raise ValueError(f'Player note must be a regular file: {relative}')
        if path.is_file():
            path.unlink()


def finalize(root, day=None, source=None, now=None, layout=None):
    """Write the pending section. `day` wins; otherwise `now` (or the current instant) supplies the configured day."""
    root = Path(root)
    layout = layout or LAYOUT
    day = pacific_today(now, layout['timezone']) if day is None else date.fromisoformat(day).isoformat()
    version = agreed_version(root, layout)
    path = root / layout['changelog']
    current = path.read_text(encoding='utf-8')
    header = SEPARATOR + f'Version: {version}\n'
    pending = list(fragment_paths(root, layout['notes']))
    if source is None and not pending and current.startswith(header):
        notes_for_version(current, version)
        # A retry copies a YYYY-MM-DD day into info.json and does not pick a new one.
        # Any other date text stays on the changelog. A leftover info.json date is removed.
        section = current[len(header):].split(SEPARATOR)[0]
        stamped = next((line[6:] for line in section.splitlines() if line.startswith('Date: ')), None)
        if iso_day(stamped):
            write_info_date(root, stamped, layout)
        else:
            clear_info_date(root, layout)
        return
    body, history = compose(root, source, layout)
    # `history` is every older section. Only this newest section gets `day`.
    result = header + f'Date: {day}\n' + (body or NO_CHANGES) + history
    notes_for_version(result, version)
    _replace_text(path, result)
    write_info_date(root, day, layout)
    _consume(root, layout)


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
