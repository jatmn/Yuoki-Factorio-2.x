#!/usr/bin/env python3
"""Validate pending Factorio notes against the shared changelog fragment rules."""
import argparse
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess

from package import ROOT, release_source

SEPARATOR = '-' * 99 + '\n'
FRAGMENTS = 'changelog/unreleased'
NO_CHANGES = '  Info:\n    - No player-facing changes.\n'
CATEGORY_ORDER = (
    'Major Features', 'Features', 'Minor Features', 'Graphics', 'Sounds', 'Optimizations',
    'Balancing', 'Combat Balancing', 'Circuit Network', 'Changes', 'Bugfixes', 'Modding',
    'Scripting', 'Gui', 'Control', 'Translation', 'Debug', 'Ease of use', 'Info', 'Locale',
    'Compatibility',
)


def git(root, *args):
    return subprocess.check_output(['git', *args], cwd=root)


def split_changelog(text):
    if not text.startswith(SEPARATOR):
        raise ValueError('Changelog must begin with the Factorio 99-dash separator')
    start = len(SEPARATOR)
    following = re.search(r'^-{99}\n', text[start:], re.MULTILINE)
    end = start + following.start() if following else len(text)
    return text[start:end], text[end:]


def notes_for_version(text, version):
    section, _ = split_changelog(text)
    lines = section.splitlines()
    if not lines or lines[0] != f'Version: {version}':
        raise ValueError('Newest changelog section must match the release version')
    if any(line.startswith('Version:') for line in lines[1:]):
        raise ValueError('Newest changelog section contains another Version header; check separators')
    if not any(line.startswith('    - ') and line[6:].strip() for line in lines):
        raise ValueError('Newest changelog section must contain entries')
    return section


def read_version():
    return json.loads(release_source('info.json').read_bytes())['version']


def _read_regular(path, label):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f'{label} must be a regular file')
    return path.read_text(encoding='utf-8')


def agreed_version(root, layout):
    """Return the release version once info.json, the manifest and the version file agree."""
    root = Path(root)
    info = json.loads(_read_regular(root / layout['info'], layout['info']))
    version = info['version']
    manifest = json.loads(_read_regular(root / layout['manifest'], layout['manifest']))
    recorded = _read_regular(root / layout['version_file'], layout['version_file']).strip()
    if not (version == manifest.get('.') == recorded):
        raise ValueError('info.json, Release Please manifest and version file must agree')
    return version


def fragment_paths(root=None, notes=FRAGMENTS):
    root = Path(ROOT if root is None else root)
    entries = git(root, 'ls-files', '--stage', '-z', '--', notes)
    for entry in filter(None, entries.split(b'\0')):
        metadata, entry = entry.split(b'\t', 1)
        path = os.fsdecode(entry)
        if not metadata.startswith(b'100644 '):
            raise ValueError(f'Player note must be a non-executable regular file: {path}')
        note = PurePosixPath(path)
        # Placeholders keep the empty folder in git. They are not player notes.
        if note.name in {'README.md', '.gitkeep'}:
            continue
        if note.parent.as_posix() != notes or note.suffix != '.txt':
            raise ValueError(f'Expected {notes}/<name>.txt: {path}')
        yield path


def snapshot_notes(directory):
    """Regular *.txt note files in a --notes-from snapshot, or nothing when the directory is absent."""
    directory = Path(directory)
    if not directory.exists():
        return []
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('changelog/unreleased must be a directory')
    files = []
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        if path.name in {'README.md', '.gitkeep'}:
            continue
        if path.is_symlink() or not path.is_file() or path.suffix != '.txt':
            raise ValueError(f'Player notes must be .txt files in changelog/unreleased: {path.name}')
        files.append(path)
    return files


def collect_fragments(paths, read, entries):
    for path in paths:
        text = read(path)
        if not text.endswith('\n'):
            raise ValueError(f'{path}: end the file with a newline')
        category, has_entry = None, False
        for number, line in enumerate(text.splitlines(), 1):
            if not line:
                continue
            if '\t' not in line and line == line.rstrip():
                if re.fullmatch(r'  \S.*:', line) and (category is None or has_entry):
                    category, has_entry = line, False
                    entries.setdefault(category, {})
                    continue
                if category and (line.startswith('    - ') or (has_entry and line.startswith('      '))):
                    if line[6:] in entries[category]:
                        raise ValueError(f'{path}:{number}: duplicate entry in {category.strip()}')
                    entries[category][line[6:]] = line
                    has_entry = True
                    continue
            raise ValueError(f'{path}:{number}: expected a Factorio category, bullet or continuation')
        if not has_entry:
            raise ValueError(f'{path}: each category needs a player-facing entry')


def check():
    notes_for_version(release_source('changelog.txt').read_bytes().decode('utf-8'), read_version())
    paths = [Path(ROOT) / relative for relative in fragment_paths()]
    if paths:
        from changelog import collect
        collect(paths)


def category_order(category):
    name = category[2:-1]
    return CATEGORY_ORDER.index(name) if name in CATEGORY_ORDER else len(CATEGORY_ORDER), name


def compose(root, source, layout):
    """Return the pending note body and the unchanged older changelog sections.

    root is the release checkout (the version being published). source, when set,
    is the trusted main snapshot: changelog, note files, info.json and the manifest.
    The body has no Version or Date header. history is every older section, copied
    through unchanged, including sections that were published without a date.
    """
    root = Path(root)
    version = agreed_version(root, layout)
    source_root = root if source is None else Path(source)
    if source is not None:
        if source_root.is_symlink() or not source_root.is_dir():
            raise ValueError('--notes-from must be a directory')
        for relative in (layout['changelog'], layout['info'], layout['manifest']):
            _read_regular(source_root / relative, f'--notes-from {relative}')

    entries = {}
    history = _read_regular(source_root / layout['changelog'], layout['changelog'])
    prior_version = json.loads(_read_regular(source_root / layout['info'], layout['info']))['version']
    published = json.loads(_read_regular(source_root / layout['manifest'], layout['manifest'])).get('.')
    # Abandonment rolls back the manifest but keeps the failed release notes.
    # With no published tag, a failed first proposal is replaced at the same version.
    abandoned = prior_version == version if published is None else published != prior_version
    if abandoned:
        failed_notes = notes_for_version(history, prior_version)
        _, history = split_changelog(history)
        body = ''.join(line for line in failed_notes.splitlines(keepends=True)
                       if not line.startswith(('Version: ', 'Date: ')))
        if body != NO_CHANGES:
            collect_fragments(['abandoned release notes'], lambda _: body, entries)
    if history:
        most_recent, _ = split_changelog(history)
        if tuple(map(int, version.split('.'))) <= tuple(map(int, most_recent.splitlines()[0][9:].split('.'))):
            raise ValueError('The proposed version must be newer than the changelog history')

    if source is None:
        paths = list(fragment_paths(root, layout['notes']))
        collect_fragments(paths, lambda path: _read_regular(root / path, path), entries)
    else:
        files = snapshot_notes(source_root / layout['notes'])
        collect_fragments(files, lambda path: _read_regular(path, path.name), entries)
    body = ''.join(category + '\n' + '\n'.join(entries[category].values()) + '\n'
                   for category in sorted(entries, key=category_order))
    return body, history


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', required=True)
    parser.parse_args()
    check()
