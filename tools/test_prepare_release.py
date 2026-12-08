#!/usr/bin/env python3
"""Exercise release preparation through its CLI and the real ZIP tools."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
from unittest.mock import patch
import unittest
import zipfile

from release_metadata import LAYOUT, SEPARATOR, finalize, pacific_today, require_stable_dates
from test_package import PackageSourceTests
from test_ci_changes import workflow_block


def _run_real_changelog_history_check(root):
    """History lint CI runs on the repo tree; version comes from the changelog top."""
    from release_metadata import _newest_version, validate_notes
    text = (root / 'changelog.txt').read_text()
    validate_notes(text, _newest_version(text))
    return text


class ReleaseTests(unittest.TestCase):
    git = PackageSourceTests.git

    def setUp(self):
        PackageSourceTests.setUp(self)
        for tool in ('prepare_release.py', 'changelog.py', 'release_changelog.py',
                     'release_metadata.py', 'release-metadata.json'):
            shutil.copy(Path(__file__).with_name(tool), self.root / 'tools')
        info = json.loads((self.root / 'info.json').read_text())
        info.pop('date', None)
        info.update(version='1.3.1', factorio_version='2.1', dependencies=['base >= 2.1.20'])
        (self.root / 'info.json').write_text(json.dumps(info))
        (self.root / '.github').mkdir()
        (self.root / '.github/.release-please-manifest.json').write_text('{".": "1.3.1"}\n')
        (self.root / '.github/version.txt').write_text('1.3.1\n')
        self.notes = 'Version: 1.3.1\nDate: 30. 10. 2026\n  Fixes:\n    - Restored graphics.\n'
        self.changelog = '-' * 99 + '\n' + self.notes + '-' * 99 + '\nVersion: 1.3.0\n  Changes:\n    - Old history.\n'
        (self.root / 'changelog.txt').write_text(self.changelog)
        self.git('add', '.')

    def prepare(self, tag='v1.3.1'):
        return subprocess.run([
            sys.executable, str(self.root / 'tools/prepare_release.py'),
            '--tag', tag, '--output', str(self.output),
        ], cwd=self.root, capture_output=True, text=True)

    def test_installable_zip_preserves_player_history(self):
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.output / 'Yuoki_1.3.1.zip') as archive:
            self.assertEqual(json.loads(archive.read('Yuoki_1.3.1/info.json'))['version'], '1.3.1')
            self.assertEqual(archive.read('Yuoki_1.3.1/changelog.txt').decode(), self.changelog)
            self.assertFalse(any('/.github/' in name or '/tools/' in name for name in archive.namelist()))
        before = (self.output / 'Yuoki_1.3.1.zip').read_bytes()
        self.assertEqual(self.prepare().returncode, 0)
        self.assertEqual((self.output / 'Yuoki_1.3.1.zip').read_bytes(), before)

    def test_version_disagreement_and_invalid_versions_stop_before_build(self):
        for tag in ('v1.3.2', 'v1.3.1-rc.1', 'v1.3.65536', '../bad', 'v0.0.0'):
            with self.subTest(tag=tag):
                self.assertNotEqual(self.prepare(tag).returncode, 0)
                self.assertEqual(list(self.output.iterdir()), [])
        for path, content in (
            ('.github/.release-please-manifest.json', '{}'),
            ('.github/version.txt', '1.3.0'),
            ('changelog.txt', self.changelog.replace('Version: 1.3.1', 'Version: 1.3.2')),
        ):
            with self.subTest(path=path):
                original = (self.root / path).read_text()
                (self.root / path).write_text(content)
                self.assertNotEqual(self.prepare().returncode, 0)
                self.assertEqual(list(self.output.iterdir()), [])
                (self.root / path).write_text(original)

    def test_next_release_uses_new_version_and_its_authored_section(self):
        info = json.loads((self.root / 'info.json').read_text())
        info['version'] = '1.3.2'
        (self.root / 'info.json').write_text(json.dumps(info))
        (self.root / '.github/.release-please-manifest.json').write_text('{".": "1.3.2"}')
        (self.root / '.github/version.txt').write_text('1.3.2')
        info['date'] = '2026-12-05'
        (self.root / 'info.json').write_text(json.dumps(info))
        (self.root / 'changelog.txt').write_text(
            '-' * 99 + '\nVersion: 1.3.2\nDate: 2026-12-05\n  Fixes:\n    - Next fix.\n' + self.changelog)
        result = self.prepare('v1.3.2')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.output / 'Yuoki_1.3.2.zip').exists())
        with zipfile.ZipFile(self.output / 'Yuoki_1.3.2.zip') as archive:
            self.assertTrue(archive.read('Yuoki_1.3.2/changelog.txt').startswith(
                b'-' * 99 + b'\nVersion: 1.3.2\nDate: 2026-12-05\n  Fixes:\n    - Next fix.\n'))

    def test_placeholder_notes_stop_before_build(self):
        for entry in ('', '   ', '\t'):
            with self.subTest(entry=entry):
                (self.root / 'changelog.txt').write_text(
                    self.changelog.replace('Restored graphics.', entry))
                result = self.prepare()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('must contain entries', result.stderr)
                self.assertEqual(list(self.output.iterdir()), [])

    def test_malformed_newest_section_boundaries_stop_before_build(self):
        separator = '-' * 99 + '\n'
        history = 'Version: 1.3.0\n  Changes:\n    - Old history.\n'
        for boundary in ('', '-' * 98 + '\n', '-' * 100 + '\n', '-' * 99 + ' \n'):
            for current in (self.notes, 'Version: 1.3.1\n  Fixes:\n'):
                for tail in ('', separator + 'Version: 1.2.0\n  Changes:\n    - Older.\n'):
                    with self.subTest(boundary=boundary, current=current, tail=tail):
                        (self.root / 'changelog.txt').write_text(
                            separator + current + boundary + history + tail)
                        result = self.prepare()
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn('another Version header', result.stderr)
                        self.assertEqual(list(self.output.iterdir()), [])
        (self.root / 'changelog.txt').write_text(separator + '\n' + self.notes)
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Newest changelog section must match', result.stderr)
        self.assertEqual(list(self.output.iterdir()), [])

    def test_separator_like_entries_and_final_section_are_preserved(self):
        separator = '-' * 99 + '\n'
        notes = self.notes + '    - A divider: ' + separator + '    - Keep this entry too.\n'
        for history in ('', separator + 'Version: 1.3.0\n  Changes:\n    - Old history.\n'):
            with self.subTest(history=history):
                changelog = separator + notes + history
                (self.root / 'changelog.txt').write_text(changelog)
                result = self.prepare()
                self.assertEqual(result.returncode, 0, result.stderr)
                with zipfile.ZipFile(self.output / 'Yuoki_1.3.1.zip') as archive:
                    self.assertEqual(archive.read('Yuoki_1.3.1/changelog.txt').decode(),
                                     changelog)

    def test_repository_release_inputs_preserve_release_contract(self):
        root = Path(__file__).resolve().parents[1]
        config = json.loads((root / '.github/release-please-config.json').read_text())
        self.assertIs(config['draft-pull-request'], True)
        self.assertIs(config['draft'], True)
        # Exclude all history through the completed 1.3.0 release merge (#19).
        self.assertEqual(config['bootstrap-sha'], '50ea38b9703a13e8644c3bcfe6e400b3bf2b4a5c')
        self.assertEqual(set(config['packages']), {'.'})
        package = config['packages']['.']
        self.assertEqual(package['release-type'], 'simple')
        self.assertEqual(package['initial-version'], '1.3.1')
        self.assertIs(package['include-component-in-tag'], False)
        self.assertFalse(package.get('skip-changelog', False))
        self.assertEqual(package['changelog-path'], 'docs/CHANGELOG.md')
        self.assertEqual({row['type'] for row in package['changelog-sections'] if not row['hidden']},
                         {'feat', 'fix', 'perf', 'refactor', 'docs', 'test', 'build', 'ci', 'chore', 'revert'})
        self.assertEqual(package['version-file'], '.github/version.txt')
        self.assertIn({'type': 'json', 'path': 'info.json', 'jsonpath': '$.version'},
                      package['extra-files'])
        self.assertNotIn('release-as', config)
        self.assertNotIn('release-as', package)
        # Top-level key read by release-please 17.3.0 (action v4.4.1).
        self.assertIs(config.get('always-update'), True)
        manifest = json.loads((root / '.github/.release-please-manifest.json').read_text())
        self.assertIsInstance(manifest, dict)
        self.assertIn(set(manifest), (set(), {'.'}))
        version = (root / '.github/version.txt').read_text().strip()
        self.assertEqual(version, json.loads((root / 'info.json').read_text())['version'])
        # Manifest can be empty for bootstrap, or older during abandonment.
        for value in [version, *manifest.values()]:
            self.assertRegex(value, r'^[0-9]+\.[0-9]+\.[0-9]+$')
            self.assertNotEqual(value, '0.0.0')
            self.assertTrue(all(int(part) <= 65535 for part in value.split('.')))
        if manifest:
            self.assertLessEqual(tuple(map(int, manifest['.'].split('.'))),
                                 tuple(map(int, version.split('.'))))

    def test_unpublished_draft_stops_normal_workflow_before_release_please(self):
        # Execute the draft-release guard, not the superseded-main preflight that now runs first.
        script = textwrap.dedent(self.workflow_step(
            'Require unfinished publication to be resumed first').split('run: |\n', 1)[1])
        expected_args = [
            'api', 'repos/fixture/fixture/releases', '--paginate', '--jq',
            r'.[] | select(.draft and (.tag_name | test("^v[0-9]+\\.[0-9]+\\.[0-9]+$"))) | .tag_name',
        ]
        cli = self.workspace / 'gh'
        cli.write_text(
            f'#!{sys.executable}\n'
            'import os, sys\n'
            f'if sys.argv[1:] != {expected_args!r}:\n'
            '    sys.exit("Unexpected GitHub API request: " + repr(sys.argv[1:]))\n'
            'sys.stdout.write(os.environ["PENDING_DRAFT"])\n'
            'sys.exit(int(os.environ["API_EXIT"]))\n'
        )
        cli.chmod(0o755)
        for pending, api_exit, expected in (('', 0, 0), ('v1.3.1', 0, 1), ('', 42, 42)):
            with self.subTest(pending=pending, api_exit=api_exit):
                result = subprocess.run(
                    ['bash', '-e', '-o', 'pipefail', '-c', script], capture_output=True, text=True,
                    env={**os.environ, 'PATH': str(self.workspace) + os.pathsep + os.environ['PATH'],
                         'PENDING_DRAFT': pending, 'API_EXIT': str(api_exit),
                         'GH_REPO': 'fixture/fixture'},
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                if pending:
                    self.assertIn('retry_tag: v1.3.1', result.stdout)

    def workflow_step(self, name):
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/release-please.yml').read_text()
        return workflow.split('      - name: ' + name + '\n', 1)[1].split('\n      - ', 1)[0]

    def write_pending(self, name, body):
        path = self.root / 'changelog/unreleased' / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        self.git('add', '--', str(path))
        return path

    def version_files(self, version):
        info = self.root / 'info.json'
        info.write_text(json.dumps({**json.loads(info.read_text()), 'version': version}))
        (self.root / '.github/version.txt').write_text(f'{version}\n')
        (self.root / '.github/.release-please-manifest.json').write_text(json.dumps({'.': version}))
        self.git('add', 'info.json', '.github')

    def test_workflow_finalizes_release_branch_and_refreshes_from_main(self):
        self.git('config', 'user.email', 'release@example.test')
        self.git('config', 'user.name', 'Release test')
        self.git('branch', '-M', 'main')
        info = self.root / 'info.json'
        info.write_text(json.dumps({**json.loads(info.read_text()), 'date': '2026-10-30'}))
        fix = '  Bugfixes:\n    - Fix the washer.\n'
        new_feature = '  Features:\n    - Add a recipe.\n      Explain the new inputs.\n'
        self.write_pending('washer.txt', fix)
        self.write_pending('recipe.txt', new_feature)
        generated = self.root / 'docs/CHANGELOG.md'
        generated.parent.mkdir(parents=True, exist_ok=True)
        generated.write_text('# Changelog\n')
        self.git('add', 'docs/CHANGELOG.md')
        self.git('commit', '-qm', 'feat: add a recipe')
        self.git('init', '--bare', '-q', str(self.workspace / 'remote'))
        self.git('remote', 'add', 'origin', str(self.workspace / 'remote'))
        config = json.loads((Path(__file__).resolve().parents[1] /
                             '.github/release-please-config.json').read_text())
        github_notes = '# Changelog\n\n## 1.3.2\n\n- Add a recipe.\n'
        branch = 'release-please--branches--main'
        cli = self.workspace / 'gh'
        cli.write_text(f'#!{sys.executable}\n' + textwrap.dedent('''\
            import json, os, subprocess, sys

            branch = os.environ['RELEASE_BRANCH']
            number = os.environ['PROPOSAL_NUMBER']
            expected = ['api', f'repos/{os.environ["GH_REPO"]}/pulls/{number}']
            if sys.argv[1:] != expected:
                sys.exit('Unexpected release PR query: ' + repr(sys.argv[1:]))
            marker = os.environ['LOOKUP_MARKER']
            if not os.path.exists(marker):
                open(marker, 'w').close()  # GitHub has not exposed the updated head yet.
                sys.exit(0)
            oid = subprocess.check_output([
                'git', 'ls-remote', 'origin', 'refs/heads/' + branch,
            ], text=True).split()[0]
            print(json.dumps({
                'state': 'open',
                'base': {'ref': 'main', 'repo': {'full_name': os.environ['GH_REPO']}},
                'head': {'ref': branch, 'sha': oid, 'repo': {'full_name': os.environ['GH_REPO']}},
                'labels': [{'name': 'autorelease: pending'}],
            }))
            '''))
        cli.chmod(0o755)
        outputs = self.workspace / 'github-output'
        marker = self.workspace / 'looked-up'
        assemble = self.workflow_step('Finalize player notes on the verified release branch')
        command = 'python3 tools/release_metadata.py --notes-from "$source"'
        self.assertIn(command, assemble)
        self.assertNotIn('--date', command)
        self.assertNotIn('date -u', assemble)
        self.assertNotIn('PREVIOUS_HEAD', assemble)
        self.assertIn('always-update', assemble)
        clock = self.workspace / 'frozen-clock'
        clock.mkdir()
        (clock / 'sitecustomize.py').write_text(
            'import datetime as _datetime\n'
            'import os\n'
            '_fixed = _datetime.datetime.fromisoformat(os.environ["RELEASE_CLOCK"])\n'
            '_real_datetime = _datetime.datetime\n'
            'class _Frozen(_real_datetime):\n'
            '    @classmethod\n'
            '    def now(cls, tz=None):\n'
            '        if tz is None:\n'
            '            return _fixed.replace(tzinfo=None)\n'
            '        return _fixed.astimezone(tz)\n'
            '_datetime.datetime = _Frozen\n')
        env = {**os.environ, 'RELEASE_BRANCH': branch, 'GITHUB_OUTPUT': str(outputs),
               'PROPOSAL_NUMBER': '51', 'GH_REPO': 'fixture/fixture',
               'LOOKUP_MARKER': str(marker), 'RUNNER_TEMP': str(self.workspace),
               'PATH': str(self.workspace) + os.pathsep + os.environ['PATH'],
               'PYTHONPATH': str(clock)}
        previous = ''
        worktree = self.workspace / 'release-pr'
        for expected_body in (new_feature + fix, '  Info:\n    - No player-facing changes.\n'):
            if worktree.exists():
                self.git('worktree', 'remove', '--force', str(worktree))
            base = self.git('rev-parse', 'HEAD').decode().strip()
            self.git('push', '-q', 'origin', 'main')
            # The style-only merge leaves the release body unchanged. The pinned
            # Release Please versions update that PR only with always-update.
            if not previous or config.get('always-update'):
                self.git('switch', '-qC', branch, base)
                self.version_files('1.3.2')
                markdown = self.root / 'docs/CHANGELOG.md'
                markdown.parent.mkdir(exist_ok=True)
                markdown.write_text(github_notes)
                self.git('add', 'docs/CHANGELOG.md')
                self.git('commit', '-qm', 'chore(main): release 1.3.2')
                self.git('push', '-qf', 'origin', branch)
                self.git('switch', '-q', 'main')
            outputs.write_text('')
            marker.unlink(missing_ok=True)
            env['GITHUB_SHA'] = base
            # 07:30 UTC is still the previous evening in Pacific. The second refresh overwrites both files.
            env['RELEASE_CLOCK'] = '2026-12-06T07:30:00+00:00' if not previous else '2026-12-07T07:30:00+00:00'
            expected_date = '2026-12-05' if not previous else '2026-12-06'
            self.git('switch', '-q', '--detach', branch)
            self.assertNotEqual(self.prepare('v1.3.2').returncode, 0)
            self.git('switch', '-q', 'main')
            for step in ('Finalize player notes on the verified release branch',
                         'Push finalized player notes'):
                script = textwrap.dedent(self.workflow_step(step).split('        run: |\n', 1)[1])
                script = script.replace('sleep 5', 'true')
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', script],
                                        cwd=self.root, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                if step == 'Finalize player notes on the verified release branch':
                    values = dict(line.split('=', 1) for line in outputs.read_text().splitlines())
                    self.assertIn('head', values, 'The expected release PR never reached finalization')
                    env.update(EXPECTED_HEAD=values['head'])
            self.git('fetch', '-q', 'origin', branch)
            self.git('switch', '-q', '--detach', 'FETCH_HEAD')
            previous = self.git('rev-parse', 'HEAD').decode().strip()
            self.assertTrue(self.git('ls-remote', 'origin', f'refs/heads/{branch}').startswith(previous.encode()))
            assembled = '-' * 99 + '\nVersion: 1.3.2\nDate: ' + expected_date + '\n' + expected_body + self.changelog
            self.assertEqual((self.root / 'changelog.txt').read_text(), assembled)
            self.assertTrue(assembled.endswith(self.changelog))
            self.assertIn('Date: 30. 10. 2026\n', self.changelog)
            self.assertNotIn('\nDate:', '\n' + self.changelog.split('Version: 1.3.0\n', 1)[1])
            self.assertEqual((self.root / 'docs/CHANGELOG.md').read_text(), github_notes)
            self.assertEqual(self.git('ls-files', 'changelog/unreleased'), b'')
            release_info = json.loads(self.git('show', 'HEAD:info.json'))
            self.assertEqual(release_info['date'], expected_date)
            archive = worktree / 'build/dist/Yuoki_1.3.2.zip'
            with zipfile.ZipFile(archive) as package:
                self.assertEqual(package.read('Yuoki_1.3.2/changelog.txt').decode(), assembled)
                self.assertEqual(json.loads(package.read('Yuoki_1.3.2/info.json')), release_info)
                self.assertFalse(any('/changelog/' in name for name in package.namelist()))
            if expected_body == new_feature + fix:
                self.git('switch', '-q', 'main')
                self.git('rm', '-q', '-r', 'changelog')
                self.git('commit', '-qm', 'style: withdraw the pending notes')

    def test_ci_rejects_invalid_note_and_development_zip_excludes_fragments(self):
        fragment = self.write_pending('washers.txt', 'Version: 1.3.2\n  Bugfixes:\n    - A fix.\n')
        result = self.tool('release_changelog.py', '--check')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('washers.txt:1', result.stderr)
        fragment.write_text('  Bugfixes:\n    - A fix.\n')
        duplicate = self.write_pending('duplicate.txt', '  Bugfixes:\n    - A fix.\n')
        result = self.tool('release_changelog.py', '--check')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Duplicate changelog line', result.stderr)
        duplicate.unlink()
        self.git('add', '--update', str(duplicate))
        self.git('update-index', '--chmod=+x', str(fragment))
        result = self.tool('release_changelog.py', '--check')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('non-executable regular file', result.stderr)
        self.git('update-index', '--chmod=-x', str(fragment))
        result = self.tool('release_changelog.py', '--check')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotEqual(self.prepare().returncode, 0)
        for name in ('package.py', 'validate_package.py'):
            result = self.tool(name, '--output', str(self.output))
            self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.output / 'Yuoki_1.3.1.zip') as package:
            self.assertEqual(package.read('Yuoki_1.3.1/changelog.txt').decode(), self.changelog)
            self.assertFalse(any('/changelog/' in name for name in package.namelist()))

    def test_abandoned_release_notes_are_not_carried_until_main_rolls_back(self):
        """A failed section stays history until the corrective PR deletes it.

        Rolling info.json back to the newest remaining section, with the notes
        that should ship in fragments, lets the replacement version prepend.
        """
        self.git('config', 'user.email', 'release@example.test')
        self.git('config', 'user.name', 'Release test')
        failed = '  Bugfixes:\n    - Fix the washer.\n'
        separator = '-' * 99 + '\n'
        published = separator + 'Version: 1.3.1\nDate: 2026-11-01\n  Fixes:\n    - Published.\n'
        changelog = self.root / 'changelog.txt'
        changelog.write_text(separator + 'Version: 1.3.2\nDate: 2026-11-30\n' + failed + published)
        self.version_files('1.3.2')
        info = json.loads((self.root / 'info.json').read_text())
        info['date'] = '2026-11-30'
        (self.root / 'info.json').write_text(json.dumps(info))
        follow_up = '  Features:\n    - Add a recipe.\n'
        self.write_pending('recipe.txt', follow_up)
        self.git('add', '--', 'changelog.txt', 'info.json')
        self.git('commit', '-qam', 'fix: recover from an unpublished release')
        base = self.git('rev-parse', 'HEAD').decode().strip()
        self.version_files('1.4.0')
        mismatch = self.snapshot(base)
        (mismatch / 'changelog.txt').write_text(published)
        result = self.tool('release_metadata.py', '--notes-from', str(mismatch), '--date', '2026-12-05')
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('match the release version', result.stderr)
        self.assertNotIn('Version: 1.4.0\n', changelog.read_text())
        rolled = self.snapshot(base)
        (rolled / 'changelog.txt').write_text(published)
        rolled_info = json.loads((rolled / 'info.json').read_text())
        rolled_info.update(version='1.3.1', date='2026-11-01')
        (rolled / 'info.json').write_text(json.dumps(rolled_info))
        (rolled / '.github/.release-please-manifest.json').write_text('{".": "1.3.1"}\n')
        result = self.tool('release_metadata.py', '--notes-from', str(rolled), '--date', '2026-12-05')
        self.assertEqual(result.returncode, 0, result.stderr)
        text = changelog.read_text()
        self.assertTrue(text.startswith(separator + 'Version: 1.4.0\nDate: 2026-12-05\n' + follow_up))
        self.assertIn(published, text)
        self.assertNotIn('Version: 1.3.2\n', text)
        self.git('add', '--update')
        self.assertEqual(self.prepare('v1.4.0').returncode, 0)

    def test_empty_manifest_preserves_published_history_during_bootstrap(self):
        self.git('config', 'user.email', 'release@example.test')
        self.git('config', 'user.name', 'Release test')
        (self.root / '.github/.release-please-manifest.json').write_text('{}\n')
        pending = '  Bugfixes:\n    - Fix the washer.\n'
        self.write_pending('washer.txt', pending)
        self.git('commit', '-qam', 'fix: prepare first automated release')
        base = self.git('rev-parse', 'HEAD').decode().strip()
        self.version_files('1.3.2')
        result = self.tool('release_metadata.py', '--notes-from', str(self.snapshot(base)), '--date', '2026-12-05')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / 'changelog.txt').read_text(),
                         '-' * 99 + '\nVersion: 1.3.2\nDate: 2026-12-05\n' + pending + self.changelog)

    def test_ci_allows_only_the_generated_markdown_rollback(self):
        self.git('config', 'user.email', 'release@example.test')
        self.git('config', 'user.name', 'Release test')
        markdown = self.root / 'docs/CHANGELOG.md'
        markdown.parent.mkdir()
        published = '# Changelog\n\n## 1.3.1\n\n- Released notes.\n'
        markdown.write_text(published)
        self.git('add', '.')
        self.git('commit', '-qm', 'chore: publish 1.3.1')
        self.git('update-ref', 'refs/tags/v1.3.1', 'HEAD')
        self.version_files('1.3.2')
        markdown.write_text('# Changelog\n\n## 1.3.2\n\n- Unpublished notes.\n' + published)
        failed_player = '-' * 99 + '\nVersion: 1.3.2\nDate: 2026-12-01\n  Info:\n    - Unpublished.\n' + (
            self.root / 'changelog.txt').read_text()
        (self.root / 'changelog.txt').write_text(failed_player)
        self.git('commit', '-qam', 'chore: prepare 1.3.2')
        base = self.git('rev-parse', 'HEAD').decode().strip()
        published_player = self.git('show', 'v1.3.1:changelog.txt')
        script = workflow_block('ci.yml', 'Protect the assembled changelogs on main')
        cases = (
            ('1.3.2', published, None, 1),
            ('1.3.1', published, None, 0),
            ('1.3.1', published + '\n- Manual edit.\n', None, 1),
            ('1.3.1', published, published_player, 0),
            ('1.3.1', published, published_player + b'\nManual.\n', 1),
            ('1.3.1', published + '\n- Manual edit.\n', published_player, 1),
        )
        for mode, content, player, expected in cases:
            with self.subTest(version=mode, player=player is not None, expected=expected):
                markdown.write_text(content)
                (self.root / '.github/.release-please-manifest.json').write_text(json.dumps({'.': mode}))
                if player is None:
                    (self.root / 'changelog.txt').write_text(failed_player)
                else:
                    (self.root / 'changelog.txt').write_bytes(player)
                self.git('add', '--', 'changelog.txt', 'docs/CHANGELOG.md',
                         '.github/.release-please-manifest.json')
                self.git('commit', '-qam', 'docs: update release records')
                result = subprocess.run(['bash', '-e', '-o', 'pipefail', '-c', script],
                                        cwd=self.root, env={**os.environ, 'BASE': base,
                                                            'GITHUB_ACTIONS': ''},
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)

    def test_ci_rejects_rollback_past_the_latest_published_tag(self):
        self.git('config', 'user.email', 'release@example.test')
        self.git('config', 'user.name', 'Release test')
        markdown = self.root / 'docs/CHANGELOG.md'
        markdown.parent.mkdir()
        markdown.write_text('# Changelog\n\n## 1.3.1\n\n- Released notes.\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'chore: publish 1.3.1')
        self.git('update-ref', 'refs/tags/v1.3.1', 'HEAD')
        player_131 = self.git('show', 'HEAD:changelog.txt')
        markdown_131 = self.git('show', 'HEAD:docs/CHANGELOG.md')
        self.version_files('1.3.2')
        markdown.write_text('# Changelog\n\n## 1.3.2\n\n- Second release.\n')
        player_132 = b'-' * 99 + b'\nVersion: 1.3.2\nDate: 2026-12-02\n  Info:\n    - Published.\n' + player_131
        (self.root / 'changelog.txt').write_bytes(player_132)
        self.git('add', '--', 'changelog.txt', 'docs/CHANGELOG.md')
        self.git('commit', '-qm', 'chore: publish 1.3.2')
        self.git('update-ref', 'refs/tags/v1.3.2', 'HEAD')
        markdown_132 = self.git('show', 'HEAD:docs/CHANGELOG.md')
        tree = self.git('rev-parse', 'HEAD^{tree}').decode().strip()
        side = subprocess.check_output(
            ['git', 'commit-tree', tree, '-m', 'unmerged'], cwd=self.root).decode().strip()
        self.git('update-ref', 'refs/tags/v9.9.9', side)
        self.version_files('1.3.3')
        markdown.write_text('# Changelog\n\n## 1.3.3\n\n- Unpublished.\n')
        (self.root / 'changelog.txt').write_bytes(
            b'-' * 99 + b'\nVersion: 1.3.3\nDate: 2026-12-03\n  Info:\n    - Abandoned.\n' + player_132)
        self.git('add', '--', 'changelog.txt', 'docs/CHANGELOG.md')
        self.git('commit', '-qam', 'chore: prepare 1.3.3')
        base = self.git('rev-parse', 'HEAD').decode().strip()
        script = workflow_block('ci.yml', 'Protect the assembled changelogs on main')
        cases = (
            ('1.3.2', markdown_132, player_132, 0),
            ('1.3.1', markdown_131, player_131, 1),
            ('1.3.2', markdown_132, player_131, 1),
            ('9.9.9', markdown_132, player_132, 1),
        )
        for version, markdown_bytes, player, expected in cases:
            with self.subTest(version=version, expected=expected):
                markdown.write_bytes(markdown_bytes)
                (self.root / 'changelog.txt').write_bytes(player)
                (self.root / '.github/.release-please-manifest.json').write_text(
                    json.dumps({'.': version}) + '\n')
                self.git('add', '--', 'changelog.txt', 'docs/CHANGELOG.md',
                         '.github/.release-please-manifest.json')
                self.git('commit', '-qam', 'docs: restore published changelog')
                result = subprocess.run(
                    ['bash', '-e', '-o', 'pipefail', '-c', script], cwd=self.root,
                    env={**os.environ, 'BASE': base, 'GITHUB_ACTIONS': ''},
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                if expected:
                    self.assertIn('newest published tag', result.stdout + result.stderr)

    def test_ci_skips_a_draft_tag_on_the_failed_release(self):
        self.git('config', 'user.email', 'release@example.test')
        self.git('config', 'user.name', 'Release test')
        markdown = self.root / 'docs/CHANGELOG.md'
        markdown.parent.mkdir()
        markdown.write_text('# Changelog\n\n## 1.3.1\n\n- Released notes.\n')
        self.git('add', '.')
        self.git('commit', '-qm', 'chore: publish 1.3.1')
        self.git('update-ref', 'refs/tags/v1.3.1', 'HEAD')
        player_131 = self.git('show', 'HEAD:changelog.txt')
        markdown_131 = self.git('show', 'HEAD:docs/CHANGELOG.md')
        self.version_files('1.3.2')
        markdown.write_text('# Changelog\n\n## 1.3.2\n\n- Abandoned draft.\n')
        (self.root / 'changelog.txt').write_bytes(
            b'-' * 99 + b'\nVersion: 1.3.2\nDate: 2026-12-02\n  Info:\n    - Abandoned.\n' + player_131)
        self.git('add', '--', 'changelog.txt', 'docs/CHANGELOG.md')
        self.git('commit', '-qam', 'chore: merge abandoned 1.3.2')
        self.git('update-ref', 'refs/tags/v1.3.2', 'HEAD')
        base = self.git('rev-parse', 'HEAD').decode().strip()
        cli = self.workspace / 'gh'
        cli.write_text(
            '#!/bin/sh\n'
            'if [ "$DRAFT_132" = fail ]; then exit 1; fi\n'
            'if [ "$DRAFT_132" = true ]; then printf \'%s\\n\' v1.3.1; exit 0; fi\n'
            'printf \'%s\\n\' v1.3.2\n'
            'printf \'%s\\n\' v1.3.1\n'
        )
        cli.chmod(0o755)
        script = workflow_block('ci.yml', 'Protect the assembled changelogs on main')
        env = {**os.environ, 'BASE': base, 'GITHUB_ACTIONS': 'true',
               'PATH': str(self.workspace) + os.pathsep + os.environ['PATH']}
        # v1.3.2 is the tag on the failed merge. A draft release is absent from
        # the published list, so 1.3.1 is the restore target. A published 1.3.2
        # stays the target. Naming 1.3.2 while the files are the 1.3.1 bytes
        # still fails. A failed release list keeps the draft tag.
        cases = (
            ('true', '1.3.1', 0),
            ('false', '1.3.1', 1),
            ('true', '1.3.2', 1),
            ('fail', '1.3.1', 1),
        )
        for draft, version, expected in cases:
            with self.subTest(draft=draft, version=version):
                self.git('reset', '--hard', base)
                markdown.write_bytes(markdown_131)
                (self.root / 'changelog.txt').write_bytes(player_131)
                (self.root / '.github/.release-please-manifest.json').write_text(
                    json.dumps({'.': version}) + '\n')
                self.git('add', '--', 'changelog.txt', 'docs/CHANGELOG.md',
                         '.github/.release-please-manifest.json')
                self.git('commit', '-qam', 'docs: restore published changelog')
                result = subprocess.run(
                    ['bash', '-e', '-o', 'pipefail', '-c', script], cwd=self.root,
                    env={**env, 'DRAFT_132': draft}, capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
                if expected:
                    self.assertIn('newest published tag', result.stdout + result.stderr)

    def tool(self, name, *args):
        return subprocess.run([sys.executable, str(self.root / 'tools' / name), *args],
                              cwd=self.root, capture_output=True, text=True)

    def snapshot(self, commit):
        dest = self.workspace / f'notes-{commit[:12]}'
        if dest.exists():
            shutil.rmtree(dest)
        for path in ('changelog.txt', 'info.json', '.github/.release-please-manifest.json'):
            target = dest / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.git('show', f'{commit}:{path}'))
        # -z keeps the raw path. A quoted non-ASCII name from line-oriented ls-tree
        # is not a path git show can open.
        listing = self.git('ls-tree', '-r', '-z', '--name-only', commit, '--', 'changelog/unreleased')
        for encoded in filter(None, listing.split(b'\0')):
            relative = os.fsdecode(encoded)
            target = dest / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(self.git('show', f'{commit}:{relative}'))
        return dest

    def _prepare_next(self, version='1.3.2'):
        self.version_files(version)
        (self.root / 'changelog.txt').write_text(self.changelog)
        info = json.loads((self.root / 'info.json').read_text())
        info.pop('date', None)
        (self.root / 'info.json').write_text(json.dumps(info))
        self.git('add', '--', 'changelog.txt', 'info.json')

    def _main_snapshot(self, fragment=None):
        source = self.workspace / 'main-notes'
        if source.exists():
            shutil.rmtree(source)
        (source / 'changelog' / 'unreleased').mkdir(parents=True)
        (source / '.github').mkdir()
        (source / 'changelog.txt').write_text(self.changelog)
        info = json.loads((self.root / 'info.json').read_text())
        info['version'] = '1.3.1'
        info.pop('date', None)
        (source / 'info.json').write_text(json.dumps(info))
        (source / '.github' / '.release-please-manifest.json').write_text('{".": "1.3.1"}\n')
        if fragment:
            (source / 'changelog' / 'unreleased' / 'fix.txt').write_text(fragment)
        return source

    def test_build_does_not_inherit_release_token(self):
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/release-please.yml').read_text()
        # Workflow/job env applies to every step; build must not receive secrets.
        for scope in (workflow.split('    steps:', 1)[0],
                      self.workflow_step('Build and validate the release')):
            self.assertNotIn('GH_TOKEN:', scope)
            self.assertNotIn('secrets.', scope)
            self.assertNotIn('github.token', scope)
        for name in ('Require unfinished publication to be resumed first',
                     'Locate the unpublished release commit',
                     'Attach the installable mod and publish'):
            self.assertIn('          GH_TOKEN: ${{ secrets.RELEASE_PLEASE_TOKEN || github.token }}',
                          self.workflow_step(name).split('        run:', 1)[0])

    def test_publication_rechecks_remote_state_before_each_write(self):
        script = textwrap.dedent(self.workflow_step(
            'Attach the installable mod and publish').split('        run: |\n', 1)[1])
        sha = 'a' * 40
        draft = {'isDraft': True, 'tagName': 'v1.3.1', 'targetCommitish': sha}
        dist = self.root / 'build/dist'
        dist.mkdir(parents=True)
        for name in ('Yuoki_1.3.1.zip', 'SHA256SUMS'):
            (dist / name).touch()
        calls = self.workspace / 'calls.json'
        cli = self.workspace / 'gh'
        cli.write_text(f'#!{sys.executable}\n' + textwrap.dedent('''\
            import json, os, pathlib, sys
            log = pathlib.Path(os.environ['CALLS'])
            calls = json.loads(log.read_text())
            args = sys.argv[1:]
            if args == ['api', 'repos/fixture/fixture/git/matching-refs/tags/v1.3.1']:
                state = json.loads(os.environ['TAG_REFS'])[calls.count('refs')]
                if isinstance(state, int):
                    sys.exit(state)
                print(json.dumps(state))
                log.write_text(json.dumps(calls + ['refs']))
                sys.exit(0)
            if args == ['api', 'repos/fixture/fixture/commits/refs/tags/v1.3.1', '--jq', '.sha']:
                state = json.loads(os.environ['TAG_COMMITS'])[calls.count('commit')]
                if isinstance(state, int):
                    sys.exit(state)
                print(state)
                log.write_text(json.dumps(calls + ['commit']))
                sys.exit(0)
            expected = {
                'view': ['release', 'view', 'v1.3.1', '--json', 'isDraft,targetCommitish,tagName'],
                'upload': ['release', 'upload', 'v1.3.1', 'build/dist/Yuoki_1.3.1.zip',
                           'build/dist/SHA256SUMS', '--clobber'],
                'edit': ['release', 'edit', 'v1.3.1', '--draft=false'],
            }
            if len(args) < 2 or args != expected.get(args[1]):
                sys.exit('Unexpected gh request: ' + repr(args))
            if args[1] == 'view':
                state = json.loads(os.environ['STATES'])[calls.count('view')]
                if isinstance(state, int):
                    sys.exit(state)
                print(json.dumps(state))
            calls.append(args[1])
            log.write_text(json.dumps(calls))
            '''))
        cli.chmod(0o755)
        cases = [([draft, draft], ['view', 'refs', 'upload', 'view', 'refs', 'edit'], 0)]
        for changed in ({**draft, 'isDraft': False}, {**draft, 'targetCommitish': 'b' * 40},
                        {**draft, 'tagName': 'v1.3.2'}, 42):
            cases.append(([changed], [] if changed == 42 else ['view'], 42 if changed == 42 else 1))
            cases.append(([draft, changed], ['view', 'refs', 'upload'] + ([] if changed == 42 else ['view']),
                          42 if changed == 42 else 1))
        # A missing tag is normal for drafts. Prefix matches must not count.
        prefix = [{'ref': 'refs/tags/v1.3.10'}]
        matching = [{'ref': 'refs/tags/v1.3.1', 'object': {'type': 'commit', 'sha': sha}}]
        annotated = [{'ref': 'refs/tags/v1.3.1', 'object': {'type': 'tag', 'sha': 'c' * 40}}]
        tag_cases = [([prefix, prefix], [], ['view', 'refs', 'upload', 'view', 'refs', 'edit'], 0)]
        for refs in (matching, annotated):
            tag_cases.extend([
                ([refs, refs], [sha, sha], ['view', 'refs', 'commit', 'upload', 'view', 'refs', 'commit', 'edit'], 0),
                ([refs], ['b' * 40], ['view', 'refs', 'commit'], 1),
                ([[], refs], ['b' * 40], ['view', 'refs', 'upload', 'view', 'refs', 'commit'], 1),
                ([refs], [42], ['view', 'refs'], 42),
            ])
        tag_cases.extend([([42], [], ['view'], 42), ([[], 42], [], ['view', 'refs', 'upload', 'view'], 42)])
        all_cases = [(states, [[], []], [], calls, code) for states, calls, code in cases]
        all_cases += [([draft, draft], refs, commits, calls, code)
                      for refs, commits, calls, code in tag_cases]
        for states, refs, commits, expected_calls, expected_exit in all_cases:
            with self.subTest(states=states, refs=refs, commits=commits):
                calls.write_text('[]')
                result = subprocess.run(
                    ['bash', '-e', '-o', 'pipefail', '-c', script], cwd=self.root,
                    capture_output=True, text=True,
                    env={**os.environ, 'PATH': str(self.workspace) + os.pathsep + os.environ['PATH'],
                         'TAG': 'v1.3.1', 'RELEASE_SHA': sha, 'RUNNER_TEMP': str(self.workspace),
                         'CALLS': str(calls), 'STATES': json.dumps(states), 'GH_REPO': 'fixture/fixture',
                         'TAG_REFS': json.dumps(refs), 'TAG_COMMITS': json.dumps(commits)},
                )
                self.assertEqual(result.returncode, expected_exit, result.stderr)
                self.assertEqual(json.loads(calls.read_text()), expected_calls)


    def test_later_refresh_overwrites_pending_date_in_changelog_and_info(self):
        self._prepare_next()
        source = self._main_snapshot('  Bugfixes:\n    - Fix the washer.\n')
        finalize(self.root, '2026-12-05', source)
        finalize(self.root, '2026-12-06', source)
        text = (self.root / 'changelog.txt').read_text()
        self.assertTrue(text.endswith(self.changelog))
        pending = text[:-len(self.changelog)]
        self.assertIn('Date: 2026-12-06\n', pending)
        self.assertNotIn('Date: 2026-12-05', pending)
        self.assertNotIn('Date: 2026-12-06', self.changelog)
        self.assertEqual(json.loads((self.root / 'info.json').read_text())['date'], '2026-12-06')

    def test_older_sections_keep_their_text_when_the_pending_day_changes(self):
        undated = '-' * 99 + '\nVersion: 1.3.0\n  Changes:\n    - Undated like 1.3.2.\n'
        legacy = '-' * 99 + '\nVersion: 1.2.9\nDate: 30. 10. 2026\n  Fixes:\n    - Keep this date text.\n'
        self.changelog = undated + legacy
        (self.root / 'changelog.txt').write_text(self.changelog)
        self._prepare_next()
        source = self._main_snapshot('  Features:\n    - Add a recipe.\n')
        (source / 'changelog.txt').write_text(self.changelog)
        source_info = json.loads((source / 'info.json').read_text())
        source_info['version'] = '1.3.0'
        (source / 'info.json').write_text(json.dumps(source_info))
        (source / '.github/.release-please-manifest.json').write_text('{".": "1.3.0"}\n')
        before = (source / 'changelog.txt').read_text()
        finalize(self.root, '2026-12-05', source)
        finalize(self.root, '2031-02-03', source)
        text = (self.root / 'changelog.txt').read_text()
        self.assertTrue(text.endswith(before))
        self.assertEqual(text.split('-' * 99 + '\nVersion: 1.3.0\n', 1)[1], before.split('Version: 1.3.0\n', 1)[1])
        pending = text.split('-' * 99 + '\nVersion: 1.3.0\n', 1)[0]
        self.assertIn('Date: 2031-02-03\n', pending)
        self.assertNotIn('2031-02-03', before)
        self.assertNotIn('Date:', before.split('Version: 1.3.0\n', 1)[1].split('Version:', 1)[0])
        self.assertIn('Date: 30. 10. 2026\n', before)

    def test_tab_indented_info_json_changes_only_the_date_line(self):
        info_path = self.root / 'info.json'
        text = (
            '{\n'
            '\t"name": "Yuoki",\n'
            '\t"version": "1.3.1",\n'
            '\t"date": "2026-12-06",\n'
            '\t"title": "Yuoki Industries",\n'
            '\t"author": "YuokiTani"\n'
            '}\n'
        )
        info_path.write_text(text)
        from release_metadata import LAYOUT, write_info_date
        write_info_date(self.root, '2026-12-07', LAYOUT)
        self.assertEqual(
            info_path.read_text(),
            text.replace('\t"date": "2026-12-06",', '\t"date": "2026-12-07",'),
        )

    def test_info_json_gains_date_when_the_key_is_missing(self):
        self._prepare_next()
        info_path = self.root / 'info.json'
        info = json.loads(info_path.read_text())
        self.assertNotIn('date', info)
        source = self._main_snapshot('  Bugfixes:\n    - Fix the washer.\n')
        finalize(self.root, '2026-12-05', source)
        stamped = json.loads(info_path.read_text())
        self.assertEqual(stamped['date'], '2026-12-05')
        self.assertEqual(stamped['name'], info['name'])
        self.assertIn('Date: 2026-12-05\n', (self.root / 'changelog.txt').read_text().split('-' * 99 + '\n', 2)[1])
        self.assertIn('Date: 30. 10. 2026\n', (self.root / 'changelog.txt').read_text())

    def test_configured_timezone_day_uses_the_injected_clock(self):
        winter = datetime(2026, 12, 8, 7, 30, tzinfo=timezone.utc)
        summer = datetime(2026, 7, 4, 6, 30, tzinfo=timezone.utc)
        self.assertEqual(pacific_today(winter), '2026-12-07')
        self.assertEqual(pacific_today(summer), '2026-07-03')
        with self.assertRaisesRegex(ValueError, 'timezone-aware'):
            pacific_today(datetime(2026, 12, 8, 7, 30))
        self._prepare_next()
        source = self._main_snapshot('  Bugfixes:\n    - Fix the washer.\n')
        config = self.workspace / 'berlin.json'
        config.write_text(json.dumps({
            'timezone': 'Europe/Berlin',
            'manifest': '.github/.release-please-manifest.json',
        }))
        script = Path(__file__).resolve().parent / 'release_metadata.py'
        result = subprocess.run(
            [sys.executable, str(script), '--root', str(self.root), '--notes-from', str(source),
             '--now', '2026-12-08T07:30:00+00:00', '--config', str(config)],
            cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (self.root / 'changelog.txt').read_text()
        self.assertIn('Date: 2026-12-08\n', text.split('-' * 99 + '\n', 2)[1])
        self.assertNotIn('Date: 2026-12-07', text.split('-' * 99 + '\n', 2)[1])
        self.assertTrue(text.endswith(self.changelog))
        self.assertEqual(json.loads((self.root / 'info.json').read_text())['date'], '2026-12-08')
        result = subprocess.run(
            [sys.executable, str(script), '--root', str(self.root), '--notes-from', str(source),
             '--date', '2026-01-02', '--now', '2026-12-08T07:30:00+00:00', '--config', str(config)],
            cwd=self.root, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        refreshed = (self.root / 'changelog.txt').read_text()
        self.assertIn('Date: 2026-01-02\n', refreshed.split('-' * 99 + '\n', 2)[1])
        self.assertTrue(refreshed.endswith(self.changelog))
        self.assertEqual(json.loads((self.root / 'info.json').read_text())['date'], '2026-01-02')

    def test_interrupted_metadata_write_leaves_both_files_intact(self):
        self._prepare_next()
        info_path = self.root / 'info.json'
        changelog_path = self.root / 'changelog.txt'
        before_info = info_path.read_text()
        before_changelog = changelog_path.read_text()
        source = self._main_snapshot('  Bugfixes:\n    - Fix the washer.\n')
        with patch('release_metadata.os.replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                finalize(self.root, '2026-12-06', source)
        self.assertEqual(info_path.read_text(), before_info)
        self.assertEqual(changelog_path.read_text(), before_changelog)
        self.assertFalse(any(name.startswith('.changelog.txt.') or name.startswith('.info.json.')
                             for name in os.listdir(self.root)))
        os.chmod(info_path, 0o600)
        os.chmod(changelog_path, 0o600)
        finalize(self.root, '2026-12-06', source)
        self.assertEqual(info_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(changelog_path.stat().st_mode & 0o777, 0o600)

    def test_stable_package_requires_the_newest_section_date_only(self):
        info_path = self.root / 'info.json'
        changelog_path = self.root / 'changelog.txt'
        info = json.loads(info_path.read_text())
        info['date'] = '2026-01-01'
        info_path.write_text(json.dumps(info))
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match', result.stderr)
        self.assertEqual(list(self.output.iterdir()), [])
        info['date'] = '2026-12-06'
        info_path.write_text(json.dumps(info))
        changelog_path.write_text(self.changelog.replace('Date: 30. 10. 2026', 'Date: 2026-12-06'))
        self.git('add', '--', 'changelog.txt', 'info.json')
        self.assertEqual(self.prepare().returncode, 0)
        info.pop('date')
        info_path.write_text(json.dumps(info))
        self.git('add', '--', 'info.json')
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('does not match', result.stderr)
        # Legacy date text still packages when info.json has no date key.
        # A missing Date line, a blank Date line, or an impossible YYYY-MM-DD
        # does not. Older sections are not part of this check.
        info.pop('date', None)
        legacy_body = self.notes
        changelog_path.write_text(
            '-' * 99 + '\n' + legacy_body + self.changelog[len('-' * 99 + '\n' + self.notes):])
        info_path.write_text(json.dumps(info))
        self.git('add', '--', 'changelog.txt', 'info.json')
        for path in list(self.output.iterdir()):
            path.unlink()
        self.assertEqual(self.prepare().returncode, 0)
        info['date'] = '2026-12-06'
        info_path.write_text(json.dumps(info))
        self.git('add', '--', 'info.json')
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertIn('does not match', result.stderr)
        info.pop('date')
        for replacement, message in (
            ('Date: 2026-02-30\n', 'not a real calendar day'),
            ('Date: \n', 'has no date'),
            ('Date:\n', 'must use "Date: " spacing'),
            ('Date:   \n', 'has no date'),
            ('Date:\t\n', 'tabs or trailing whitespace'),
            ('', 'has no date'),
        ):
            with self.subTest(replacement=replacement):
                body = self.notes.replace('Date: 30. 10. 2026\n', replacement)
                changelog_path.write_text('-' * 99 + '\n' + body + self.changelog[len('-' * 99 + '\n' + self.notes):])
                info_path.write_text(json.dumps(info))
                self.git('add', '--', 'changelog.txt', 'info.json')
                result = self.prepare()
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn(message, result.stderr)

    def test_undated_older_sections_do_not_block_packaging(self):
        separator = '-' * 99 + '\n'
        history = (
            separator + 'Version: 1.3.1\nDate: 2026-12-06\n  Fixes:\n    - Current release.\n'
            + separator + 'Version: 1.3.0\n  Changes:\n    - Undated like 1.3.3.\n'
            + separator + 'Version: 1.2.9\n  Changes:\n    - Undated like 1.3.2.\n'
            + separator + 'Version: 1.2.8\nDate: 30. 10. 2026\n  Fixes:\n    - Legacy date.\n'
        )
        (self.root / 'changelog.txt').write_text(history)
        info = json.loads((self.root / 'info.json').read_text())
        info['date'] = '2026-12-06'
        (self.root / 'info.json').write_text(json.dumps(info))
        self.git('add', '--', 'changelog.txt', 'info.json')
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        with zipfile.ZipFile(self.output / 'Yuoki_1.3.1.zip') as archive:
            packaged = archive.read('Yuoki_1.3.1/changelog.txt').decode()
        self.assertEqual(packaged, history)
        self.assertIn('Version: 1.3.0\n  Changes:\n    - Undated like 1.3.3.\n', packaged)
        self.assertIn('Date: 30. 10. 2026\n', packaged)

    def test_released_1_3_2_and_1_3_3_have_no_date_and_still_validate(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / 'changelog.txt').read_text()
        info = json.loads((root / 'info.json').read_text())
        sections = {}
        for part in text.split('-' * 99 + '\n'):
            if part.startswith('Version: '):
                sections[part.splitlines()[0][9:]] = part
        for version in ('1.3.2', '1.3.3'):
            self.assertFalse(any(line.startswith('Date:') for line in sections[version].splitlines()))
        require_stable_dates(info, text)
        newest = text.split('-' * 99 + '\n', 2)[1]
        self.assertTrue(newest.startswith('Version: '))
        self.assertNotEqual(newest.splitlines()[0], 'Version: 1.3.3')

    def test_release_refresh_keeps_unicode_note_filenames(self):
        self.git('config', 'user.email', 'release@example.test')
        self.git('config', 'user.name', 'Release test')
        self.git('branch', '-M', 'main')
        note = '  Bugfixes:\n    - Keep the unicode filename.\n'
        self.write_pending('café.txt', note)
        self.git('commit', '-qm', 'fix: add a unicode note')
        base = self.git('rev-parse', 'HEAD').decode().strip()
        # This environment turns quoting off. GitHub runners quote bytes above 0x80.
        quoting = {**os.environ, 'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'core.quotePath',
                   'GIT_CONFIG_VALUE_0': 'true'}
        quoted = subprocess.check_output(
            ['git', 'ls-tree', '-r', 'HEAD', '--', 'changelog/unreleased'],
            cwd=self.root, env=quoting).decode()
        self.assertIn(r'\303\251', quoted)
        self.git('config', 'core.quotePath', 'true')
        self.version_files('1.3.2')
        result = self.tool('release_metadata.py', '--notes-from', str(self.snapshot(base)), '--date', '2026-12-05')
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (self.root / 'changelog.txt').read_text()
        self.assertIn(note, text.split('-' * 99 + '\n', 2)[1])
        self.assertTrue(text.endswith(self.changelog))
        self.assertIn('Date: 30. 10. 2026\n', self.changelog)


class ReleaseDateStamp(unittest.TestCase):
    """Pending-release date behavior copied from the PFW suite, on fixture versions."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.history = SEPARATOR + 'Version: 0.1.0\nDate: 2020-01-15\n  Info:\n    - First release.\n'
        self.write_release('0.1.1')
        self.source = self.note_source('  Bugfixes:\n    - Keep delivered cargo.\n')

    def write_release(self, version, info_date=None, indent=2):
        info = {'name': 'Yuoki', 'version': version, 'title': 'Example', 'author': 'tester'}
        if info_date is not None:
            info['date'] = info_date
        (self.root / 'info.json').write_text(json.dumps(info, indent=indent) + '\n')
        github = self.root / '.github'
        github.mkdir(exist_ok=True)
        (github / 'version.txt').write_text(version + '\n')
        manifest = self.root / LAYOUT['manifest']
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text('{ ".": "' + version + '" }\n')
        (self.root / 'changelog.txt').write_text(self.history)

    def note_source(self, fragment):
        source = self.root / 'main-notes'
        if source.exists():
            shutil.rmtree(source)
        notes = source / 'changelog' / 'unreleased'
        notes.mkdir(parents=True)
        (source / 'changelog.txt').write_text(self.history)
        (notes / 'fix.txt').write_text(fragment)
        (notes / 'README.md').write_text('not a player note\n')
        (notes / '.gitkeep').write_text('')
        return source

    def pending_and_history(self):
        text = (self.root / 'changelog.txt').read_text()
        pending, marker, older = text.partition(SEPARATOR + 'Version: 0.1.0\n')
        self.assertEqual(marker, SEPARATOR + 'Version: 0.1.0\n')
        return pending, older

    def test_same_version_refresh_stamps_pending_date_and_folds_fragments(self):
        older = SEPARATOR + 'Version: 0.1.0\nDate: 30. 10. 2026\n  Info:\n    - First release.\n'
        current = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-10-09\n  Changes:\n'
                   '    - Existing note.\n' + older)
        self.history = current
        self.write_release('0.1.1', info_date='2026-10-09')
        self.source = self.note_source('  Changes:\n    - Added from a fragment.\n')
        finalize(self.root, '2026-12-07', self.source)
        text = (self.root / 'changelog.txt').read_text()
        pending, marker, kept = text.partition(SEPARATOR + 'Version: 0.1.0\n')
        self.assertEqual(marker, SEPARATOR + 'Version: 0.1.0\n')
        self.assertIn('Version: 0.1.1\nDate: 2026-12-07\n', pending)
        self.assertNotIn('2026-10-09', pending)
        self.assertIn('    - Existing note.\n', pending)
        self.assertIn('    - Added from a fragment.\n', pending)
        self.assertEqual(kept, 'Date: 30. 10. 2026\n  Info:\n    - First release.\n')
        self.assertEqual(json.loads((self.root / 'info.json').read_text())['date'], '2026-12-07')
        finalize(self.root, '2026-12-08', self.source)
        again = (self.root / 'changelog.txt').read_text()
        pending, _, kept = again.partition(SEPARATOR + 'Version: 0.1.0\n')
        self.assertIn('Date: 2026-12-08\n', pending)
        self.assertNotIn('Date: 2026-12-07', pending)
        self.assertEqual(again.count('Added from a fragment.'), 1)
        self.assertEqual(kept, 'Date: 30. 10. 2026\n  Info:\n    - First release.\n')

    def test_same_version_refresh_keeps_crlf_older_bytes(self):
        older = (SEPARATOR + 'Version: 0.1.0\nDate: 2016-10-23\n  Info:\n'
                 '    - still unfinished, but now aviable\n').replace('\n', '\r\n').encode()
        current = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-10-09\n  Changes:\n'
                   '    - Existing note.\n').encode() + older
        self.write_release('0.1.1', info_date='2026-10-09')
        self.source = self.note_source('  Bugfixes:\n    - Added from a fragment.\n')
        (self.root / 'changelog.txt').write_bytes(current)
        (self.source / 'changelog.txt').write_bytes(current)
        finalize(self.root, '2026-12-07', self.source)
        written = (self.root / 'changelog.txt').read_bytes()
        self.assertTrue(written.endswith(older), written)
        pending = written[:-len(older)]
        self.assertIn(b'Version: 0.1.1\nDate: 2026-12-07\n', pending)
        self.assertIn(b'    - Existing note.\n', pending)
        self.assertIn(b'    - Added from a fragment.\n', pending)
        self.assertNotIn(b'2016-10-23', pending)

    def test_stamping_the_committed_changelog_changes_only_the_pending_date(self):
        import re
        from release_metadata import _section_slice, stamp_current_section
        original = (Path(__file__).resolve().parents[1] / 'changelog.txt').read_text()
        head, older = _section_slice(original)
        match = re.search(r'(?m)^Date:[^\r\n]*', head)
        self.assertIsNotNone(match)
        day = '2031-02-03'
        if match.group(0) == f'Date: {day}':
            day = '2031-02-04'
        stamped = stamp_current_section(original, None, day)
        self.assertTrue(stamped.endswith(older))
        pending = stamped[:-len(older)] if older else stamped
        self.assertNotEqual(match.group(0), f'Date: {day}')
        self.assertEqual(pending, head[:match.start()] + f'Date: {day}' + head[match.end():])
        version = re.search(r'(?m)^Version:[^\r\n]*', head)
        self.assertIsNotNone(version)
        self.assertIn(version.group(0), pending)

    def test_explicit_date_overrides_a_prepared_section_without_notes(self):
        finalize(self.root, '2026-11-04', self.source)
        kept = (self.root / 'changelog.txt').read_text()
        finalize(self.root)
        self.assertEqual((self.root / 'changelog.txt').read_text(), kept)
        self.assertEqual(json.loads((self.root / 'info.json').read_text())['date'], '2026-11-04')
        finalize(self.root, '2026-12-01')
        pending, older = self.pending_and_history()
        self.assertIn('Date: 2026-12-01\n', pending)
        self.assertNotIn('Date: 2026-11-04', pending)
        self.assertEqual(older, 'Date: 2020-01-15\n  Info:\n    - First release.\n')
        self.assertEqual(json.loads((self.root / 'info.json').read_text())['date'], '2026-12-01')

    def test_separator_like_entry_is_not_a_section_boundary(self):
        from release_metadata import stamp_current_section
        divider = '    - A divider: ' + ('-' * 99) + '\n'
        older = SEPARATOR + 'Version: 0.1.0\nDate: 2020-01-15\n  Info:\n    - First release.\n'
        current = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-10-09\n  Changes:\n'
                   + divider + '    - Keep this entry too.\n' + older)
        stamped = stamp_current_section(current, '  Bugfixes:\n    - Added from a fragment.\n', '2026-12-07')
        self.assertIn(divider, stamped)
        self.assertTrue(stamped.endswith(older))
        require_stable_dates({'name': 'Yuoki', 'version': '0.1.1', 'date': '2026-12-07'}, stamped)
        self.history = current
        self.write_release('0.1.1', info_date='2026-10-09')
        self.source = self.note_source('  Bugfixes:\n    - Added from a fragment.\n')
        (self.root / 'changelog.txt').write_text(current)
        (self.source / 'changelog.txt').write_text(current)
        finalize(self.root, '2026-12-07', self.source)
        written = (self.root / 'changelog.txt').read_text()
        self.assertIn(divider, written)
        self.assertTrue(written.endswith(older))

    def test_shared_continuation_is_not_a_duplicate_entry(self):
        from changelog import collect
        from release_metadata import stamp_current_section
        shared = '      in the War Material Factory.\n'
        first = self.root / 'one.txt'
        second = self.root / 'two.txt'
        first.write_text('  Changes:\n    - First recipe.\n' + shared)
        second.write_text('  Changes:\n    - Second recipe.\n' + shared)
        text = collect([first, second])
        self.assertEqual(text.count(shared), 2)
        first.write_text('  Changes:\n    - Same recipe.\n' + shared)
        second.write_text('  Changes:\n    - Same recipe.\n' + shared)
        with self.assertRaises(ValueError):
            collect([first, second])
        current = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-10-09\n  Changes:\n'
                   '    - First recipe.\n' + shared
                   + SEPARATOR + 'Version: 0.1.0\nDate: 2020-01-15\n  Info:\n    - Old.\n')
        stamped = stamp_current_section(
            current, '  Changes:\n    - Second recipe.\n' + shared, '2026-12-07')
        self.assertEqual(stamped.count(shared), 2)
        self.assertIn('    - Second recipe.\n', stamped)

    def test_crlf_pending_section_keeps_its_line_endings(self):
        from release_metadata import stamp_current_section
        older = (SEPARATOR + 'Version: 0.1.0\nDate: 2016-10-23\n  Info:\n    - Old.\n').replace('\n', '\r\n')
        head = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-10-09\n  Changes:\n'
                '    - Existing note.\n\n').replace('\n', '\r\n')
        stamped = stamp_current_section(head + older, None, '2026-12-07')
        self.assertTrue(stamped.endswith(older))
        pending = stamped[:-len(older)]
        self.assertIn('Date: 2026-12-07\r\n', pending)
        self.assertIn('    - Existing note.\r\n', pending)
        self.assertTrue(pending.endswith('\r\n\r\n'))
        folded = stamp_current_section(head + older, '  Bugfixes:\n    - Added.\n', '2026-12-07')
        self.assertTrue(folded.endswith(older))
        self.assertIn('    - Added.\n', folded)
        bare = head.replace('Date: 2026-10-09', 'Date:2026-10-09')
        replaced = stamp_current_section(bare + older, None, '2026-12-07')
        self.assertEqual(replaced[:-len(older)].count('Date:'), 1)
        self.assertIn('Date: 2026-12-07\r\n', replaced)

    def test_dangling_unreleased_symlink_is_rejected(self):
        from release_metadata import fragment_files
        link = self.root / 'changelog' / 'unreleased'
        link.parent.mkdir()
        link.symlink_to(self.root / 'missing-notes')
        with self.assertRaisesRegex(ValueError, 'changelog/unreleased must be a directory'):
            fragment_files(link)

    def test_stale_release_branch_skips_finalize_without_failing(self):
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/release-please.yml').read_text()
        step = workflow.split('      - name: Finalize player notes on the verified release branch\n', 1)[1]
        step = step.split('\n      - name:', 1)[0]
        self.assertIn('if ! git merge-base --is-ancestor "$GITHUB_SHA" "$head"; then', step)
        self.assertNotRegex(step, r'(?m)^          git merge-base --is-ancestor')
        docs = (Path(__file__).resolve().parents[1] / 'docs/releases.md').read_text()
        self.assertIn('branch onto that main commit', docs)
        self.assertIn('always-update', docs)
        guard = step.split('if ! git merge-base --is-ancestor "$GITHUB_SHA" "$head"; then\n', 1)[1]
        guard = 'if ! git merge-base --is-ancestor "$GITHUB_SHA" "$head"; then\n' + guard.split('\n          fi\n', 1)[0] + '\nfi\n'
        git_dir = self.root / 'bin'
        git_dir.mkdir()
        git = git_dir / 'git'
        git.write_text('#!/bin/sh\nexit "$GIT_EXIT"\n')
        git.chmod(0o755)
        env = {**os.environ, 'PATH': str(git_dir) + os.pathsep + os.environ['PATH'],
               'GITHUB_SHA': 'a' * 40, 'head': 'b' * 40, 'number': '11', 'GIT_EXIT': '1'}
        stale = subprocess.run(['bash', '-e', '-c', guard], capture_output=True, text=True, env=env)
        self.assertEqual(stale.returncode, 0, stale.stderr)
        self.assertIn('not based on this main commit', stale.stdout)
        env['GIT_EXIT'] = '0'
        fresh = subprocess.run(['bash', '-e', '-c', guard + 'echo continued\n'],
                               capture_output=True, text=True, env=env)
        self.assertEqual(fresh.returncode, 0, fresh.stderr)
        self.assertIn('continued', fresh.stdout)

    def test_prepare_job_runs_the_real_command_for_the_pacific_day(self):
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/release-please.yml').read_text()
        command = None
        for line in workflow.splitlines():
            code = line.split('#', 1)[0].strip()
            if 'release_metadata.py' not in code:
                continue
            self.assertIsNone(command)
            command = code
        self.assertEqual(command, 'python3 tools/release_metadata.py --notes-from "$source"')
        docs = (Path(__file__).resolve().parents[1] / 'docs/releases.md').read_text()
        self.assertIn('The release workflow does not pass a date', docs)

    def test_readme_placeholder_is_not_a_player_note(self):
        release_notes = self.root / 'changelog' / 'unreleased'
        release_notes.mkdir(parents=True)
        (release_notes / 'fix.txt').write_text('  Bugfixes:\n    - From the release worktree.\n')
        (release_notes / 'README.md').write_text('placeholder\n')
        (release_notes / '.gitkeep').write_text('')
        self.assertTrue((release_notes / 'fix.txt').is_file())
        finalize(self.root, '2026-11-04', self.source)
        text = (self.root / 'changelog.txt').read_text()
        self.assertNotIn('not a player note', text)
        self.assertNotIn('From the release worktree.', text)
        self.assertIn('    - Keep delivered cargo.\n', text)
        self.assertFalse((release_notes / 'fix.txt').exists())
        self.assertTrue((release_notes / 'README.md').is_file())
        self.assertTrue((release_notes / '.gitkeep').is_file())
        self.assertTrue((self.source / 'changelog' / 'unreleased' / 'fix.txt').is_file())

    def test_noncanonical_release_day_is_rejected_before_writing(self):
        from release_metadata import write_info_date
        original_info = (self.root / 'info.json').read_text()
        original_changelog = (self.root / 'changelog.txt').read_text()
        for value in ('2026-W01-1', '20261207', '2026-02-30'):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, 'YYYY-MM-DD'):
                    finalize(self.root, value, self.source)
                self.assertEqual((self.root / 'info.json').read_text(), original_info)
                self.assertEqual((self.root / 'changelog.txt').read_text(), original_changelog)
                with self.assertRaisesRegex(ValueError, 'YYYY-MM-DD'):
                    write_info_date(self.root, value)
                self.assertEqual((self.root / 'info.json').read_text(), original_info)

    def test_shared_continuation_finalizes_and_exact_duplicate_does_not(self):
        shared = '      in the War Material Factory.\n'
        folded = self.root / 'fold-notes'
        notes = folded / 'changelog' / 'unreleased'
        notes.mkdir(parents=True)
        (folded / 'changelog.txt').write_text(self.history)
        (notes / 'one.txt').write_text('  Changes:\n    - First recipe.\n' + shared)
        (notes / 'two.txt').write_text('  Changes:\n    - Second recipe.\n' + shared)
        release_notes = self.root / 'changelog' / 'unreleased'
        release_notes.mkdir(parents=True)
        (release_notes / 'local.txt').write_text('  Changes:\n    - From the release tree.\n')
        finalize(self.root, '2026-12-07', folded)
        text = (self.root / 'changelog.txt').read_text()
        self.assertEqual(text.count(shared), 2)
        self.assertIn('    - First recipe.\n', text)
        self.assertIn('    - Second recipe.\n', text)
        self.assertFalse((release_notes / 'local.txt').exists())

        published = (self.root / 'changelog.txt').read_text()
        before_info = (self.root / 'info.json').read_text()
        entry = '    - Same recipe.\n      in the same building.\n'
        (notes / 'one.txt').write_text('  Changes:\n' + entry)
        (notes / 'two.txt').write_text('  Changes:\n' + entry)
        (release_notes / 'local.txt').write_text('  Changes:\n    - Keep this file.\n')
        with self.assertRaisesRegex(ValueError, 'Duplicate changelog'):
            finalize(self.root, '2026-12-08', folded)
        self.assertEqual((self.root / 'changelog.txt').read_text(), published)
        self.assertEqual((self.root / 'info.json').read_text(), before_info)
        self.assertTrue((release_notes / 'local.txt').is_file())
        self.assertTrue((notes / 'one.txt').is_file())
        self.assertTrue((notes / 'two.txt').is_file())

        duplicate = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-12-07\n  Changes:\n'
                     + entry + entry + self.history)
        (release_notes / 'local.txt').unlink()
        (self.root / 'changelog.txt').write_text(duplicate)
        with self.assertRaisesRegex(ValueError, 'Duplicate changelog entry'):
            finalize(self.root, '2026-12-09')
        self.assertEqual((self.root / 'changelog.txt').read_text(), duplicate)
        self.assertEqual((self.root / 'info.json').read_text(), before_info)

    def test_local_retry_rejects_unspaced_date_header(self):
        current = (SEPARATOR + 'Version: 0.1.1\nDate:2026-11-04\n  Info:\n'
                   '    - Kept.\n' + self.history)
        self.write_release('0.1.1')
        (self.root / 'changelog.txt').write_text(current)
        with self.assertRaisesRegex(ValueError, 'Stable release date header must use'):
            finalize(self.root)

    def test_retry_rejects_a_malformed_section_before_changing_metadata(self):
        current = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-12-07\n  Changes:\n'
                   '    - Note.\t\n' + self.history)
        self.write_release('0.1.1')
        (self.root / 'changelog.txt').write_text(current)
        before_info = (self.root / 'info.json').read_text()
        with self.assertRaisesRegex(ValueError, 'tabs or trailing whitespace'):
            finalize(self.root)
        self.assertEqual((self.root / 'changelog.txt').read_text(), current)
        self.assertEqual((self.root / 'info.json').read_text(), before_info)

    def test_heading_only_newest_section_is_rejected_before_writing(self):
        current = SEPARATOR + 'Version: 0.1.1\nDate: 2026-10-09\n  Changes:\n' + self.history
        self.write_release('0.1.1', info_date='2026-10-09')
        (self.root / 'changelog.txt').write_text(current)
        before_info = (self.root / 'info.json').read_text()
        with self.assertRaisesRegex(ValueError, 'Newest changelog section must contain entries'):
            finalize(self.root, '2026-12-07')
        self.assertEqual((self.root / 'changelog.txt').read_text(), current)
        self.assertEqual((self.root / 'info.json').read_text(), before_info)

    def test_real_changelog_history_still_passes_note_validation(self):
        root = Path(__file__).resolve().parents[1]
        text = _run_real_changelog_history_check(root)
        self.assertIn('Version: 1.3.2\n', text)
        self.assertIn('Version: 1.3.3\n', text)
        self.assertIn('Version: 1.1.03\n', text)
        self.assertNotIn('Date:', text.split('Version: 1.3.2\n', 1)[1].split('Version: 1.3.1\n', 1)[0])

    def test_history_validation_survives_release_branch_refresh(self):
        import re
        from release_metadata import _newest_version, _section_slice, validate_notes
        root = Path(__file__).resolve().parents[1]
        text = (root / 'changelog.txt').read_text()
        head, older = _section_slice(text)
        refreshed_head = re.sub(r'(?m)^Date:[^\r\n]*', 'Date: 2031-02-03', head, count=1)
        self.assertNotEqual(refreshed_head, head)
        refreshed = refreshed_head + older
        validate_notes(refreshed, _newest_version(refreshed))
        changelog_version = _newest_version(text)
        bumped = '.'.join(
            str(int(part) + (index == 2)) for index, part in enumerate(changelog_version.split('.')))
        with self.assertRaisesRegex(ValueError, 'Changelog top version does not match'):
            validate_notes(text, bumped)
        validate_notes(text, changelog_version)

    def test_real_history_check_ignores_interim_info_json_version(self):
        from release_metadata import _newest_version, validate_notes
        repo = Path(__file__).resolve().parents[1]
        shutil.copy(repo / 'changelog.txt', self.root / 'changelog.txt')
        text = (self.root / 'changelog.txt').read_text()
        changelog_version = _newest_version(text)
        info = json.loads((repo / 'info.json').read_text())
        info['version'] = '.'.join(
            str(int(part) + (index == 2)) for index, part in enumerate(changelog_version.split('.')))
        (self.root / 'info.json').write_text(json.dumps(info) + '\n')
        self.assertNotEqual(info['version'], changelog_version)
        with self.assertRaisesRegex(ValueError, 'Changelog top version does not match'):
            validate_notes(text, json.loads((self.root / 'info.json').read_text())['version'])
        text = _run_real_changelog_history_check(self.root)
        self.assertIn('Version: 1.3.2\n', text)
        self.assertIn('Version: 1.3.3\n', text)
        self.assertIn('Version: 1.1.03\n', text)
        self.assertNotIn('Date:', text.split('Version: 1.3.2\n', 1)[1].split('Version: 1.3.1\n', 1)[0])

    def _git(self, *args, check=True):
        result = subprocess.run(['git', *args], cwd=self.root, capture_output=True, text=True)
        if check and result.returncode != 0:
            raise AssertionError(result.stderr or result.stdout)
        return result

    def _commit_release(self):
        self._git('init', '-q')
        self._git('config', 'user.email', 'release@example.test')
        self._git('config', 'user.name', 'Release test')
        self._git('add', '-A')
        self._git('commit', '-qm', 'fixture')

    def test_date_restamp_refuses_a_released_tag(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n  Info:\n'
                '    - Pending.\n' + self.history)
        (self.root / 'changelog.txt').write_text(text)
        self._commit_release()
        before_info = (self.root / 'info.json').read_text()
        finalize(self.root, '2026-12-01')
        self.assertIn('Date: 2026-12-01\n', (self.root / 'changelog.txt').read_text())
        (self.root / 'changelog.txt').write_text(text)
        (self.root / 'info.json').write_text(before_info)
        self._git('tag', 'v0.1.1')
        with self.assertRaisesRegex(ValueError, 'Release tag v0.1.1 already exists'):
            finalize(self.root, '2031-04-05')
        self.assertEqual((self.root / 'changelog.txt').read_text(), text)
        self.assertEqual((self.root / 'info.json').read_text(), before_info)
        finalize(self.root)
        self.assertEqual((self.root / 'changelog.txt').read_text(), text)
        self._git('tag', 'v0.1.10')
        self._git('tag', '-d', 'v0.1.1')
        finalize(self.root, '2026-12-08')
        self.assertIn('Date: 2026-12-08\n', (self.root / 'changelog.txt').read_text())

    def test_date_restamp_refuses_a_tag_on_origin(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n  Info:\n'
                '    - Pending.\n' + self.history)
        (self.root / 'changelog.txt').write_text(text)
        self._commit_release()
        remote = self.root / 'origin.git'
        subprocess.run(['git', 'init', '-q', '--bare', str(remote)], check=True, cwd=self.root.parent)
        self._git('remote', 'add', 'origin', str(remote))
        self._git('tag', 'v0.1.1')
        subprocess.run(['git', 'push', '-q', 'origin', 'v0.1.1'], cwd=self.root, check=True)
        self._git('tag', '-d', 'v0.1.1')
        before_info = (self.root / 'info.json').read_text()
        with self.assertRaisesRegex(ValueError, 'exists on origin'):
            finalize(self.root, '2026-12-01')
        self.assertEqual((self.root / 'changelog.txt').read_text(), text)
        self.assertEqual((self.root / 'info.json').read_text(), before_info)
        self._git('remote', 'set-url', 'origin', str(self.root / 'missing.git'))
        with self.assertRaisesRegex(ValueError, 'Could not check origin for release tag v0.1.1'):
            finalize(self.root, '2026-12-01')
        self.assertEqual((self.root / 'changelog.txt').read_text(), text)
        self.assertEqual((self.root / 'info.json').read_text(), before_info)

    def test_local_retry_rejects_tab_only_date_header(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        (self.root / 'changelog.txt').write_text(
            SEPARATOR + 'Version: 0.1.1\nDate:\t\n  Info:\n    - Pending.\n' + self.history)
        with self.assertRaisesRegex(ValueError, 'tabs or trailing whitespace'):
            finalize(self.root)

    def test_local_retry_strips_spaces_only_date_header(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate:   \n  Info:\n    - Pending.\n' + self.history)
        expected = (SEPARATOR + 'Version: 0.1.1\n  Info:\n    - Pending.\n' + self.history)
        (self.root / 'changelog.txt').write_text(text)
        finalize(self.root)
        self.assertEqual((self.root / 'changelog.txt').read_text(), expected)
        self.assertNotIn('date', json.loads((self.root / 'info.json').read_text()))

    def test_local_retry_strips_blank_date_preserves_crlf_history(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        crlf_older = (SEPARATOR + 'Version: 0.1.0\r\nDate: 2020-01-15\r\n  Info:\r\n'
                      '    - First release.\r\n')
        text = (SEPARATOR + 'Version: 0.1.1\nDate:\n  Info:\n    - Pending.\n' + crlf_older)
        expected = (SEPARATOR + 'Version: 0.1.1\n  Info:\n    - Pending.\n' + crlf_older)
        (self.root / 'changelog.txt').write_bytes(text.encode('utf-8'))
        finalize(self.root)
        self.assertEqual((self.root / 'changelog.txt').read_bytes(), expected.encode('utf-8'))
        self.assertNotIn('date', json.loads((self.root / 'info.json').read_text()))

    def test_date_restamp_uses_the_release_please_tag_format(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n  Info:\n'
                '    - Pending.\n' + self.history)
        (self.root / 'changelog.txt').write_text(text)
        config = {
            'packages': {
                '.': {'include-component-in-tag': True, 'component': 'Yuoki'},
            },
        }
        (self.root / '.github' / 'release-please-config.json').write_text(json.dumps(config) + '\n')
        self._commit_release()
        self._git('tag', 'v0.1.1')
        finalize(self.root, '2026-12-01')
        self.assertIn('Date: 2026-12-01\n', (self.root / 'changelog.txt').read_text())
        (self.root / 'changelog.txt').write_text(text)
        self._git('tag', 'Yuoki-v0.1.1')
        with self.assertRaisesRegex(ValueError, 'Release tag Yuoki-v0.1.1 already exists'):
            finalize(self.root, '2031-04-05')
        self.assertIn('Date: 2026-11-04\n', (self.root / 'changelog.txt').read_text())

    def test_blank_date_line_counts_as_missing_for_stable_packages(self):
        text = (SEPARATOR + 'Version: 0.1.1\nDate:   \n  Info:\n'
                '    - Kept.\n' + self.history)
        (self.root / 'changelog.txt').write_text(text)
        with self.assertRaisesRegex(ValueError, 'no date'):
            require_stable_dates({'name': 'Yuoki', 'version': '0.1.1'}, text)
        spaced = text.replace('Date:   \n', 'Date: \n')
        with self.assertRaisesRegex(ValueError, 'no date'):
            require_stable_dates({'name': 'Yuoki', 'version': '0.1.1'}, spaced)

    def test_unspaced_duplicate_date_is_rejected(self):
        from release_metadata import validate_notes
        text = (SEPARATOR + 'Version: 0.1.1\nDate:2026-11-04\nDate: 2026-12-01\n  Info:\n'
                '    - Kept.\n' + self.history)
        with self.assertRaisesRegex(ValueError, 'Duplicate changelog date'):
            validate_notes(text, '0.1.1')

    def test_local_retry_rejects_a_newest_section_without_entries(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n' + self.history)
        (self.root / 'changelog.txt').write_text(text)
        with self.assertRaisesRegex(ValueError, 'must contain entries'):
            finalize(self.root)

    def test_linked_worktree_local_tag_blocks_date_restamp(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n  Info:\n'
                '    - Pending.\n' + self.history)
        (self.root / 'changelog.txt').write_text(text)
        self._commit_release()
        self._git('commit', '--amend', '--no-edit')
        worktree = self.root.parent / 'linked-wt'
        subprocess.run(
            ['git', 'worktree', 'add', '-q', str(worktree), '-b', 'player-notes'],
            cwd=self.root, check=True)
        self.addCleanup(
            lambda: subprocess.run(
                ['git', 'worktree', 'remove', '-f', str(worktree)],
                cwd=self.root, check=False, capture_output=True))
        self._git('tag', 'v0.1.1')
        before_changelog = (worktree / 'changelog.txt').read_text()
        before_info = (worktree / 'info.json').read_text()
        with self.assertRaisesRegex(ValueError, 'Release tag v0.1.1 already exists'):
            finalize(worktree, '2031-04-05')
        self.assertEqual((worktree / 'changelog.txt').read_text(), before_changelog)
        self.assertEqual((worktree / 'info.json').read_text(), before_info)

    def test_nested_root_checks_release_tags(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        nested = self.root / 'mod'
        nested.mkdir()
        for name in ('info.json', 'changelog.txt'):
            shutil.copy2(self.root / name, nested / name)
        nested_github = nested / '.github'
        nested_github.mkdir()
        for name in ('version.txt', '.release-please-manifest.json'):
            shutil.copy2(self.root / '.github' / name, nested_github / name)
        self._commit_release()
        self._git('tag', 'v0.1.1')
        with self.assertRaisesRegex(ValueError, 'Release tag v0.1.1 already exists'):
            finalize(nested, '2031-04-05')

    def test_nested_root_defaults_component_in_tag_when_flag_omitted(self):
        config = {
            'packages': {
                'mod': {'component': 'nested_mod'},
            },
        }
        (self.root / '.github' / 'release-please-config.json').write_text(json.dumps(config) + '\n')
        self.write_release('0.1.1', info_date='2026-11-04')
        nested = self.root / 'mod'
        nested.mkdir()
        for name in ('info.json', 'changelog.txt'):
            shutil.copy2(self.root / name, nested / name)
        nested_github = nested / '.github'
        nested_github.mkdir()
        for name in ('version.txt', '.release-please-manifest.json'):
            shutil.copy2(self.root / '.github' / name, nested_github / name)
        self._commit_release()
        self._git('tag', 'nested_mod-v0.1.1')
        with self.assertRaisesRegex(ValueError, 'Release tag nested_mod-v0.1.1 already exists'):
            finalize(nested, '2031-04-05')

    def test_nested_root_uses_release_please_package_path_for_tags(self):
        config = {
            'include-component-in-tag': True,
            'packages': {
                'mod': {'component': 'nested_mod', 'include-component-in-tag': True},
            },
        }
        (self.root / '.github' / 'release-please-config.json').write_text(json.dumps(config) + '\n')
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n  Info:\n'
                '    - Pending.\n' + self.history)
        nested = self.root / 'mod'
        nested.mkdir()
        (nested / 'info.json').write_text((self.root / 'info.json').read_text())
        (nested / 'changelog.txt').write_text(text)
        nested_github = nested / '.github'
        nested_github.mkdir()
        for name in ('version.txt', '.release-please-manifest.json'):
            shutil.copy2(self.root / '.github' / name, nested_github / name)
        self._commit_release()
        self._git('tag', 'nested_mod-v0.1.1')
        with self.assertRaisesRegex(ValueError, 'Release tag nested_mod-v0.1.1 already exists'):
            finalize(nested, '2031-04-05')

    def test_nested_root_uses_checkout_release_please_tag_format(self):
        config = {
            'include-component-in-tag': True,
            'packages': {'.': {'component': 'Yuoki'}},
        }
        (self.root / '.github' / 'release-please-config.json').write_text(json.dumps(config) + '\n')
        self.write_release('0.1.1', info_date='2026-11-04')
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n  Info:\n'
                '    - Pending.\n' + self.history)
        nested = self.root / 'mod'
        nested.mkdir()
        (nested / 'info.json').write_text((self.root / 'info.json').read_text())
        (nested / 'changelog.txt').write_text(text)
        nested_github = nested / '.github'
        nested_github.mkdir()
        for name in ('version.txt', '.release-please-manifest.json'):
            shutil.copy2(self.root / '.github' / name, nested_github / name)
        self._commit_release()
        self._git('tag', 'Yuoki-v0.1.1')
        before_info = (nested / 'info.json').read_text()
        with self.assertRaisesRegex(ValueError, 'Release tag Yuoki-v0.1.1 already exists'):
            finalize(nested, '2031-04-05')
        self.assertEqual((nested / 'changelog.txt').read_text(), text)
        self.assertEqual((nested / 'info.json').read_text(), before_info)

    def test_blank_date_header_allows_fragment_fold(self):
        from release_metadata import stamp_current_section
        current = (SEPARATOR + 'Version: 0.1.1\nDate:   \n  Info:\n'
                   '    - Existing note.\n' + self.history)
        folded = stamp_current_section(current, '  Bugfixes:\n    - Added.\n', '2026-12-07')
        self.assertIn('Date: 2026-12-07\n', folded)
        self.assertIn('    - Added.\n', folded)
        self.assertIn('    - Existing note.\n', folded)
        pending, _marker, _older = folded.partition(SEPARATOR + 'Version: 0.1.0\n')
        self.assertEqual(pending.count('Date:'), 1)
        self.assertNotIn('Date:   \n', pending)

    def test_stable_packaging_rejects_a_second_date_header(self):
        text = (SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\nDate: 2026-12-01\n  Info:\n'
                '    - Kept.\n' + self.history)
        with self.assertRaisesRegex(ValueError, 'Duplicate changelog date'):
            require_stable_dates({'name': 'Yuoki', 'version': '0.1.1', 'date': '2026-11-04'}, text)

    def test_unreadable_parent_git_refuses_nested_restamp(self):
        from release_metadata import _refuse_released_restamp
        nested = self.root / 'mod'
        nested.mkdir()
        with patch('release_metadata._git_metadata_on_path', return_value=True):
            from release_metadata import _GitRun
            with patch('release_metadata._git', return_value=_GitRun(
                    ('git',), 128, '', 'fatal: not a git repository')):
                with self.assertRaisesRegex(ValueError, 'Could not read this checkout as a git work tree'):
                    _refuse_released_restamp(nested, '0.1.1')

    def test_date_restamp_requires_git(self):
        self.write_release('0.1.1', info_date='2026-11-04')
        (self.root / 'changelog.txt').write_text(
            SEPARATOR + 'Version: 0.1.1\nDate: 2026-11-04\n  Info:\n    - Pending.\n' + self.history)
        with patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}):
            with patch('release_metadata.shutil.which', return_value=None):
                with self.assertRaisesRegex(ValueError, 'git is required'):
                    finalize(self.root, '2026-12-01')

    def test_origin_lookup_uses_a_timeout(self):
        from release_metadata import _git
        from release_metadata import _GitRun
        with patch('release_metadata.subprocess.run') as run:
            run.return_value = _GitRun((), 0, '', '')
            _git(self.root, 'ls-remote', '--exit-code', 'origin', 'refs/tags/v0.0.1', timeout=30)
            self.assertEqual(run.call_args.kwargs['timeout'], 30)

    def test_origin_tag_lookup_timeout_is_controlled(self):
        from release_metadata import _GitRun, _refuse_released_restamp, _git
        self._commit_release()
        with patch('release_metadata._git') as git_mock:
            def side_effect(root, *args, timeout=None):
                if args[:2] == ('ls-remote', '--exit-code'):
                    return _GitRun((), 124, '', 'timed out')
                return _git(root, *args, timeout=timeout)
            git_mock.side_effect = side_effect
            with patch('release_metadata._origin_configured', return_value=True):
                with self.assertRaisesRegex(ValueError, 'Could not check origin for release tag'):
                    _refuse_released_restamp(self.root, '9.9.9')

    def test_release_tag_honors_top_level_tag_separator(self):
        config = {
            'include-component-in-tag': True,
            'tag-separator': '/',
            'packages': {'.': {'component': 'Yuoki'}},
        }
        (self.root / '.github' / 'release-please-config.json').write_text(json.dumps(config) + '\n')
        from release_metadata import release_tag
        self.assertEqual(release_tag(self.root, '1.2.3'), 'Yuoki/v1.2.3')

    def test_release_tag_null_package_separator_inherits_top_level(self):
        config = {
            'include-component-in-tag': True,
            'tag-separator': '/',
            'packages': {'.': {'component': 'Yuoki', 'tag-separator': None}},
        }
        (self.root / '.github' / 'release-please-config.json').write_text(json.dumps(config) + '\n')
        from release_metadata import release_tag
        self.assertEqual(release_tag(self.root, '1.2.3'), 'Yuoki/v1.2.3')

    def test_release_tag_honors_top_level_include_component_in_tag(self):
        config = {
            'include-component-in-tag': True,
            'packages': {'.': {'component': 'Yuoki'}},
        }
        (self.root / '.github' / 'release-please-config.json').write_text(json.dumps(config) + '\n')
        from release_metadata import release_tag
        self.assertEqual(release_tag(self.root, '1.2.3'), 'Yuoki-v1.2.3')

    def test_workflow_superseded_gate_skips_only_player_note_prep(self):
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/release-please.yml').read_text()
        self.assertIn('Skip normal runs superseded on main', workflow)
        self.assertIn('gh api "repos/$GH_REPO/git/ref/heads/main" --jq .object.sha', workflow)
        release_marker = '      - uses: googleapis/release-please-action@'
        release_step = release_marker + workflow.split(release_marker, 1)[1].split('\n      - name:', 1)[0]
        self.assertIn("if: inputs.retry_tag == ''", release_step)
        self.assertNotIn('superseded', release_step)
        finalize_step = workflow.split(
            '      - name: Finalize player notes on the verified release branch\n', 1)[1]
        finalize_step = finalize_step.split('\n      - name:', 1)[0]
        self.assertIn("inputs.retry_tag == '' && steps.main_run.outputs.superseded != 'true'", finalize_step)
        propose_step = release_marker + workflow.split(release_marker, 2)[2].split('\n      - name:', 1)[0]
        self.assertIn("steps.main_run.outputs.superseded != 'true'", propose_step)


class FragmentGrammarTests(unittest.TestCase):
    def test_trailing_empty_category_is_rejected(self):
        from changelog import entries
        with self.assertRaisesRegex(ValueError, 'empty category Changes'):
            list(entries('  Info:\n    - Kept.\n  Changes:\n', 'trailing.txt'))


class ReleaseWorkflowGuard(unittest.TestCase):
    def test_failed_main_tip_lookup_is_not_a_stale_notice(self):
        workflow = (Path(__file__).resolve().parents[1] /
                    '.github/workflows/release-please.yml').read_text()
        self.assertNotIn('ls-remote --exit-code origin refs/heads/main | cut', workflow)
        finalize = workflow.split(
            '      - name: Finalize player notes on the verified release branch\n', 1)[1]
        finalize = finalize.split('\n      - name:', 1)[0]
        push = workflow.split('      - name: Push finalized player notes\n', 1)[1]
        notes_at = finalize.index('python3 tools/release_metadata.py --notes-from "$source"')
        self.assertLess(finalize.rindex('main="$(read_main_tip)"', 0, notes_at), notes_at)
        self.assertLess(push.index('main="$(read_main_tip)"'), push.index('credential.helper=!gh auth git-credential'))

        def run_block(step, start, end):
            chunk = step[step.index(start):]
            chunk = chunk[:chunk.index(end) + len(end)]
            return '\n'.join(line[10:] for line in chunk.splitlines()) + '\n'

        script_dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(script_dir))
        git = script_dir / 'git'
        git.write_text('#!/bin/sh\nif [ "$1" = ls-remote ]; then exit 2; fi\nexit 0\n')
        git.chmod(0o755)
        env = {**os.environ, 'PATH': str(script_dir) + os.pathsep + os.environ['PATH'],
               'GITHUB_SHA': 'a' * 40}
        for step in (finalize, push):
            script = (
                run_block(step, '          read_main_tip() {', '\n          }\n')
                + run_block(step, '          main="$(read_main_tip)"\n', '\n          fi\n')
            )
            failed = subprocess.run(['bash', '-e', '-c', script],
                                    capture_output=True, text=True, env=env)
            self.assertNotEqual(failed.returncode, 0, failed.stdout)
            self.assertNotIn('Main advanced', failed.stdout)
            self.assertIn('git ls-remote failed', failed.stderr)
        git.write_text('#!/bin/sh\nif [ "$1" = ls-remote ]; then printf "%s\\trefs/heads/main\\n" "$TIP"; exit 0; fi\nexit 0\n')
        for step in (finalize, push):
            script = (
                run_block(step, '          read_main_tip() {', '\n          }\n')
                + run_block(step, '          main="$(read_main_tip)"\n', '\n          fi\n')
                + 'echo copied\n'
            )
            moved = subprocess.run(
                ['bash', '-e', '-c', script],
                capture_output=True, text=True, env={**env, 'TIP': 'b' * 40})
            self.assertEqual(moved.returncode, 0, moved.stderr)
            self.assertIn('Main advanced', moved.stdout)
            self.assertNotIn('copied', moved.stdout)


if __name__ == '__main__':
    unittest.main()
