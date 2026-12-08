# Releasing Yuoki

The **Release Please** workflow maintains a **draft release PR** on `main`.
Continue merging normal changes while that PR is open. Mark the release PR
ready and merge it when you want to publish.

## Write changelog entries

Use Conventional Commit PR titles such as `fix: restore washer fluid paths`.
Release Please uses those titles to generate `docs/CHANGELOG.md` and the GitHub
release notes. It calculates the version from the published release and updates
`info.json`, `.github/version.txt` and the Release Please manifest together.

For a player-facing change, add one `*.txt` file under `changelog/unreleased/`.
`README.md` and `.gitkeep` in that folder are placeholders, not player notes.
Use two spaces before the category, four before each bullet and six before a
continuation line. A file named `washer-fluid-paths.txt` could contain the
following:

```text
  Bugfixes:
    - Restored the washer's fluid paths for acid neutralization.
```

Leave `Version:` and `Date:` headers, `changelog.txt`, and `docs/CHANGELOG.md`
to the release workflow. Separate files let independent changes merge without
conflicting on the changelog. Changes that players do not need to see can omit
a fragment.

## Maintainer sequence

1. Merge normal PRs with their player note fragments.
2. Wait for the release workflow to assemble the fragments under the proposed
   version in `changelog.txt` and remove the consumed files on the release PR.
   Each refresh stamps today in `America/Los_Angeles` (`YYYY-MM-DD`) on that
   newest section and on the top-level `date` in `info.json`, adding the key
   when it is missing. A later refresh overwrites both. When the proposed
   version is already the newest committed section, the stamp replaces that
   date in place and folds fragment lines into the section. A newer version
   prepends a section. Older released sections stay as they were published,
   including dotted dates such as `30. 10. 2026`. Versions 1.3.2 and 1.3.3
   have no date; they are not backfilled. A release with no fragments gets an
   explicit player note.
   Release Please is configured with top-level `"always-update": true`.
   `googleapis/release-please-action` v4.4.1 runs release-please 17.3.0, which
   reads that key from the top of `release-please-config.json` and updates the
   open release PR on every `main` push, including a same-day `docs:` or
   `chore:` merge whose generated notes do not change. Finalize then runs and
   removes the fragment files. If the release branch is still not based on
   that main commit, finalize records a notice and skips without failing.
   Fragments and the pending date are applied on the next refresh that moves
   the release branch onto that main commit.
   `main` must not still have unreleased `.txt` fragments when the release
   PR merges. Finalize deletes those files on the release branch, so that
   branch does not already contain them.
3. Review both changelogs and a passing **CI result** on the finalized commit.
   Mark the PR ready and merge when ready to publish.
   Keep Release Please's branch, title/body structure and autorelease labels.
4. The workflow creates an unpublished GitHub draft, checks out the exact
   release merge commit, requires tag/manifest/metadata/changelog agreement,
   builds and validates the ZIP, uploads it with `SHA256SUMS`, and publishes.
   The ZIP contains the entire player changelog. GitHub displays the current
   generated Conventional Commit notes.

Download the release asset **`Yuoki_1.3.1.zip`** (or the corresponding later
version) and copy it unchanged into Factorio's mods directory. GitHub's automatic
**Source code** archives are not the installable asset. The mod currently requires
Factorio **2.1.20 or later in the 2.1 series**, as declared in `info.json`.
Existing incompatible mods listed there still cannot be enabled alongside Yuoki.

## Release failures and recovery

### Release PR credentials and checks

Store a maintainer-owned fine-grained token as the repository's Actions secret
`RELEASE_PLEASE_TOKEN`. Limit it to this repository and give it Contents,
Issues and Pull requests read/write access. The dedicated token allows the
release branch pushes to trigger CI. Release PR preparation fails if the token
is missing or unusable. A normal run requires the token before publication.

CI requires the player changelog version to match the proposed version. The
initial Release Please commit can fail this check while the workflow is still
assembling the notes. Wait for the finalizing commit and its CI result. If
finalization fails, fix the reported problem and rerun Release Please on
`main` with `retry_tag` blank.

### Retry an unpublished release

