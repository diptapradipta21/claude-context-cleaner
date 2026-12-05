import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# Ensure repo root is on sys.path for test discovery
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cleaner import (
    BLOAT_FILENAMES,
    estimate_tokens,
    generate_claudeignore,
    prune_cache,
    scan_directory,
)


class TestClaudeContextCleaner(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_estimate_tokens(self):
        # 390 bytes should approximate ~100 tokens
        tokens = estimate_tokens(390)
        self.assertEqual(tokens, 100)

    def test_scan_directory_detects_bloat_files(self):
        # Create dummy bloat files
        lock_file = Path(self.test_dir) / "package-lock.json"
        lock_file.write_text('{"name": "test", "lockfileVersion": 2}', encoding="utf-8")

        large_file = Path(self.test_dir) / "data.raw"
        large_file.write_bytes(b"0" * 150 * 1024)  # 150 KB

        bloat, tokens, total_bytes = scan_directory(self.test_dir, size_threshold_kb=100, top_n=5)
        self.assertTrue(len(bloat) >= 2)
        paths = [b["path"] for b in bloat]
        self.assertIn("package-lock.json", paths)
        self.assertIn("data.raw", paths)

    def test_generate_claudeignore_create_and_append(self):
        ignore_path = Path(self.test_dir) / ".claudeignore"
        self.assertFalse(ignore_path.exists())

        # Test creation
        created = generate_claudeignore(self.test_dir)
        self.assertTrue(created)
        self.assertTrue(ignore_path.exists())

        # Test duplicate skip without force
        skipped = generate_claudeignore(self.test_dir)
        self.assertFalse(skipped)

        # Test append mode
        appended = generate_claudeignore(self.test_dir, append=True)
        self.assertTrue(appended)

    def test_prune_cache_dry_run_and_execution(self):
        pycache = Path(self.test_dir) / "__pycache__"
        pycache.mkdir(parents=True)
        pyc_file = pycache / "module.cpython-312.pyc"
        pyc_file.write_bytes(b"\x00" * 2048)

        # Dry run: should count but not remove
        count, freed, pruned = prune_cache(self.test_dir, dry_run=True)
        self.assertEqual(count, 1)
        self.assertTrue(pyc_file.exists())

        # Real run: should remove file and empty __pycache__ directory
        count, freed, pruned = prune_cache(self.test_dir, dry_run=False)
        self.assertEqual(count, 1)
        self.assertFalse(pyc_file.exists())
        self.assertFalse(pycache.exists())

    def test_bloat_filenames_lookup(self):
        self.assertIn("package-lock.json", BLOAT_FILENAMES)
        self.assertIn("poetry.lock", BLOAT_FILENAMES)
        self.assertIn("pnpm-lock.yaml", BLOAT_FILENAMES)


    def test_generate_claudeignore_json_output(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            generate_claudeignore(self.test_dir, as_json=True)
        out = buf.getvalue().strip()
        data = json.loads(out)
        self.assertEqual(data.get("status"), "created")



    def test_scan_flags_compound_suffixes_only(self):
        (Path(self.test_dir) / "bundle.min.js").write_text("x=1", encoding="utf-8")
        (Path(self.test_dir) / "app.js").write_text("y=2", encoding="utf-8")
        bloat, _, _ = scan_directory(self.test_dir, size_threshold_kb=100, top_n=5, as_json=True)
        flagged = {b["path"] for b in bloat if b["is_bloat_ext"]}
        self.assertIn("bundle.min.js", flagged)
        self.assertNotIn("app.js", flagged)

    def test_prune_removes_ds_store(self):
        ds = Path(self.test_dir) / ".DS_Store"
        ds.write_bytes(b"0" * 32)
        count, freed, pruned = prune_cache(self.test_dir)
        self.assertEqual(count, 1)
        self.assertFalse(ds.exists())


class TestCLI(unittest.TestCase):
    script = Path(__file__).resolve().parent.parent / "cleaner.py"

    def test_version_flag(self):
        proc = subprocess.run([sys.executable, str(self.script), "--version"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("claude-context-cleaner 1.1.2", proc.stdout)

    def test_missing_path_fails_fast(self):
        proc = subprocess.run([sys.executable, str(self.script), "/nonexistent-xyz"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("does not exist", proc.stderr)

    def test_json_with_prune_emits_single_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "module.pyc").write_bytes(b"x" * 64)
            proc = subprocess.run(
                [sys.executable, str(self.script), tmp, "--json", "--prune-cache", "--fail-on-waste-mb", "9999"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertIn("files", data)
            self.assertIn("prune", data)
            self.assertEqual(data["prune"]["pruned_count"], 1)

    def test_dry_run_requires_prune_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, str(self.script), tmp, "--dry-run"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("--dry-run requires --prune-cache", proc.stderr)

    def test_negative_threshold_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run(
                [sys.executable, str(self.script), tmp, "--threshold", "-1"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("--threshold", proc.stderr)


if __name__ == "__main__":
    unittest.main()
