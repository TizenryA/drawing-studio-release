"""Regression tests for v1.2.1 cross-platform audit fixes."""
from __future__ import annotations

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class V121CrossPlatformFixesTests(unittest.TestCase):
    def test_android_dynamic_version_and_upgrade_extraction(self):
        service_java = (ROOT / 'android/app/src/main/java/com/tizenry/drawingstudio/StudioServerService.java').read_text(encoding='utf-8')
        self.assertNotIn('.extracted_10046', service_java)
        self.assertNotIn('v1.0.46', service_java)
        self.assertIn('getLongVersionCode()', service_java)
        self.assertIn('getPackageInfo(', service_java)
        self.assertIn('new File(rootDir, "workflows")', service_java)

        activity_java = (ROOT / 'android/app/src/main/java/com/tizenry/drawingstudio/MainActivity.java').read_text(encoding='utf-8')
        self.assertNotIn('APP_VERSION = "1.0.46"', activity_java)
        self.assertIn('private String getAppVersion()', activity_java)
        self.assertIn('getAcceptTypes()', activity_java)
        self.assertIn('token.contains("json")', activity_java)
        self.assertNotIn('intent.putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"image/*", "video/*"})', activity_java)

    def test_android_server_dynamic_seed_stamp_and_idempotency(self):
        py_dir = ROOT / 'android/app/src/main/python'
        src = (py_dir / 'android_server.py').read_text(encoding='utf-8')
        self.assertNotIn('1.0.46', src)
        self.assertIn('.workflows-seeded-{version}', src)

        if str(py_dir) not in sys.path:
            sys.path.insert(0, str(py_dir))
        import android_server

        with tempfile.TemporaryDirectory() as tmp:
            root_dir = Path(tmp) / 'root'
            data_dir = Path(tmp) / 'data'
            (root_dir / 'workflows').mkdir(parents=True)
            (root_dir / 'workflows' / 'sample.json').write_text('{"id":"sample"}\n', encoding='utf-8')
            first = android_server.seed_bundled_workflows(root_dir, data_dir)
            second = android_server.seed_bundled_workflows(root_dir, data_dir)
            self.assertEqual(first, 1)
            self.assertEqual(second, 0)
            stamps = list(data_dir.glob('.workflows-seeded-*'))
            self.assertEqual(len(stamps), 1)
            self.assertNotIn('1.0.46', stamps[0].name)

    def test_termux_and_macos_launcher_fixes(self):
        oneclick = (ROOT / 'ops/termux-oneclick.sh').read_text(encoding='utf-8')
        self.assertIn('TMPDIR', oneclick)
        self.assertIn('PREFIX/tmp', oneclick)
        self.assertNotIn('mktemp "/tmp/drawing-studio-', oneclick)

        start_termux = (ROOT / 'ops/start-termux.sh').read_text(encoding='utf-8')
        self.assertIn("--noproxy '*'", start_termux)

        macos = (ROOT / 'ops/start-macos.command').read_text(encoding='utf-8')
        self.assertIn('if [ ! -f "$PROJECT_DIR/web/dist/index.html" ]; then', macos)
        self.assertNotIn('[ ! -d "$PROJECT_DIR/web/dist" ] && [ ! -f "$PROJECT_DIR/web/dist/index.html" ]', macos)
        self.assertIn('export DRAWING_PRINT_INITIAL_PASSWORD=1', macos)
        self.assertIn("--noproxy '*'", macos)
        self.assertIn('PROBE_HOST', macos)

    def test_backup_executable_and_dockerignore_excludes_tests(self):
        mode = os.stat(ROOT / 'ops/backup.sh').st_mode
        self.assertTrue(bool(mode & stat.S_IXUSR), f'ops/backup.sh not executable: {oct(mode)}')

        dockerignore = (ROOT / '.dockerignore').read_text(encoding='utf-8')
        self.assertIn('backend/test_*.py', dockerignore)
        self.assertIn('**/__pycache__', dockerignore)


if __name__ == '__main__':
    unittest.main()
