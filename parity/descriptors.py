"""Check descriptor metadata against the archive and live Roslyn; no parser dependency."""

from collections import Counter
from pathlib import Path

from analyzers import catalog


CASE = 'EveryAnalyzerDiagnostic_ContainsCanonicalQGHelpLink'
ORIGIN = ('Analyzers.Tests', 'Examples/Analyzers.Tests/DiagnosticHelpLinkTests.cs#L10')
PROBE = 'catalog::canonical_help'
ORIGINAL = {'Domain', 'DomainServices', 'Application', 'Storage', 'CrossCutting', 'Resilience', 'Testing'}
PREFIX = 'DigiTFactory.Libraries.Analyzers.'


def verify_catalog(gates, diagnostics, revision):
    """The table supplies the document and anchor; don't reuse the renderer to predict them."""
    source = Counter((code, path.split('/')[0].removeprefix('Analyzers.'))
                     for entries in diagnostics.values() for code, path in entries)
    items = catalog.DESCRIPTORS
    actual = Counter((d.id, d.assembly) for d in items.values() if d.assembly is not None)
    if (catalog.REVISION != revision or source != actual or len(actual) != 59
            or sum(n for (_, group), n in actual.items() if group in ORIGINAL) != 57):
        raise ValueError(f'Descriptor inventory changed: missing {source - actual}; extra {actual - source}')
    for code, item in items.items():
        number = code[2:5]
        # QG025W implements the documented warning; Roslyn only exposes the duplicate error QG025.
        if (code != item.id or number not in gates or (item.assembly is None and number in diagnostics
                and not (code == 'QG025W' and item.severity == 'warning'))):
            raise ValueError(f'Invalid catalog key: {code}')
        if code in ('QG019', 'QG022', 'QG108', 'QG205', 'QG307', 'QG308', 'QG310', 'QG312', 'QG313',
                    'QG403', 'QG404', 'QG405', 'QG406', 'QG408', 'QG501', 'QG502',
                    'QG601', 'QG605', 'QG607', 'QG608'):
            expected = 'warning' if gates[number][2] in ('🟡', '🟠') else 'error'
            if item.assembly is not None or item.severity != expected:
                raise ValueError(f'Invalid external gate severity: {code}')
        path = f'/{gates[number][0]}#qg-{number}'
        canonical = 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master' + path
        pinned = 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/' + revision + path
        row = catalog.diagnostic(code, 'example {0}')
        if (item.help_uri != canonical or item.pinned_uri != pinned or canonical not in item.message_format
                or row['help_uri'] != canonical or row['help'] != pinned
                or row['formatted'] != 'example {0} | QG: ' + canonical):
            raise ValueError(f'Invalid diagnostic help or message: {code}')


def compare_roslyn(rows, diagnostics):
    """Require the actual SupportedDiagnostics of every concrete analyzer in the test build."""
    expected = Counter((PREFIX + path.split('/')[0].removeprefix('Analyzers.'), Path(path).stem, code)
                       for entries in diagnostics.values() for code, path in entries)
    if not isinstance(rows, list) or len(rows) != 59 or len(expected) != 59:
        raise ValueError('Expected 59 Roslyn descriptors')
    actual = Counter()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {'assembly', 'analyzer', 'id', 'severity', 'uri', 'format'} or not all(
                isinstance(v, str) and v for v in row.values()):
            raise ValueError('Invalid Roslyn descriptor output')
        code = row['id']
        item = catalog.descriptor(code)
        actual[(row['assembly'], row['analyzer'], code)] += 1
        if (not item.assembly or row['assembly'] != PREFIX + item.assembly or row['severity'] != item.severity.title()
                or row['uri'] != item.help_uri or not row['format'].endswith(' | QG: ' + row['uri'])):
            raise ValueError(f'Roslyn descriptor mismatch: {code}')
    if actual != expected:
        raise ValueError(f'Missing Roslyn descriptors: {expected - actual}; extra: {actual - expected}')
