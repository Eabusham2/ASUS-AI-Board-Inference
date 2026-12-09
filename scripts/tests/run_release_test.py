"""Exercise release pinning with disposable local Git remotes and fake assets."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'scripts/prepare-release.sh'
WORKFLOW = (ROOT / '.github/workflows/release.yml').read_text()
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('ci_gate', ROOT / 'scripts/tests/run_ci_no_inference_test.py')
ci_gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_gate)
RUNS = list(ci_gate.workflow_runs(WORKFLOW))
BUILD = next(run for run in RUNS if 'bash scripts/build-images.sh' in run)
PUBLISH = next(run for run in RUNS if 'gh release create' in run)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.remote = self.root / 'remote.git'
        self.publisher = self.root / 'publisher'
        self.checkout = self.root / 'checkout'
        self.output = self.root / 'outputs'
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.real_git = shutil.which('git')
        self.env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_ALLOW_PROTOCOL='file', GIT_TERMINAL_PROMPT='0',
                        GIT_AUTHOR_NAME='Release fixture', GIT_AUTHOR_EMAIL='fixture@example.invalid',
                        GIT_COMMITTER_NAME='Release fixture', GIT_COMMITTER_EMAIL='fixture@example.invalid',
                        RELEASE_TAG='v9.8.7', RELEASE_DEFAULT_BRANCH='main',
                        GITHUB_EVENT_NAME='workflow_dispatch', GITHUB_REF='refs/heads/main',
                        GITHUB_OUTPUT=str(self.output))
        self.git('init', '--bare', '--initial-branch=main', str(self.remote), cwd=self.root)
        self.git('init', '--initial-branch=main', str(self.publisher), cwd=self.root)
        (self.publisher / 'scripts').mkdir()
        shutil.copy2(SCRIPT, self.publisher / 'scripts/prepare-release.sh')
        (self.publisher / 'scripts/build-images.sh').write_text('''set -euo pipefail
mkdir -p dist
for name in bonsai4b-arm64.tar.gz minilm-synap-arm64.tar.gz minilm-cpu-arm64.tar.gz compose.yaml README.md; do
  printf 'Fixture asset\\n' > "dist/$name"
done
(cd dist && sha256sum *.tar.gz compose.yaml README.md > SHA256SUMS)
''')
        self.first = self.commit('Initial fixture')
        self.git('remote', 'add', 'origin', str(self.remote), cwd=self.publisher)
        self.git('push', 'origin', 'main', cwd=self.publisher)
        self.git('clone', str(self.remote), str(self.checkout), cwd=self.root)

    def git(self, *args, cwd=None, check=True):
        return subprocess.run([self.real_git, *args], cwd=cwd or self.checkout,
                              env=self.env, text=True, capture_output=True, check=check).stdout.strip()

    def commit(self, message):
        (self.publisher / 'source.txt').write_text(message + '\n')
        self.git('add', '.', cwd=self.publisher)
        self.git('commit', '-m', message, cwd=self.publisher)
        return self.git('rev-parse', 'HEAD', cwd=self.publisher)

    def advance(self, message):
        sha = self.commit(message)
        self.git('push', 'origin', 'main', cwd=self.publisher)
        return sha

    def tag(self, tag='v9.8.7', sha=None, annotated=False):
        args = ['tag'] + (['-a', '-m', 'Fixture annotation'] if annotated else [])
        self.git(*args, tag, sha or self.first, cwd=self.publisher)
        self.git('push', 'origin', 'refs/tags/' + tag, cwd=self.publisher)

    def tag_sha(self, tag='v9.8.7', peel=True):
        return self.git('--git-dir', str(self.remote), 'rev-parse',
                        'refs/tags/' + tag + ('^{commit}' if peel else ''))

    def prepare(self, *args, **env):
        self.output.write_text('')
        return subprocess.run(['bash', str(SCRIPT), *args], cwd=self.checkout,
                              env=dict(self.env, **env), text=True, capture_output=True)

    def outputs(self):
        return dict(line.split('=', 1) for line in self.output.read_text().splitlines())

    def shell(self, source, **env):
        return subprocess.run(['bash', '-c', source], cwd=self.checkout,
                              env=dict(self.env, **env), text=True, capture_output=True)

    def fake_gh(self):
        gh = self.bin / 'gh'
        gh.write_text('''#!/usr/bin/env python3
import json, os, subprocess, sys
with open(os.environ['FIXTURE_GH_LOG'], 'a') as out:
    out.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1:3] == ['release', 'create'] and os.environ.get('FIXTURE_MOVE_TAG'):
    subprocess.run([os.environ['FIXTURE_REAL_GIT'], '--git-dir', os.environ['FIXTURE_REMOTE'],
                    'update-ref', 'refs/tags/' + os.environ['RELEASE_TAG'],
                    os.environ['FIXTURE_MOVE_TAG']], check=True)
''')
        gh.chmod(0o755)
        self.env.update(PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        FIXTURE_GH_LOG=str(self.root / 'gh.jsonl'), FIXTURE_REMOTE=str(self.remote),
                        FIXTURE_REAL_GIT=self.real_git)

    def gh_calls(self):
        path = self.root / 'gh.jsonl'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def fake_git(self):
        git = self.bin / 'git'
        git.write_text('''#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
args = sys.argv[1:]
with open(os.environ['FIXTURE_GIT_LOG'], 'a') as out:
    out.write(json.dumps(args) + '\\n')
if args[:1] == ['ls-remote'] and os.environ.get('FIXTURE_READ_ERROR'):
    print('fatal: HTTP 403 fixture transport failure', file=sys.stderr)
    sys.exit(128)
marker = pathlib.Path(os.environ['FIXTURE_RACE_MARKER'])
if args[:2] == ['push', 'origin'] and os.environ.get('FIXTURE_RACE_SHA') and not marker.exists():
    marker.touch()
    subprocess.run([os.environ['FIXTURE_REAL_GIT'], '--git-dir', os.environ['FIXTURE_REMOTE'],
                    'update-ref', 'refs/tags/' + os.environ['RELEASE_TAG'],
                    os.environ['FIXTURE_RACE_SHA'], '0' * 40], check=True)
    print('Fixture competing tag creation', file=sys.stderr)
    sys.exit(1)
os.execv(os.environ['FIXTURE_REAL_GIT'], [os.environ['FIXTURE_REAL_GIT'], *args])
''')
        git.chmod(0o755)
        self.env.update(PATH=str(self.bin) + os.pathsep + os.environ['PATH'],
                        FIXTURE_REAL_GIT=self.real_git, FIXTURE_REMOTE=str(self.remote),
                        FIXTURE_GIT_LOG=str(self.root / 'git.jsonl'),
                        FIXTURE_RACE_MARKER=str(self.root / 'race'))

    def rehash(self):
        dist = self.checkout / 'dist'
        (dist / 'SHA256SUMS').write_text(''.join(
            hashlib.sha256(path.read_bytes()).hexdigest() + '  ' + path.name + '\n'
            for path in sorted(dist.iterdir()) if path.name != 'SHA256SUMS'))

    def test_advancing_main_pins_actual_build_and_existing_tag_publication(self):
        selected = self.advance('Main advanced while the workflow queued')
        result = self.prepare()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.outputs(), {'tag': 'v9.8.7', 'sha': selected})
        self.assertEqual(self.tag_sha(), selected)
        # Simulate checkout@v4 using the prepare output; later main changes cannot
        # change either the image source or its release tag.
        self.git('fetch', 'origin', selected)
        self.git('checkout', '--detach', selected)
        later = self.advance('Main advanced during the long build')
        result = self.shell(BUILD, PINNED_SHA=self.first)
        self.assertNotEqual(result.returncode, 0, 'A different checkout must not build')
        result = self.shell(BUILD, PINNED_SHA=selected)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.checkout / 'dist/BUILD_COMMIT').read_text().strip(), selected)
        self.assertEqual(self.outputs()['sha'], selected)
        self.fake_gh()
        result = self.shell(PUBLISH, PINNED_SHA=selected, BUILT_SHA=selected)
        self.assertEqual(result.returncode, 0, result.stderr)
        create, publish = self.gh_calls()
        self.assertEqual(create[:3], ['release', 'create', 'v9.8.7'])
        self.assertIn('--verify-tag', create)
        self.assertNotIn('--target', create)
        self.assertIn('dist/BUILD_COMMIT', create)
        self.assertEqual(publish, ['release', 'edit', 'v9.8.7', '--draft=false', '--latest'])
        self.assertEqual(self.tag_sha(), selected)
        self.assertNotEqual(selected, later)

    def test_existing_lightweight_and_annotated_tags_are_preserved(self):
        for annotated in (False, True):
            with self.subTest(annotated=annotated):
                tag = 'v9.8.7-annotated' if annotated else 'v9.8.7-lightweight'
                self.tag(tag, annotated=annotated)
                original = self.tag_sha(tag, peel=False)
                result = self.prepare(RELEASE_TAG=tag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.outputs()['sha'], self.first)
                result = self.prepare(GITHUB_EVENT_NAME='push', GITHUB_REF='refs/tags/' + tag,
                                      RELEASE_TAG=tag)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.tag_sha(tag, peel=False), original)

    def test_mismatched_existing_tag_is_not_moved(self):
        self.tag(annotated=True)
        original = self.tag_sha(peel=False)
        self.advance('Different source for an already reserved tag')
        result = self.prepare()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Choose a new tag', result.stderr)
        self.assertEqual(self.outputs(), {})
        self.assertEqual(self.tag_sha(peel=False), original)

    def test_remote_permission_error_does_not_mean_missing_tag(self):
        self.fake_git()
        result = self.prepare(FIXTURE_READ_ERROR='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('HTTP 403', result.stderr)
        calls = [json.loads(line) for line in (self.root / 'git.jsonl').read_text().splitlines()]
        self.assertFalse(any(call[:1] == ['push'] for call in calls))
        self.assertEqual(self.outputs(), {})

    def test_competing_creation_accepts_only_the_exact_commit(self):
        selected = self.advance('New selected source')
        self.fake_git()
        for tag, concurrent_sha, success in [('v9.8.7-same', selected, True),
                                               ('v9.8.7-other', self.first, False)]:
            with self.subTest(tag=tag):
                (self.root / 'race').unlink(missing_ok=True)
                result = self.prepare(RELEASE_TAG=tag, FIXTURE_RACE_SHA=concurrent_sha)
                self.assertEqual(result.returncode == 0, success, result.stderr)
                self.assertEqual(self.tag_sha(tag), concurrent_sha)
                self.assertEqual(self.outputs().get('sha'), selected if success else None)
        calls = [json.loads(line) for line in (self.root / 'git.jsonl').read_text().splitlines()]
        pushes = [call for call in calls if call[:1] == ['push']]
        self.assertEqual(len(pushes), 2)
        self.assertTrue(all(call[1] == 'origin' and call[2].startswith(selected + ':refs/tags/')
                            and len(call) == 3 for call in pushes), pushes)

    def test_missing_push_tag_and_verify_tag_are_never_recreated(self):
        for args, env in [((), {'GITHUB_EVENT_NAME': 'push', 'GITHUB_REF': 'refs/tags/v9.8.7'}),
                          (('--verify', self.first), {})]:
            with self.subTest(args=args):
                result = self.prepare(*args, **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git('ls-remote', '--tags', 'origin'), '')
                self.assertEqual(self.outputs(), {})
        result = self.prepare('--verify', '0' * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Checked-out source', result.stderr)

    def test_publication_rejects_wrong_artifact_or_tag_moved_during_upload(self):
        self.assertEqual(self.prepare().returncode, 0)
        result = self.shell(BUILD, PINNED_SHA=self.first)
        self.assertEqual(result.returncode, 0, result.stderr)
        later = self.advance('Another commit used only to exercise tag mutation')
        self.fake_gh()
        manifest = self.checkout / 'dist/BUILD_COMMIT'
        manifest.write_text(later + '\n')
        self.rehash()
        result = self.shell(PUBLISH, PINNED_SHA=self.first, BUILT_SHA=self.first)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.gh_calls(), [])
        manifest.write_text(self.first + '\n')
        self.rehash()
        result = self.shell(PUBLISH, PINNED_SHA=self.first, BUILT_SHA=self.first, FIXTURE_MOVE_TAG=later)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.gh_calls()), 1, 'A moved tag must leave the draft unpublished')
        self.assertEqual(self.gh_calls()[0][:2], ['release', 'create'])

    def test_invalid_tag_or_nondefault_manual_branch_fails_before_tagging(self):
        for env in ({'RELEASE_TAG': 'v7.2.1'}, {'RELEASE_TAG': 'not-a-version'},
                    {'RELEASE_TAG': 'v9.8.7..bad'}, {'GITHUB_REF': 'refs/heads/other'}):
            with self.subTest(env=env):
                result = self.prepare(**env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.git('ls-remote', '--tags', 'origin'), '')
                self.assertEqual(self.outputs(), {})

    def test_workflow_propagates_pinned_sources_and_limits_write_permissions(self):
        jobs = {match.group(1): match.group(2) for match in re.finditer(
            r'^  (prepare|build|release):\n(.*?)(?=^  [a-z_]+:\n|\Z)', WORKFLOW, re.M | re.S)}
        self.assertEqual(set(jobs), {'prepare', 'build', 'release'})
        self.assertIn('permissions:\n  contents: read\n', WORKFLOW)
        self.assertNotIn('contents: write', jobs['build'])
        for job in ('prepare', 'release'):
            self.assertIn('permissions:\n      contents: write\n', jobs[job])
        self.assertIn('needs: prepare', jobs['build'])
        self.assertIn('ref: ${{ needs.prepare.outputs.sha }}', jobs['build'])
        self.assertIn('sha: ${{ steps.images.outputs.sha }}', jobs['build'])
        self.assertIn('needs: [prepare, build]', jobs['release'])
        self.assertIn('ref: ${{ needs.build.outputs.sha }}', jobs['release'])
        self.assertIn('RELEASE_TAG: ${{ needs.prepare.outputs.tag }}', jobs['release'])
        self.assertEqual(PUBLISH.count('bash scripts/prepare-release.sh --verify "$BUILT_SHA"'), 2)
        self.assertNotRegex(WORKFLOW, r'(actions|workflows): write|write-all|--target')


if __name__ == '__main__':
    unittest.main()
