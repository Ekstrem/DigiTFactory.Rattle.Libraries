import io
import json
import stat
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import runtime
from analyzers import package


def compressed(*names):
    data = io.BytesIO()
    with ZipFile(data, 'w') as archive:
        for name in names:
            archive.writestr(name, b'test')
    return data


class PackageTests(unittest.TestCase):
    def test_exact_seedworks_example_and_nested_or_windows_analyzer_paths(self):
        good = 'lib/net8.0/SeedWorks.dll'
        self.assertFalse(package.analyze(compressed(good))['diagnostics'])
        for path in ('analyzers/dotnet/cs/Analyzers.Domain.dll', r'analyzers\dotnet\cs\wrong.dll',
                     'seedworks/Analyzers/check.py', 'ANALYZERS/forbidden.rt'):
            row, = package.analyze(compressed(good, path))['diagnostics']
            self.assertEqual((row['id'], row['path'], row['severity']), ('QG617', path.replace('\\', '/'), 'error'))
            self.assertIn('master/Docs/qg/07-crosscutting.md#qg-617', row['formatted'])

    def test_missing_corrupt_empty_ambiguous_and_link_entries_are_input_errors(self):
        link = ZipInfo('seedworks/src/model.rt')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for names in ((), ('only/',), ('./x',), ('../x',), ('/x',), ('a//b',), ('C:\\bad',),
                      ('analyzers./x',), ('Foo', 'foo'), ('x\\y', 'X/y'), (link,)):
            with self.subTest(names=names), self.assertRaises(ValueError):
                package.analyze(compressed(*names))
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'unknown.zip'
            with redirect_stderr(io.StringIO()):
                self.assertEqual(package.main([str(path)]), 2)
                path.write_bytes(b'not an archive')
                self.assertEqual(package.main([str(path)]), 2)

    def test_actual_runtime_is_clean_and_injection_blocks_the_entire_batch(self):
        data, count = runtime.build()
        with tempfile.TemporaryDirectory() as work:
            clean, dirty = Path(work) / 'clean.zip', Path(work) / 'dirty.zip'
            clean.write_bytes(data)
            dirty.write_bytes(data)
            with ZipFile(dirty, 'a') as archive:
                archive.writestr('analyzers/catalog.py', (runtime.ROOT / 'analyzers/catalog.py').read_bytes())
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(package.main(['--json', str(clean), str(dirty)]), 1)
            good, bad = json.loads(out.getvalue())
            self.assertEqual((good['files'], good['diagnostics']), (count, []))
            self.assertEqual([d['path'] for d in bad['diagnostics']], ['analyzers/catalog.py'])
            self.assertFalse((Path(work) / 'analyzers').exists())

    def test_runtime_requires_every_project_and_rejects_non_library_content(self):
        data, _ = runtime.build()
        with ZipFile(io.BytesIO(data)) as archive:
            names = {f.filename for f in archive.infolist() if not f.is_dir()}
        for name in ('MODULE.bazel', 'postgres/pq.c', 'bearer/verify.c', 'http/curl.c', *(f'{lib}/src/lib.rt' for lib in runtime.LIBRARIES)):
            with self.assertRaises(ValueError):
                runtime.manifest(names - {name})
        for name in ('seedworks/src/tool.py', 'other/src/lib.rt', 'compat/analyzers/Program.cs'):
            with self.assertRaises(ValueError):
                runtime.manifest(names | {name})


if __name__ == '__main__':
    unittest.main()