Build/upload failures leave the release unpublished. Fix transient problems,
then run **Release Please** manually on **main**, with `retry_tag` set to the
existing draft tag (for example `v1.3.1`). This rebuilds its recorded commit,
replaces incomplete assets and publishes only after validation. An already
published release is rejected. Normal runs pause while a versioned release
draft remains unpublished, so they cannot propose another release using that
unfinished release's history. Retry never substitutes newer main-branch code.
A retry only publishes the recorded draft. Run with a blank input to prepare
or refresh the next release PR.

Normal runs and retries have separate workflow admission groups and share one
release job lock. A later push cannot replace an admitted retry waiting for that
lock. Within either admission group, a newer pending run can still replace an
older pending run; this is not a durable queue of every manual request.

Do not manually publish or edit the release while its workflow is running.
The workflow rechecks the draft status, tag and exact build commit before
uploading assets and again before publishing, stopping if they changed.
An existing Git tag must also resolve to that commit, including annotated tags.
A missing tag is normal for a draft; GitHub creates it on publication.
These checks do not lock GitHub's release UI or make the check and write atomic;
workflow concurrency only serializes workflow runs, not manual edits.

### Abandon an unpublished release with a source defect

If the recorded commit cannot build or validate, a retry cannot repair it.
Use this maintainer-controlled recovery to propose a corrected release.
Its version is recalculated from all changes since the last published release;
new feature or breaking changes can increase it beyond the failed version.
The first automated release remains 1.3.1 because of `initial-version`.
Do not use this procedure for a release that was published.
Wait for any active Release Please run to finish and do not dispatch retries
during recovery.

1. Record the failed tag, its merged release PR number and merge SHA. For
   example, inspect the draft with:

   ```sh
   gh release view v1.3.1 --repo jatmn/Yuoki-Factorio-2.x \
     --json isDraft,targetCommitish,tagName
   ```

   Require `isDraft: true` and require `targetCommitish` to equal the failed
   release PR's merge SHA. Stop if either differs. The PR is already merged;
   do not try to reopen it.
2. On that failed release PR, remove `autorelease: pending` if present and
   retain/add `autorelease: tagged`. Release Please normally made this label
   transition when it created the draft, before our build ran. Removing any
   leftover pending label prevents it from recreating the abandoned release.
3. Open a normal corrective PR against `main` with the source fix. Restore
   `docs/CHANGELOG.md` to its state at the last published tag so Release Please
   can generate a fresh section. Restore `.github/.release-please-manifest.json`
   to the last **actually published** release. For a failed first 1.3.1 release
   with nothing published,
   replace the file with `{}`. If 1.3.1 was published and 1.3.2 failed, replace
   it with `{".": "1.3.1"}`. Determine that previous version from the published
   GitHub release and its tag, not from the advanced manifest or `info.json`.
   CI accepts the changelog restore only when that version is the newest
   published `vMAJOR.MINOR.PATCH` tag that is an ancestor of the pull request
   base. A tag whose GitHub release is still a draft does not count, so this
   pull request can restore the last published tag while the abandoned draft
   and its tag still exist. Restoring an older published tag would delete
   sections published after it.
   Do not edit published changelog sections. The failed version's own section
   was never published. Delete that unpublished section in this corrective PR
   so a higher replacement version does not ship it as history. In the same
   change, set `info.json` `version`, its top-level `date`, and
   `.github/version.txt` to the newest section that remains. Copy that
   section's `Date` into `info.json` when the date is `YYYY-MM-DD`. Leaving
   `info.json` on the failed version while `changelog.txt` starts at the
   previous section fails the stable-date check on this PR, and
   `release_metadata.py --notes-from` then rejects `main`. The prepare step
   prepends a new section; it does not delete a failed section. Put the notes
   that should ship in `changelog/unreleased/*.txt` on `main`. The workflow
   reads fragments from `main`, not from the release PR.
   Use a `fix:` corrective PR title and review
   and merge the correction. Leave the failed draft in place during this step:
   the normal workflow is expected to stop at its unpublished-draft guard.
4. Recheck that the failed release is still a draft at the recorded SHA, then
   delete only that draft. This workflow does not force-create draft tags, so
   a failed draft normally has no Git tag:

   ```sh
   gh release delete v1.3.1 --repo jatmn/Yuoki-Factorio-2.x
   ```

   If a tag with that exact name exists, first verify that it resolves to the
   recorded failed SHA with `gh api repos/jatmn/Yuoki-Factorio-2.x/commits/v1.3.1 --jq .sha`.
   Only when it matches, add `--cleanup-tag` to the delete command above to
   remove both. An unexpected tag target requires investigation, not deletion.
