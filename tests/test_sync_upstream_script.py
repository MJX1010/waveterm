#!/usr/bin/env python3
# Copyright 2026, Command Line Inc.
# SPDX-License-Identifier: Apache-2.0

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


class SyncUpstreamScriptTest(unittest.TestCase):
    def setUp(self):
        self.repo_root = Path(__file__).resolve().parents[1]
        self.script_path = self.repo_root / "scripts" / "sync-upstream.ps1"
        self.powershell = shutil.which("powershell") or shutil.which("pwsh")

    def run_cmd(self, args, cwd):
        subprocess.run(args, cwd=cwd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def local_repo(self):
        if not self.powershell:
            self.skipTest("PowerShell is not available")
        tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TEST_TMPDIR"))
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name)
        for args in (["init", "-b", "main"], ["config", "user.name", "Test"],
                     ["config", "user.email", "test@example.invalid"], ["config", "core.autocrlf", "false"]):
            self.run_cmd(["git", *args], repo)
        (repo / "file").write_bytes(b"first\n")
        for args in (["add", "file"], ["commit", "-m", "init"], ["remote", "add", "upstream", "."],
                     ["checkout", "-b", "work"]):
            self.run_cmd(["git", *args], repo)
        return repo

    def sync(self, repo, *flags):
        return subprocess.run([self.powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                               "-File", self.script_path, "-Repo", repo, *flags], cwd=repo,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)

    def test_sync_restores_index_worktree_untracked_and_previous_stash(self):
        repo = self.local_repo()
        (repo / "file").write_bytes(b"unrelated\n")
        self.run_cmd(["git", "stash", "push"], repo)
        old = subprocess.check_output(["git", "rev-parse", "refs/stash"], cwd=repo)
        (repo / "file").write_bytes(b"staged\n")
        self.run_cmd(["git", "add", "file"], repo)
        (repo / "file").write_bytes(b"pending\n")
        (repo / "new").write_bytes(b"new\n")
        result = self.sync(repo)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(subprocess.check_output(["git", "show", ":file"], cwd=repo), b"staged\n")
        self.assertEqual((repo / "file").read_bytes(), b"pending\n")
        self.assertEqual((repo / "new").read_bytes(), b"new\n")
        self.assertEqual(subprocess.check_output(["git", "rev-parse", "refs/stash"], cwd=repo), old)

    def test_fetch_failure_and_invalid_branch_leave_changes_in_place(self):
        repo = self.local_repo()
        (repo / "new").write_bytes(b"local\n")
        for branch in ("missing", "main:refs/heads/surprise"):
            result = self.sync(repo, "-Branch", branch)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((repo / "new").read_bytes(), b"local\n")
            self.assertEqual(subprocess.check_output(["git", "stash", "list"], cwd=repo), b"")
        self.assertEqual(subprocess.check_output(["git", "branch", "--list", "surprise"], cwd=repo), b"")

    def test_dry_run_omits_private_remote_url(self):
        repo = self.local_repo()
        self.run_cmd(["git", "remote", "set-url", "upstream", "https://example.invalid/private-name"], repo)
        result = self.sync(repo, "-DryRun")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn(b"private-name", result.stdout)

    def test_dry_run_preserves_dirty_worktree_and_merges_upstream(self):
        repo = self.local_repo()
        (repo / "local.txt").write_bytes(b"local\n")
        result = self.sync(repo, "-DryRun")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(b"DRY-RUN git stash push --include-untracked", result.stdout)
        self.assertIn(b"DRY-RUN git fetch upstream main", result.stdout)
        self.assertIn(b"DRY-RUN git merge --no-edit upstream/main", result.stdout)
        self.assertLess(result.stdout.index(b"git fetch"), result.stdout.index(b"git stash push"))
        self.assertEqual((repo / "local.txt").read_bytes(), b"local\n")
        self.assertNotEqual(self.sync(repo, "-NoStash").returncode, 0)
        self.assertEqual(subprocess.check_output(["git", "stash", "list"], cwd=repo), b"")

    def test_post_merge_concurrent_stash_is_never_applied_or_dropped(self):
        repo = self.local_repo()
        (repo / "file").write_bytes(b"someone else\n")
        self.run_cmd(["git", "stash", "push"], repo)
        other = subprocess.check_output(["git", "rev-parse", "refs/stash"], cwd=repo).strip()
        for args in (["checkout", "main"], ["commit", "--allow-empty", "-m", "new upstream tip"],
                     ["checkout", "work"], ["config", "core.hooksPath", ".git/hooks"]):
            self.run_cmd(["git", *args], repo)
        hook = repo / ".git/hooks/post-merge"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_bytes(b"#!/bin/sh\ngit stash store -m concurrent " + other + b"\n")
        hook.chmod(0o755)
        (repo / "new").write_bytes(b"ours\n")
        result = self.sync(repo)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual((repo / "file").read_bytes(), b"first\n")
        self.assertEqual((repo / "new").read_bytes(), b"ours\n")
        self.assertEqual(subprocess.check_output(["git", "rev-parse", "refs/stash"], cwd=repo).strip(), other)
        self.assertIn(b"concurrent", subprocess.check_output(["git", "stash", "list"], cwd=repo))

    def test_dry_run_uses_script_repo_by_default(self):
        if self.powershell is None:
            self.skipTest("PowerShell is not available")
        if not self.script_path.exists():
            self.fail(f"missing sync script: {self.script_path}")

        result = subprocess.run(
            [
                self.powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(self.script_path),
                "-DryRun",
            ],
            cwd=self.repo_root,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

        self.assertIn(f"Repo: {self.repo_root}", result.stdout)
        self.assertIn("DRY-RUN git fetch upstream main", result.stdout)


if __name__ == "__main__":
    unittest.main()
