"""QG-701 checks test declarations; parity/native.py checks executed tests."""

from collections.abc import Iterator

from tree_sitter import Node

from .catalog import diagnostic
from .syntax import COMMENTS, Source, children, field, path, position


def _is_test(item):
    # Match the entire bare attribute, never a path suffix, value or argument.
    [attribute] = children(item)
    parts = children(attribute)
    return len(parts) == 1 and parts[0].type == 'identifier' and path(parts[0]) == 'test'


def _module_tests(scope):
    # Outer attributes are siblings. Only comments and other attributes can
    # intervene; every other item consumes the group, including a module.
    marked = False
    for item in children(scope):
        if item.type == 'attribute_item':
            marked = marked or _is_test(item)
            continue
        if marked and item.type == 'function_item':
            yield item
        elif item.type == 'mod_item':
            body = field(item, 'body')
            if body is not None:
                yield from _module_tests(body)
        marked = False


def test_functions(source: Source) -> Iterator[Node]:
    """Yield free #[test] function_items in file and inline module order.

    Explicit tests count even behind cfg or ignore. No cfg_attr or macro
    expansion, module loading, or inference about which tests actually ran.
    """
    yield from _module_tests(source.tree.root_node)


def bare_test(fn):
    """Among explicit tests only, exclude extra attributes such as should_panic or cfg."""
    prev = fn.prev_named_sibling
    count = 0
    while prev and (prev.type == 'attribute_item' or prev.type in COMMENTS):
        count += prev.type == 'attribute_item'
        prev = prev.prev_named_sibling
    return count == 1


def diagnostics(source):
    for function in test_functions(source):
        identifier = field(function, 'name')
        name = path(identifier)
        if name.count('_') < 2:
            yield diagnostic('QG701', 'Expected Method_When_Should (at least two underscores)',
                             rule=name, **position(identifier))
