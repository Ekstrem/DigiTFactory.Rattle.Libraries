from pathlib import Path
import sys
import unittest

import surface


class PublicTypes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = surface.index(REPO)
        cls.reviews = (surface.HERE / 'surface.txt').read_text(encoding='utf-8')
        cls.rows = [f'{surface.PREFIX}{package}\t{surface.PREFIX}{name}\t3\t0'
                    for name, (package, _) in cls.sources.items()]

    def test_namespace_arity_and_multiple_types_from_one_file(self):
        self.assertEqual(len(self.sources), 129)
        for key in ('SeedWorks.TacticalPatterns.IBusinessOperationValidator`1',
                    'SeedWorks.Invariants.IBusinessOperationValidator`2',
                    'SeedWorks.Invariants.IBusinessOperationValidator`3',
                    'SeedWorks.Serialization.MessagePackVoEnvelope',
                    'SeedWorks.TacticalPatterns.StateValidationBuilder`2',
                    'SeedWorks.TacticalPatterns.ValueObjectWrapperExtention'):
            self.assertIn(key, self.sources)
        self.assertNotIn('SeedWorks.Result.AggregateResultFactory', self.sources)
        self.assertNotIn('CommandRepository.Postgres.Repositories.SnapshotRepository`2', self.sources)

    def test_review_cannot_silently_drop_or_duplicate_a_type(self):
        result = surface.report(self.sources, self.reviews)
        self.assertEqual(sum(r.startswith('| [`') for r in result.splitlines()), len(self.sources))
        for value in ('', 'IDomainEvent`1', 'IDomainEvent`3'):
            with self.assertRaises(ValueError):
                surface.report(self.sources, self.reviews.replace('IDomainEvent`2', value))

    def test_nonexistent_target_or_mislabeled_gap_fails(self):
        for src, dst in (('seedworks/model:Model', 'seedworks/model:Missing'),
                         ('|Профиль|seedworks/crud:SingleReadMode|', '|Профиль|-|'), ('|Замена|', '|Пройдено|'),
                         ('|Профиль|seedworks/crud:SingleReadMode|', '|Пробел|seedworks/crud:SingleReadMode|')):
            with self.subTest(dst=dst), self.assertRaises(ValueError):
                surface.report(self.sources, self.reviews.replace(src, dst))

    def test_a_real_gap_is_still_counted_and_has_no_target(self):
        changed = self.reviews.replace('|Профиль|seedworks/crud:SingleReadMode|', '|Пробел|-|')
        report = surface.report(self.sources, changed)
        self.assertIn('Пробел — 1.', report)
        self.assertEqual(report.count('| Пробел | — |'), 1)

    def test_repository_ports_are_not_mapped_to_event_or_projection_stores(self):
        for name, category, target in [('ICommandRepository`2', 'Профиль', 'CommandRepository'),
                                       ('IQueryRepository`2', 'Замена', 'QueryRepository'),
                                       ('IUnitOfWork`2', 'Профиль', 'UnitOfWork'), ('ITransaction', 'Профиль', 'Transaction'),
                                       ('ISqlProgrammability', 'Замена', 'SqlProgrammability'),
                                       ('SingleReadMode', 'Профиль', 'SingleReadMode')]:
            prefix = f'SeedWorks.TacticalPatterns.Repository|{name}|{category}|seedworks/crud:{target}'
            row, = [line for line in self.reviews.splitlines() if line.startswith(prefix)]
            self.assertEqual('postgres/crud:Crud' in row.split('|')[3].split(), name != 'SingleReadMode')

    def test_legacy_api_must_not_point_to_test_standins_or_modern_factories(self):
        for name, category, target in [('Extension', 'Замена', 'validate_command'),
                                       ('Aggregate`1', 'Профиль', 'NamedAggregate'),
                                       ('AggregateBusinessOperation`2', 'Замена', 'ModelOperation'),
                                       ('IAggregateBusinessOperation`1', 'Профиль', 'NamedOperation'),
                                       ('IBoundedContextScope`1', 'Профиль', 'BoundedContextScope')]:
            namespace = 'Result' if name == 'Extension' else 'TacticalPatterns'
            row, = [line.split('|') for line in self.reviews.splitlines()
                    if line.startswith(f'SeedWorks.{namespace}|{name}|')]
            self.assertEqual(row[2], category)
            self.assertEqual(row[3].split()[0], 'seedworks/legacy:' + target)
            self.assertTrue(all(x.startswith('seedworks/') for x in row[3].split()))

    def test_metadata_rejects_repeated_missing_and_foreign_declarations(self):
        self.assertEqual(surface.compare(self.sources, '\n'.join(reversed(self.rows))), (3 * len(self.rows), 0))
        for i in range(len(self.rows)):
            with self.assertRaises(ValueError):
                surface.compare(self.sources, '\n'.join(self.rows[:i] + self.rows[i + 1:]))
        data = '\n'.join(self.rows)
        for bad in (data + '\n' + self.rows[0], data.replace('`2', '`7', 1), data.replace('SeedWorks', 'Testing', 1),
                    data.replace('.Definition.', '.Unknown.', 1), data.replace('\t3\t', '\t-1\t', 1), ''):
            with self.assertRaises(ValueError):
                surface.compare(self.sources, bad)


REPO = surface.ROOT.parent / 'DigiTFactory.Libraries'
if __name__ == '__main__':
    if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
        REPO = Path(sys.argv.pop(1))
    unittest.main()
