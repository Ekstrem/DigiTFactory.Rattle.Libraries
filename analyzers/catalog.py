"""Diagnostic metadata, not a claim that every rule has an executable analyzer."""

from dataclasses import dataclass
from types import MappingProxyType


REVISION = '86813b39ba50c00189b926cfbf6f0d57c764bc05'
BASE = 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
DOCUMENTS = ('01-domain', '02-domainservices', '03-application', '04-storage', '05-api',
             '06-internalcontracts', '07-crosscutting')

# SupportedDiagnostics in the pinned assemblies, not the smaller AnalyzerCatalog.
# The source Warning descriptors are explicit: the colour of the prose QG isn't
# a reliable severity (for example QG020 and the two forms of QG210).
ASSEMBLIES = {
    'Domain': '005 006 007 010 011 012 013 014 015 016 017 018 020 023 024 025',
    'DomainServices': '101 102 103 104 105 106 109 110 112',
    'Application': '201 202 203 204 206 209 210 210W 211 212 213',
    'Storage': '301 302 303 304 305 306 311',
    'Api': '410',
    'CrossCutting': '602 603 615 616',
    'Resilience': '609 610 611 612 613 614',
    'Master': '619',
    'Testing': '701 702 706 707',
}
WARNINGS = {'022', '025W', '108', '110', '205', '206', '210W', '308', '310', '408', '501', '608', '611', '613', '614', '701'}
# Additional Rattle/CI diagnostics without a corresponding Roslyn descriptor.
EXTERNAL = '001 002 003 019 022 025W 107 108 111 205 307 308 310 312 313 403 404 405 406 408 501 502 601 604 605 607 608 617 618 705'


@dataclass(frozen=True)
class Descriptor:
    id: str
    assembly: str | None
    severity: str
    help_uri: str
    pinned_uri: str
    message_format: str


def _descriptors():
    result = {}
    for assembly, suffixes in (*ASSEMBLIES.items(), (None, EXTERNAL)):
        for suffix in suffixes.split():
            code = 'QG' + suffix
            if code in result:
                raise ValueError(f'Duplicate diagnostic: {code}')
            digits = suffix[:3]
            document = DOCUMENTS[min(int(digits) // 100, len(DOCUMENTS) - 1)]
            path = f'/Docs/qg/{document}.md#qg-{digits}'
            canonical = BASE + 'master' + path
            severity = 'warning' if suffix in WARNINGS else 'error'
            result[code] = Descriptor(code, assembly, severity, canonical, BASE + REVISION + path,
                                      '{0} | QG: ' + canonical)
    return MappingProxyType(result)


DESCRIPTORS = _descriptors()


def descriptor(code):
    if code not in DESCRIPTORS:
        raise ValueError(f'Unknown diagnostic: {code}')
    return DESCRIPTORS[code]


def diagnostic(code, message, **fields):
    """Preserve the previous raw message and pinned link alongside the Roslyn form."""
    item = descriptor(code)
    if fields.keys() & {'id', 'severity', 'help', 'help_uri', 'formatted'}:
        raise ValueError('Diagnostic metadata cannot be overridden')
    return {'id': item.id, 'severity': item.severity, 'message': message,
            'help': item.pinned_uri, 'help_uri': item.help_uri,
            'formatted': item.message_format.format(message), **fields}