5. Run **Release Please** manually on **main** with `retry_tag` **blank**.
   The retired PR's labels prevent replay; the restored manifest makes Release
   Please propose a new draft PR from the previous published boundary, or the
   original bootstrap boundary for the first release. Inspect the replacement
   PR's calculated version. For example, after published 1.3.1 and failed 1.3.2,
   a new `feat:` can make the replacement 1.4.0. The fragments from step 3
   must already be on `main`. Step 3 left the newest committed section at the
   last published version, and the replacement version is newer, so the prepare
   step prepends that version, stamps the configured-timezone day, and removes
   the fragments. Published sections stay as they are. Verify the PR's
   manifest, `info.json`, version file and changelog agree.
   Recheck this agreement after further normal merges update the proposal.
   Mark ready and merge only when the correction is ready.
   That new release PR merge supplies the new immutable packaging commit.

Deleting only the draft is insufficient: leaving the advanced manifest can
skip the intended version or reuse the wrong history. No published release or
tag is removed by this procedure. The [GitHub CLI release-delete documentation](https://cli.github.com/manual/gh_release_delete)
describes the optional tag cleanup.

Local release preparation, on a release PR checkout where the manifest already
contains the proposed version:

```sh
python3 tools/test_prepare_release.py
python3 tools/release_changelog.py --check
python3 tools/release_metadata.py --notes-from /path/to/main-snapshot
python3 tools/prepare_release.py --tag v1.3.1
```

`tools/release_metadata.py` is the command the other Factorio repos run.
`tools/changelog.py` assembles the note text. Paths default to this Release
Please layout except the manifest, which is
`.github/.release-please-manifest.json` in `tools/release-metadata.json`. The
timezone defaults to `America/Los_Angeles`. The release workflow does not pass a date.
It calls `tools/release_metadata.py --notes-from`, so a timezone
in that config file is the one that is used. `--date` overrides the day,
including a date already written on the pending section, unless that version's
release tag already exists locally or on origin. The tag check runs in a git
work tree. A directory that is not a work tree has no local tags and no
origin, so `--date` still writes there. `--now` supplies a
timezone-aware instant when `--date` is omitted. A local retry without
`--notes-from` and without `--date` copies a prepared `YYYY-MM-DD` into
`info.json` and does not pick a new day. When that section has no copyable
day, the retry removes a stale `info.json` date and leaves the changelog text
as written. The existing `tools/release_changelog.py --check` command checks
fragments with those same rules.

The existing `tools/package.py` / `tools/validate_package.py` commands still
build development ZIPs without requiring a merged release manifest.

## Verified requirements and sources

- [Factorio 2.1.24 mod structure](https://lua-api.factorio.com/2.1.24/auxiliary/mod-structure.html):
  ZIP filename `{name}_{version}.zip`, one enclosing mod folder with
  `info.json`, matching name/version, mandatory name/version/title/author,
  version components in 0–65535 and explicit `factorio_version: "2.1"`.
  The enclosing folder's name is unrestricted by Factorio; our builder uses
  `Yuoki_<version>/` consistently. Dependencies in `info.json` also apply.
- [Factorio changelog format](https://lua-api.factorio.com/latest/auxiliary/changelog-format.html):
  the in-game history uses 99-dash separators, version lines, two-space
  categories and four-space bullet entries. A separator is 99 dashes at the
  start of a line. A bullet may contain the same run of dashes without starting
  a new section. Existing historical text is preserved, including dotted dates.
  Release preparation checks the current section and version. A real
  `YYYY-MM-DD` on the newest section must be in `info.json` and match. Other
  date text Factorio accepts, such as `30. 10. 2026`, stays in the changelog
  and must not be paired with an `info.json` date. Older sections are not
  rewritten or relinted: 1.3.2 and 1.3.3 were published without a date and are
  not backfilled. It does not claim to lint every historical entry.

ZIP validation checks tracked membership, exact source bytes, required notices,
CRC and checksum. It does not replace Factorio engine, save or graphics testing
for gameplay changes. This workflow publishes GitHub assets, not Mod Portal uploads.
