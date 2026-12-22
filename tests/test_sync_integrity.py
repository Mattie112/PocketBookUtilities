"""Integration tests with the fixture reader, calibre device view and cache."""

from pathlib import Path
from unittest.mock import patch

from test_core_safety import SyncBoundaryCase

from calibre_plugins.pocketbook_utilities import columns, config, runner
from calibre_plugins.pocketbook_utilities.common.compat import PluginError
from calibre_plugins.pocketbook_utilities.device import db
from calibre_plugins.pocketbook_utilities.sync.engine import Mode
from calibre_plugins.pocketbook_utilities.sync.model import MatchConfidence, Side
from calibre_plugins.pocketbook_utilities.sync.state import SyncStateStore


class TestSyncIntegrity(SyncBoundaryCase):

    def fields(self, **values):
        mapping = {key: '#pb_' + key for key in values}
        self.settings.update(columns=mapping, enabled_fields=list(values))
        self.cache.fields.update({mapping[key]: value for key, value in values.items()})

    def sql(self, statement, params=()):
        with db.DeviceWriteTransaction(self.db_path) as conn:
            conn.execute(statement, params)

    def test_existing_duplicate_mapping_is_rejected_before_planning(self):
        self.settings.update(columns={'read': '#flag', 'favourite': '#flag'},
                             enabled_fields=['read', 'favourite'])
        with self.assertRaisesRegex(PluginError, 'same column'):
            self.context()
        self.settings['enabled_fields'] = ['read']
        self.assertEqual(columns.validate_mapping(self.settings), {'#flag'})

    def test_incompatible_type_or_multiplicity_is_rejected(self):
        for datatype, multiple in (('bool', False), ('text', True)):
            current = {'pb_position': {'datatype': datatype, 'is_multiple': multiple}}
            with self.assertRaisesRegex(PluginError, 'incompatible'):
                columns.validate_mapping(self.settings, current)

    def test_setup_respects_a_default_already_used_by_another_field(self):
        spec = columns.BY_FIELD['read']
        current = {spec.lookup[1:]: {'datatype': 'bool', 'name': spec.heading}}
        with patch.object(columns, 'current_custom_columns', return_value=current):
            item, = columns.plan_setup(None, only_fields={'read'}, reserved=[spec.lookup])
        self.assertEqual(item.action, 'create')
        self.assertNotEqual(item.lookup, spec.lookup)

    def test_history_uses_the_actual_value_saved_by_calibre(self):
        self.set_position('reader')
        with patch.object(self.cache, 'set_field',
                          side_effect=lambda key, values: self.cache.fields.update(
                              {key: 'normalised'})):
            self.context().apply()
        with SyncStateStore(self.state_path) as store:
            history = store.load('library', self.device.serial)
        self.assertEqual(history[101, 'position'], ('reader', 'normalised'))
        self.assertTrue(self.context().plan.is_empty)

    def test_exact_path_cannot_upgrade_a_weak_calibre_match(self):
        for basis in ('AUTHOR', 'AUTH_SORT', 'UUID'):
            with self.subTest(basis=basis):
                self.book.in_library = basis
                plan = self.context().plan
                change, = plan.all_changes
                self.assertEqual(change.link.file_match, MatchConfidence.EXACT_PATH.label)
                self.assertEqual(change.link.library_match, basis)
                silent, _ = runner.split_for_connect(plan, config.ON_CONNECT_AUTO_LOAD)
                self.assertEqual(bool(silent), basis == 'UUID')

    def test_match_is_rechecked_before_apply(self):
        self.book.in_library = 'UUID'
        context = self.context()
        self.book.in_library = 'AUTHOR'
        with self.assertRaisesRegex(PluginError, 'match changed'):
            context.apply()
        self.assertIsNone(self.cache.fields['#pb_position'])

    def select_profile(self, name):
        pointer = Path(self.prefix) / 'system' / 'profiles' / '.current.lnk'
        pointer.parent.mkdir(exist_ok=True)
        pointer.write_text('/mnt/ext1/system/profiles/%s\n' % name, encoding='utf-8')

    def test_ambiguous_or_missing_profile_cannot_fall_back_to_one(self):
        self.sql("INSERT INTO profiles(id, name) VALUES (2, 'Second')")
        with self.assertRaisesRegex(PluginError, 'active PocketBook profile'):
            self.context()
        self.select_profile('Missing')
        with self.assertRaisesRegex(PluginError, 'active PocketBook profile'):
            self.context()
        self.sql('ALTER TABLE profiles RENAME TO people')
        with self.assertRaisesRegex(PluginError, 'reader profile'):
            self.context(Mode.FORCE_SEND)

    def test_shared_profiles_need_approval_and_keep_separate_history(self):
        self.set_position('A')
        self.sql("INSERT INTO profiles(id, name) VALUES (2, 'Second')")
        self.sql("INSERT INTO books_settings(bookid,profileid,position) VALUES (1,2,'B')")
        self.select_profile('default')
        first = self.context()
        self.assertTrue(first.plan.calibre_changes[0].requires_review)
        self.select_profile('Second')
        with self.assertRaisesRegex(PluginError, 'profile or database changed'):
            first.apply()
        self.select_profile('default')
        self.context().apply()
        self.assertEqual(self.cache.fields['#pb_position'], 'A')
        self.select_profile('Second')
        second = self.context(Mode.FORCE_LOAD)
        silent, review = runner.split_for_connect(second.plan, config.ON_CONNECT_AUTO_LOAD)
        self.assertFalse(silent)
        change, = review
        self.assertFalse(change.selected)
        self.assertIn('Second', change.reason)
        change.selected = True
        second.apply()
        with SyncStateStore(self.state_path) as store:
            serial = self.device.serial
            store.record('library', serial, [(101, 'collections', ['X'], ['X'])], profile_id=1)
            for profile, value in ((1, 'A'), (2, 'B')):
                history = store.load('library', serial, profile)
                self.assertEqual(history[101, 'position'], (value, value))
                self.assertEqual(history[101, 'collections'], (['X'], ['X']))

    def add_shelf(self, number, name):
        self.sql('INSERT INTO bookshelfs(id,name,is_deleted,ts) VALUES(?,?,0,500)',
                 (number, name))
        self.sql('INSERT INTO bookshelfs_books VALUES(?,1,500,0)', (number,))

    def competing_additions(self):
        self.add_shelf(1, 'Base')
        self.fields(collections=['Base'])
        self.context().remember()
        self.cache.fields['#pb_collections'] = ['Base', 'Library']
        self.add_shelf(2, 'Reader')
        return self.context()

    def test_independent_collection_additions_converge_without_removals(self):
        context = self.competing_additions()
        silent, review = runner.split_for_connect(context.plan, config.ON_CONNECT_AUTO_BOTH)
        self.assertFalse(review)
        self.assertEqual(len(silent), 2)
        self.assertEqual(context.apply(), (1, 1))
        expected = {'Base', 'Reader', 'Library'}
        self.assertEqual(set(self.cache.fields['#pb_collections']), expected)
        after = self.context()
        self.assertEqual(after.inputs.device_collections[1], expected)
        self.assertTrue(after.plan.is_empty)

    def test_accepting_half_a_union_keeps_the_other_half_pending(self):
        context = self.competing_additions()
        context.plan.device_changes[0].selected = False
        self.assertEqual(context.apply(), (1, 0))
        remaining, = self.context().plan.all_changes
        self.assertIs(remaining.direction, Side.DEVICE)
        self.assertEqual(remaining.new, {'Base', 'Reader', 'Library'})

    def test_reactivating_a_hidden_shelf_for_other_books_requires_review(self):
        self.sql("INSERT INTO bookshelfs(id,name,is_deleted,ts) VALUES(3,'Hidden',1,10)")
        self.fields(collections=['Hidden'])
        before = self.context()
        self.sql('INSERT INTO bookshelfs_books VALUES(3,2,10,0)')
        with self.assertRaisesRegex(PluginError, 'changed during review'):
            before.apply()
        change, = self.context().plan.device_changes
        self.assertTrue(change.requires_review)
        self.assertFalse(change.selected)
        self.assertIn('1 other book', change.reason)

    def test_first_sync_does_not_replace_a_nonempty_collection_set(self):
        self.add_shelf(1, 'Reader')
        self.fields(collections=['Library'])
        change, = self.context().plan.all_changes
        self.assertTrue(change.requires_review)
        self.assertFalse(change.selected)
        self.assertTrue(self.context(Mode.FORCE_SEND).plan.device_changes[0].selected)

    def test_importing_progress_does_not_reverse_a_declined_position_silently(self):
        self.fields(position='library', progress=None)
        self.cache.fields['last_modified'] = 1000
        self.sql("UPDATE books_settings SET position='reader',position_ts=2000 WHERE bookid=1")
        first = self.context()
        pos = next(c for c in first.plan.all_changes if c.field == 'position')
        self.assertIs(pos.direction, Side.CALIBRE)
        self.assertFalse(pos.selected)
        self.assertEqual(first.apply(), (1, 0))
        self.cache.fields['last_modified'] = 3000
        second = self.context()
        silent, review = runner.split_for_connect(second.plan, config.ON_CONNECT_AUTO_BOTH)
        self.assertFalse(silent)
        self.assertFalse(review[0].selected)
        self.assertEqual(second.apply(), (0, 0))
        self.assertEqual(self.position(), 'reader')

    def test_reviewed_direction_is_stale_if_only_a_timestamp_changes(self):
        self.fields(position='library')
        self.cache.fields['last_modified'] = 1000
        self.sql("UPDATE books_settings SET position='reader',position_ts=2000 WHERE bookid=1")
        context = self.context()
        context.plan.calibre_changes[0].selected = True
        self.cache.fields['last_modified'] = 3000
        with self.assertRaisesRegex(PluginError, 'changed during review'):
            context.apply()
        self.assertEqual(self.cache.fields['#pb_position'], 'library')

    def test_tied_conflict_after_restore_is_distinct_from_disabled_fields(self):
        self.fields(position='library value')
        self.cache.fields['last_modified'] = 1000
        self.sql("UPDATE books_settings SET position='reader value',position_ts=1030 WHERE bookid=1")
        with SyncStateStore(self.state_path) as store:
            store.reset_after_restore(self.device.serial)
        context = self.context()
        self.assertTrue(context.review_after_restore)
        self.assertTrue(context.plan.is_empty)
        self.assertEqual(len(context.plan.unresolved), 1)
        for text in ('Project Hail Mary', 'library value', 'reader value', 'same time'):
            self.assertIn(text, context.plan.unresolved_message())

    def test_missing_completed_and_firstauthor_do_not_hide_a_position(self):
        self.set_position('preserved')
        self.sql('ALTER TABLE books_settings RENAME COLUMN completed TO status_flag')
        self.sql('ALTER TABLE books_impl RENAME COLUMN firstauthor TO sort_key')
        context = self.context()
        self.assertFalse(context.caps.has_read_date)
        self.assertEqual(context.apply(), (1, 0))
        self.assertEqual(self.cache.fields['#pb_position'], 'preserved')

    def test_missing_timestamp_allows_load_but_blocks_send(self):
        self.fields(position='library')
        self.sql('ALTER TABLE books_settings RENAME COLUMN position_ts TO other_ts')
        send = self.context(Mode.FORCE_SEND)
        self.assertTrue(send.plan.is_empty)
        self.assertIn('position_ts', send.plan.unresolved_message())
        self.assertEqual(self.context(Mode.FORCE_LOAD).apply(), (1, 0))
        self.assertEqual(self.cache.fields['#pb_position'], self.position())
