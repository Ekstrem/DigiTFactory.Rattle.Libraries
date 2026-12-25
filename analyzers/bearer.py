"""QG-408: an explicit two-action, single-path Gate profile, not whole-program authorization."""

import argparse
import json
import re
import sys
from pathlib import Path

from .catalog import diagnostic
from .syntax import COMMENTS, Source, children, field, position, text


def shape(node):
    # Keep punctuation (including ?, ; and ::), literal contents and nesting, not trivia.
    if not node.child_count or node.type in ('string_literal', 'raw_string_literal'):
        return node.type, text(node)
    return node.type, tuple(shape(c) for c in node.children if c.type not in COMMENTS)


def template(issuer, audience, path, post, get):
    # Inputs describe server policy. No free-form source text in the AST patterns.
    if (not re.fullmatch(r'https://[A-Za-z0-9][A-Za-z0-9._:/-]{0,247}', issuer)
            or not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:-]{0,255}', v) for v in (audience, post, get))
            or not re.fullmatch(r'(?:/[a-z][a-z0-9-]*)+', path) or path in ('/health', '/hc') or post == get):
        raise ValueError('Expected HTTPS issuer, audience, non-health path and two distinct scopes')
    return Source(f'''
        use dtf_bearer::{{ConfigError,Gate,Principal,Verifier}};
        use dtf_crosscutting::health::HealthChecks;
        use dtf_crosscutting::http::Response;
        use dtf_seedworks::Cancellation;
        pub trait Actions {{
            fn record(&mut self, user:&Principal, body:&[u8])->Response;
            fn find(&mut self, user:&Principal, body:&[u8])->Response;
        }}
        pub fn build<'a>(public_key:&[u8],probe:&'a mut dyn FnMut(&Cancellation)->Result<bool,()>)
          ->Result<Gate<'a>,ConfigError> {{
            let verifier=Verifier::rs256(public_key,"{issuer}","{audience}")?;
            let mut health=HealthChecks::new();
            health.add_dependency("storage",&["ready"],probe).expect("first named probe");
            Gate::new(verifier,health)
        }}
        pub fn handle(gate:&mut Gate,app:&mut impl Actions,method:&str,path:&str,
          authorization:Option<&str>,body:&[u8],ct:&Cancellation)->Response {{
            if let Some(reply)=gate.readiness(method,path,ct) {{ return reply; }}
            match (method,path) {{
                ("POST","{path}")=>gate.protect(authorization,"{post}",|user|app.record(user,body)),
                ("GET","{path}")=>gate.protect(authorization,"{get}",|user|app.find(user,body)),
                (_,"{path}")=>Response{{status:405,body:Vec::new()}},
                _=>Response{{status:404,body:Vec::new()}},
            }}
        }}'''.encode())


def analyze(data, **options):
    actual, expected = Source(data), template(**options)
    root = actual.tree.root_node
    items, reference = children(root), children(expected.tree.root_node)
    if not items:
        raise ValueError('Expected a nonempty host module')

    def reject(node, rule, message):
        return [diagnostic('QG408', message, rule=rule, **position(node))]

    def declarations(nodes):
        return sorted(shape(n) for n in nodes if n.type != 'function_item')

    if declarations(items) != declarations(reference):
        return reject(root, 'bindings', 'Use direct bearer, dependency and HTTP imports and typed Actions only')
    entries = [n for n in items if n.type == 'function_item']
    if sorted(text(field(n, 'name')) for n in entries) != ['build', 'handle']:
        return reject(root, 'entry', 'Require only one build and one handle entry in the dedicated host module')
    for current in entries:
        name = text(field(current, 'name'))
        model = expected.functions[name]
        if shape(current) == shape(model):
            continue
        body = children(field(current, 'body'))
        wanted = children(field(model, 'body'))
        # Locate the first divergent statement, or the signature/extra statement.
        index = next((i for i, (a, b) in enumerate(zip(body, wanted)) if shape(a) != shape(b)), min(len(body), len(wanted)))
        at = body[index] if index < len(body) else current
        if name == 'build':
            return reject(at, 'registration', 'Bind the configured RS256 verifier and the registered readiness probe to one Gate')
        return reject(at, 'authorization', 'Return readiness first, then protect both actions with their configured scopes and input')
    return []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    for name in ('issuer', 'audience', 'path', 'post', 'get'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--deny-warnings', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        issues = analyze(args.source.read_bytes(), issuer=args.issuer, audience=args.audience,
                         path=args.path, post=args.post, get=args.get)
    except (OSError, ValueError, RecursionError) as exc:
        print(f'{args.source}: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({'diagnostics': issues}, ensure_ascii=False))
    elif issues:
        for issue in issues:
            print(f'{args.source}:{issue["line"]}:{issue["column"]}: warning QG408: {issue["formatted"]}')
    else:
        print('QG408 profile OK: Gate, readiness and two scoped actions')
    return int(bool(issues) and args.deny_warnings)


if __name__ == '__main__':
    sys.exit(main())
