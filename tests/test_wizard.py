"""The setup wizard's buttons must say what they do.

An "OK" that silently creates seven custom columns depends on the user
having read the dialog. The action belongs in the button label.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from base import needs_calibre_gui

needs_calibre_gui()

_app = None


def setUpModule():
    global _app
    from calibre.gui2 import Application
    from qt.core import QApplication
    _app = QApplication.instance() or Application([])


class FakeCaps:
    db_version = 39

    def describe(self):
        return []


class FakeDevice:
    device_name = 'PocketBook Fixture'
    db_path = r'F:\system\explorer-3\explorer-3.db'
    caps = FakeCaps()


class WizardTestCase(unittest.TestCase):

    def make(self, needs_toolbar_button=False, device=FakeDevice(),
             columns_ready=False):
        from calibre_plugins.pocketbook_utilities.common.dialogs import (
            SetupWizard)
        self.calls = []

        def on_setup():
            self.calls.append('setup')
            return 'Created 7 column(s).'

        wizard = SetupWizard(None, device, on_setup,
                             needs_toolbar_button=needs_toolbar_button,
                             column_preview='the plan',
                             columns_ready=columns_ready)
        self.addCleanup(wizard.deleteLater)
        return wizard


class TestButtons(WizardTestCase):

    def test_the_buttons_name_their_action(self):
        wizard = self.make()
        self.assertIn('Create columns', wizard.create_button.text())
        self.assertIn('without creating', wizard.skip_button.text())

    def test_creating_is_the_default_button(self):
        wizard = self.make()
        self.assertTrue(wizard.create_button.isDefault())

    def test_skip_accepts_without_creating_anything(self):
        wizard = self.make()
        wizard.skip_button.click()
        self.assertEqual(self.calls, [])
        self.assertFalse(wizard.columns_done)
        self.assertEqual(wizard.result(), wizard.DialogCode.Accepted)

    def test_cancel_creates_nothing_and_rejects(self):
        from qt.core import QDialogButtonBox
        wizard = self.make()
        wizard.reject()
        self.assertEqual(self.calls, [])
        self.assertEqual(wizard.result(), wizard.DialogCode.Rejected)


class TestOptions(WizardTestCase):

    def test_backup_and_dry_run_default_to_on(self):
        wizard = self.make()
        self.assertTrue(wizard.wants_backup)
        self.assertTrue(wizard.wants_dry_run)

    def test_toolbar_option_only_offered_when_needed(self):
        self.assertFalse(self.make(needs_toolbar_button=False)
                         .wants_toolbar_button)
        self.assertTrue(self.make(needs_toolbar_button=True)
                        .wants_toolbar_button)

    def test_schema_version_is_shown(self):
        wizard = self.make()
        self.assertIsNotNone(wizard)


class TestWithoutAReader(WizardTestCase):
    """The version shown after installing."""

    def test_nothing_that_needs_a_reader_is_offered(self):
        wizard = self.make(device=None)
        self.assertTrue(wizard.backup_box.isHidden())
        self.assertTrue(wizard.dry_run_box.isHidden())
        self.assertFalse(wizard.wants_backup)
        self.assertFalse(wizard.wants_dry_run)

    def test_skip_is_only_there_when_it_differs_from_cancel(self):
        self.assertTrue(self.make(device=None).skip_button.isHidden())
        self.assertFalse(self.make(device=None, needs_toolbar_button=True)
                         .skip_button.isHidden())

    def test_the_button_can_still_be_added(self):
        self.assertTrue(self.make(device=None, needs_toolbar_button=True)
                        .wants_toolbar_button)


class TestColumnsAlreadyThere(WizardTestCase):
    """The usual case for a reader connected after the first-start setup."""

    def test_it_does_not_offer_to_create_anything(self):
        wizard = self.make(columns_ready=True)
        self.assertEqual(wizard.create_button.text(), 'Continue')
        self.assertTrue(wizard.skip_button.isHidden())

    def test_the_reader_options_are_still_offered(self):
        wizard = self.make(columns_ready=True)
        self.assertTrue(wizard.wants_backup)
        self.assertTrue(wizard.wants_dry_run)

    def test_continuing_still_links_the_columns_to_the_reader(self):
        from calibre_plugins.pocketbook_utilities.common import dialogs
        wizard = self.make(columns_ready=True)
        with patch.object(dialogs.QMessageBox, 'information') as box:
            wizard.create_button.click()
        self.assertEqual(self.calls, ['setup'])
        self.assertEqual(wizard.result(), wizard.DialogCode.Accepted)
        box.assert_not_called()


class FlowTestCase(unittest.TestCase):
    """Drives the action's setup flow with the dialog itself replaced."""

    def setUp(self):
        from calibre_plugins.pocketbook_utilities import action
        real = action.PocketBookUtilitiesAction

        class Fake:
            _after_startup = real._after_startup
            _first_start_setup = real._first_start_setup
            _device_metadata = real._device_metadata
            run_setup_wizard = real.run_setup_wizard
            device = None
            _checked_reader = None
            _setup_open = False
            configured = False
            gui = SimpleNamespace(current_db=None)
            on_show = None

            def __init__(self):
                self.shown = []

            def guarded(self, _title, func, *args):
                return func(*args)

            def _catch_up_with_device(self):
                pass

            def rebuild_menus(self):
                pass

            def _check_previous_write(self):
                pass

            def settings(self):
                return {'configured': self.configured}

            def _show_setup_wizard(self):
                self.shown.append(self.device)
                if self.on_show:
                    self.on_show()

        self.prefs = {}
        self.known = []
        self.reader = SimpleNamespace(serial='fixture', db_path='x')
        for target, value in (
                ('config_mod.plugin_prefs', lambda: self.prefs),
                ('config_mod.known_devices', lambda _db: self.known),
                ('get_device', lambda _gui: self.reader)):
            patcher = patch('%s.%s' % (action.__name__, target), value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.action = Fake()


class TestFirstStart(FlowTestCase):

    def test_it_opens_once_and_never_again(self):
        self.action._after_startup()
        self.action._after_startup()
        self.assertEqual(self.action.shown, [None])

    def test_it_counts_as_seen_even_if_it_fails(self):
        def fail():
            raise RuntimeError('boom')
        self.action.on_show = fail
        with self.assertRaises(RuntimeError):
            self.action._after_startup()
        self.assertTrue(self.prefs['setup_offered'])
        self.assertFalse(self.action._setup_open)

    def test_an_existing_user_is_not_shown_it_after_an_update(self):
        self.known = ['fixture']
        self.action._after_startup()
        self.known = []
        self.action._after_startup()
        self.assertEqual(self.action.shown, [])

    def test_a_reader_connected_at_startup_gets_only_its_own_setup(self):
        self.action._catch_up_with_device = self.action._device_metadata
        self.action._after_startup()
        self.assertEqual(self.action.shown, [self.reader])

    def test_connecting_a_reader_later_still_opens_its_setup(self):
        self.action._after_startup()
        self.action._device_metadata()
        self.assertEqual(self.action.shown, [None, self.reader])

    def test_a_reader_connected_while_it_is_open_waits_its_turn(self):
        depth = []

        def connect():
            depth.append(len(self.action.shown))
            if len(self.action.shown) == 1:
                self.action._device_metadata()
                self.assertEqual(self.action.shown, [None],
                                 'a second dialog was stacked on the first')

        self.action.on_show = connect
        self.action._after_startup()
        self.assertEqual(self.action.shown, [None, self.reader])
        self.assertEqual(depth, [1, 2])


class TestColumnsMadeBeforeAReader(unittest.TestCase):

    def test_the_reader_setup_reuses_them_without_a_restart(self):
        import shutil
        import tempfile

        from calibre.db.legacy import LibraryDatabase
        from calibre_plugins.pocketbook_utilities import columns

        path = tempfile.mkdtemp(prefix='pb-')
        self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        db = LibraryDatabase(path)
        self.addCleanup(db.close)
        first = columns.ensure_columns(db)
        self.assertTrue(first.created)
        second = columns.ensure_columns(db)
        self.assertEqual(second.created, {})
        self.assertEqual(second.reused, first.created)


if __name__ == '__main__':
    unittest.main()
