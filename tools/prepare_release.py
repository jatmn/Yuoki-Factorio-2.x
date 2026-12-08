#!/usr/bin/env python3
"""Check release versions and the player changelog, then build the installable ZIP."""
import argparse
import json
from pathlib import Path
import re

from package import ROOT, pack, release_source
from release_changelog import notes_for_version
from release_metadata import fragment_files, notes_dir, require_stable_dates, validate_notes
from validate_package import validate


def prepare(tag, output):
    if not re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag):
        raise ValueError('Release tag must be vMAJOR.MINOR.PATCH')
    version = tag[1:]
    if any(int(part) > 65535 for part in version.split('.')) or version == '0.0.0':
        raise ValueError('Release version is outside Factorio limits')
    info = json.loads(release_source('info.json').read_text())
    manifest = json.loads(release_source('.github/.release-please-manifest.json').read_text())
    if not (info['version'] == manifest.get('.') ==
            release_source('.github/version.txt').read_text().strip() == version):
        raise ValueError('Tag, info.json, Release Please manifest and version file must agree')
    if info['factorio_version'] != '2.1':
        raise ValueError('This release workflow targets Factorio 2.1')

    changelog = release_source('changelog.txt').read_text()
    notes_for_version(changelog, version)
    validate_notes(changelog, version)
    # Only the newest section must carry a date. Older released sections, including
    # 1.3.2 and 1.3.3, are left as published.
    require_stable_dates(info, changelog)
    if fragment_files(notes_dir(ROOT)):
        raise ValueError('Finalize and remove player changelog fragments before building a release')
    output.mkdir(parents=True, exist_ok=True)
    archive = pack(output)
    validate(output)
    return archive


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tag', required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'build/dist')
    args = parser.parse_args()
    prepare(args.tag, args.output)
