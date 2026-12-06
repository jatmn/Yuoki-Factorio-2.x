#!/usr/bin/env python3
"""Validate pending Factorio notes and assemble them on the release branch."""
import argparse
from datetime import date, datetime, timezone
import json
import os
from pathlib import PurePosixPath
import re
import subprocess

from package import ROOT, release_source

SEPARATOR = '-' * 99 + '\n'
FRAGMENTS = 'changelog/unreleased'
MANIFEST = '.github/.release-please-manifest.json'
NO_CHANGES = '  Info:\n    - No player-facing changes.\n'
CATEGORY_ORDER = (
    'Major Features', 'Features', 'Minor Features', 'Graphics', 'Sounds', 'Optimizations',
    'Balancing', 'Combat Balancing', 'Circuit Network', 'Changes', 'Bugfixes', 'Modding',
    'Scripting', 'Gui', 'Control', 'Translation', 'Debug', 'Ease of use', 'Info', 'Locale',
    'Compatibility',
)


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT)


def read_at(commit, path):
    return git('show', f'{commit}:{path}').decode('utf-8')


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


def fragment_paths(commit=None):
    if commit is None:
        entries = git('ls-files', '--stage', '-z', '--', FRAGMENTS)
    else:
        entries = git('ls-tree', '-r', '-z', commit, '--', FRAGMENTS)
    for entry in filter(None, entries.split(b'\0')):
        metadata, entry = entry.split(b'\t', 1)
        path = os.fsdecode(entry)
        if not metadata.startswith(b'100644 '):
            raise ValueError(f'Player note must be a non-executable regular file: {path}')
        note = PurePosixPath(path)
        if note.parent.as_posix() != FRAGMENTS or note.suffix != '.txt':
            raise ValueError(f'Expected {FRAGMENTS}/<name>.txt: {path}')
        yield path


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
    collect_fragments(fragment_paths(), lambda path: release_source(path).read_text(), {})


def category_order(category):
    name = category[2:-1]
    return CATEGORY_ORDER.index(name) if name in CATEGORY_ORDER else len(CATEGORY_ORDER), name


def finalize(base, previous, day):
    metadata = release_source('info.json')
    info = json.loads(metadata.read_bytes())
    version = info['version']
    if not (version == json.loads(release_source(MANIFEST).read_bytes()).get('.') ==
            release_source('.github/version.txt').read_text().strip()):
        raise ValueError('info.json, Release Please manifest and version file must agree')
    day = date.fromisoformat(day).isoformat()
    changelog = release_source('changelog.txt')
    old = read_at(previous, 'changelog.txt') if previous else changelog.read_bytes().decode('utf-8')
    section, _ = split_changelog(old)
    if section.startswith(f'Version: {version}\n'):
        dates = [line[6:] for line in section.splitlines() if line.startswith('Date: ')]
        if dates:
            day = date.fromisoformat(dates[0]).isoformat()

    entries = {}
    history = read_at(base, 'changelog.txt')
    prior_version = json.loads(read_at(base, 'info.json'))['version']
    published = json.loads(read_at(base, MANIFEST)).get('.')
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

    collect_fragments(fragment_paths(base), lambda path: read_at(base, path), entries)
    body = ''.join(category + '\n' + '\n'.join(entries[category].values()) + '\n'
                   for category in sorted(entries, key=category_order))
    text = f'{SEPARATOR}Version: {version}\nDate: {day}\n{body or NO_CHANGES}{history}'
    notes_for_version(text, version)
    consumed = [release_source(path) for path in fragment_paths()]
    changelog.write_bytes(text.encode('utf-8'))
    if info.get('date') != day:
        info['date'] = day
        metadata.write_text(json.dumps(info, ensure_ascii=False, indent='\t') + '\n', encoding='utf-8')
    for path in consumed:
        path.unlink()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--finalize-from', metavar='MAIN_SHA')
    parser.add_argument('--previous-head', default='')
    parser.add_argument('--date', default=datetime.now(timezone.utc).date().isoformat())
    args = parser.parse_args()
    if args.check:
        check()
    else:
        finalize(args.finalize_from, args.previous_head, args.date)
