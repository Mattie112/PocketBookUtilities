"""The toolbar button, its menu, and what each entry does."""

import traceback
from functools import partial

from qt.core import QIcon, QMenu, QPixmap, QToolButton

from calibre.gui2 import error_dialog, info_dialog, question_dialog
from calibre.gui2.actions import InterfaceAction

from calibre_plugins.pocketbook_utilities import columns as columns_mod
from calibre_plugins.pocketbook_utilities import config as config_mod
from calibre_plugins.pocketbook_utilities import runner
from calibre_plugins.pocketbook_utilities.common.compat import (
    PluginError, debug, set_debug)
from calibre_plugins.pocketbook_utilities.common.dialogs import (
    ChangeReviewDialog, MetadataReviewDialog, SetupWizard,
    TextReportDialog, show_error)
from calibre_plugins.pocketbook_utilities.device import db as dbmod
from calibre_plugins.pocketbook_utilities.device.detect import get_device
from calibre_plugins.pocketbook_utilities.sync.engine import Mode
from calibre_plugins.pocketbook_utilities.sync.fields import BY_KEY, FIELDS
from calibre_plugins.pocketbook_utilities.sync.model import MatchConfidence

#: Path inside the plugin zip, as build.py packs it.
PLUGIN_ICON = 'resources/images/icon.png'

FIELD_LABELS = {spec.key: spec.label for spec in FIELDS}

READ_FIELDS = {'read', 'read_date', 'favourite'}
POSITION_FIELDS = {'position', 'progress', 'last_read'}
COLLECTION_FIELDS = {'collections'}


class PocketBookUtilitiesAction(InterfaceAction):
    name = 'PocketBook Utilities'
    action_spec = ('PocketBook Utilities', None,
                   'Sync reading status, positions and collections with a '
                   'PocketBook reader', None)
    action_type = 'current'
    popup_type = QToolButton.ToolButtonPopupMode.MenuButtonPopup
    dont_add_to = frozenset(['context-menu-device'])

    def genesis(self):
        self.device = None
        self._checked_reader = None
        self._sync_running = False
        self._setup_open = False
        self.menu = QMenu(self.gui)
        self.menu.aboutToShow.connect(self.rebuild_menus)
        icon = self._load_icon()
        if icon is not None:
            self.qaction.setIcon(icon)
        self.qaction.setMenu(self.menu)
        self.qaction.triggered.connect(self.sync_now)
        set_debug(bool(config_mod.plugin_prefs().get('debug')))

    def _load_icon(self):
        try:
            data = self.load_resources([PLUGIN_ICON]).get(PLUGIN_ICON)
        except Exception as err:
            debug('could not read %s from the plugin: %s'
                  % (PLUGIN_ICON, err))
            return None
        if not data:
            debug('%s is missing from the plugin zip; the toolbar button '
                  'will show text only' % PLUGIN_ICON)
            return None
        pixmap = QPixmap()
        if not pixmap.loadFromData(data):
            debug('%s is not a readable image' % PLUGIN_ICON)
            return None
        return QIcon(pixmap)

    def initialization_complete(self):
        try:
            from calibre.gui2.device import device_signals
            device_signals.device_connection_changed.connect(
                self._device_changed)
            device_signals.device_metadata_available.connect(
                self._device_metadata)
        except Exception as err:
            debug('could not subscribe to device signals: %s' % err)

        # A reader that was already plugged in when calibre started has
        # emitted device_metadata_available before we could subscribe, so
        # look for one directly as well.
        from qt.core import QTimer
        QTimer.singleShot(2000, self._after_startup)
        self.rebuild_menus()

    def _after_startup(self):
        # In this order: with a reader attached, its own setup is the one
        # that matters.
        self._catch_up_with_device()
        self.guarded('Setup failed', self._first_start_setup)

    def _first_start_setup(self):
        """Open setup once after installing, without waiting for a reader.

        Columns only load when calibre restarts, so creating them now means
        the first sync does not have to wait for that. Only ever once: the
        user may have closed it on purpose.
        """
        prefs = config_mod.plugin_prefs()
        if prefs.get('setup_offered'):
            return
        prefs['setup_offered'] = True
        if self.device is not None:
            return
        if config_mod.known_devices(self.gui.current_db):
            debug('this library is already set up; not offering setup')
            return
        self.run_setup_wizard()

    def _catch_up_with_device(self):
        if self.device is not None:
            return
        try:
            device = get_device(self.gui)
        except Exception as err:
            debug('could not look for an already-connected device: %s' % err)
            return
        if device is None:
            return
        debug('found a device that was connected before we subscribed')
        self._device_metadata()

    def library_changed(self, db):
        self.device = None
        self._catch_up_with_device()
        self.rebuild_menus()

    # -- device lifecycle ----------------------------------------------
    def _device_changed(self, connected):
        if not connected:
            self.device = None
            self._checked_reader = None
        self.rebuild_menus()

    def _device_metadata(self):
        self.device = get_device(self.gui)
        self.rebuild_menus()
        if self.device is None:
            return
        reader = (self.device.serial, self.device.db_path)
        if self._checked_reader != reader:
            self._checked_reader = reader
            self._check_previous_write()
        settings = self.settings()
        if not settings.get('configured'):
            # With setup already open, run_setup_wizard picks this reader up
            # once that closes, rather than stacking a second dialog on it.
            if not self._setup_open:
                self.run_setup_wizard()
            return
        # Deferred so the connect signal returns at once, and so a device
        # that was already plugged in does not sync before the window is up.
        from qt.core import QTimer
        QTimer.singleShot(1500, self._sync_on_connect)

    def _sync_on_connect(self):
        """Run the sync the user asked for when the reader is plugged in."""
        if self.device is None or self._sync_running:
            return
        settings = self.settings()
        mode = config_mod.on_connect_mode(settings)
        if mode not in config_mod.ON_CONNECT_ACTIVE:
            return
        debug('syncing on connect, mode %s' % mode)
        self.guarded('Sync on connect failed', self._run_sync,
                     Mode.MERGE, None, False, None, mode)

    def settings(self):
        return config_mod.settings_for(self.gui.current_db, self.device)

    def save(self, values):
        serial = config_mod.resolve_serial(self.gui.current_db, self.device)
        if serial is None:
            debug('no device known yet; settings not saved')
            return False
        config_mod.save_device_settings(self.gui.current_db, serial, values)
        return True

    def _check_previous_write(self):
        try:
            outcome = runner.verify_last_write(self.device, unattended=True)
        except Exception as err:
            debug('could not verify the previous write: %s' % err)
            return
        if outcome is None or outcome[0]:
            return
        error_dialog(self.gui, 'Reader differs from the last write',
                     outcome[1], show=True)
        # Said once. Without this the same dialog comes back on every
        # connection and every library switch until the next write; the
        # menu entry still reports it for anyone who asks.
        try:
            runner.acknowledge_receipt(self.device)
        except Exception as err:
            debug('could not mark the receipt as reported: %s' % err)

    # -- menu ----------------------------------------------------------
    def rebuild_menus(self):
        self.menu.clear()
        has_device = self.device is not None
        caps = self.device.caps if has_device else None
        configured = self.settings().get('configured') if has_device else False

        def add(text, slot, enabled=True, why=None, menu=None):
            target = menu if menu is not None else self.menu
            action = target.addAction(text)
            action.triggered.connect(slot)
            action.setEnabled(bool(enabled))
            if not enabled and why:
                action.setToolTip(why)
                action.setStatusTip(why)
            return action

        no_device = 'No PocketBook is connected'
        not_set_up = 'Run "Set up columns" first'
        ready = has_device and configured

        add('&Sync now (review changes)…', self.sync_now,
            enabled=ready,
            why=no_device if not has_device else not_set_up)
        add('Sync &selected books…', self.sync_selected,
            enabled=ready and bool(self._selected_ids()),
            why=(no_device if not has_device else
                 not_set_up if not configured else
                 'Select some books in the library first'))
        self.menu.addSeparator()

        send = self.menu.addMenu('Send to device')
        send.setEnabled(ready)
        _explain(send, ready, no_device if not has_device else not_set_up)
        add('Send &everything (overwrite the device)…',
            partial(self.forced_sync, Mode.FORCE_SEND, None),
            enabled=ready, menu=send)
        add('Send &read status and favourites…',
            partial(self.forced_sync, Mode.FORCE_SEND, READ_FIELDS),
            enabled=ready, menu=send)
        add('Send &collections…',
            partial(self.forced_sync, Mode.FORCE_SEND, COLLECTION_FIELDS),
            enabled=ready and bool(caps and caps.has_shelves), menu=send)
        add('Fix &titles, authors and series on the device…',
            self.push_metadata, enabled=has_device, menu=send)

        load = self.menu.addMenu('Load from device')
        load.setEnabled(ready)
        _explain(load, ready, no_device if not has_device else not_set_up)
        add('Load &everything (overwrite calibre)…',
            partial(self.forced_sync, Mode.FORCE_LOAD, None),
            enabled=ready, menu=load)
        add('Load &read status and favourites…',
            partial(self.forced_sync, Mode.FORCE_LOAD, READ_FIELDS),
            enabled=ready, menu=load)
        add('Load reading &positions and progress…',
            partial(self.forced_sync, Mode.FORCE_LOAD, POSITION_FIELDS),
            enabled=ready, menu=load)
        add('Load &collections…',
            partial(self.forced_sync, Mode.FORCE_LOAD, COLLECTION_FIELDS),
            enabled=ready and bool(caps and caps.has_shelves), menu=load)

        self.menu.addSeparator()
        add('Show device &information…', self.show_device_info,
            enabled=has_device, why=no_device)
        add('Books on the device not in this &library…',
            self.show_device_only, enabled=has_device, why=no_device)
        add('Check the device &database…', self.check_database,
            enabled=has_device, why=no_device)

        self.menu.addSeparator()
        add('&Back up the device database now', self.backup_now,
            enabled=has_device, why=no_device)
        add('&Restore a backup…', self.restore_backup,
            enabled=has_device, why=no_device)
        add('&Verify the last write…', self.verify_write,
            enabled=has_device, why=no_device)

        self.menu.addSeparator()
        add('Set &up columns…', self.setup_columns)
        add('Run setup a&gain…', self.run_setup)
        add('&Customize this plugin…', self.show_configuration)

    # -- helpers -------------------------------------------------------
    def _selected_ids(self):
        try:
            rows = self.gui.library_view.selectionModel().selectedRows()
            return [self.gui.library_view.model().id(row) for row in rows]
        except Exception:
            return []

    def require_device(self):
        if self.device is None:
            self.device = get_device(self.gui)
        if self.device is None:
            raise PluginError(
                'No PocketBook is connected.',
                'Connect the reader in USB storage mode and wait for calibre '
                'to finish reading it.')
        return self.device

    def guarded(self, title, func, *args, **kwargs):
        """Run *func*, turning any failure into a dialog the user can read."""
        try:
            return func(*args, **kwargs)
        except PluginError as err:
            show_error(self.gui, title, err.message, err.detail)
        except Exception as err:
            show_error(self.gui, title,
                       '%s: %s' % (type(err).__name__, err),
                       traceback.format_exc())
        return None

    # -- features ------------------------------------------------------
    def setup_columns(self):
        self.guarded('Could not set up columns', self._setup_columns_inner)

    def _setup_columns_inner(self):
        text = self._create_columns()
        info_dialog(self.gui, 'Column setup', text, show=True)

    def _create_columns(self):
        """Create the columns and wire the mapping into the settings.

        Only fields without a usable column are set up. A field the user
        pointed at a column of their own on the Columns tab keeps it:
        replacing the whole mapping with the setup result would quietly
        move that field onto a new, empty ``#pb_`` column.
        """
        needed = self._fields_needing_columns()
        result = columns_mod.ensure_columns_for_gui(
            self.gui, reuse_existing=True, only_fields=needed,
            reserved=self.settings().get('columns', {}).values())
        if self.device is not None:
            mapping = {field: lookup for field, lookup
                       in self.settings().get('columns', {}).items()
                       if field not in needed}
            mapping.update(result.mapping)
            values = {'columns': mapping}
            if not result.failed:
                values['configured'] = True
            self.save(values)
        self.rebuild_menus()

        text = result.describe()
        if result.needs_restart:
            text += ('\n\nRestart calibre to see the new columns in the '
                     'book list.')
        return text

    def _fields_needing_columns(self):
        """Fields whose mapped column is missing, or that have none."""
        mapping = self.settings().get('columns', {})
        existing = columns_mod.current_custom_columns(
            self.gui.library_view.model().db)
        return {spec.field for spec in columns_mod.COLUMN_SPECS
                if (mapping.get(spec.field) or '').lstrip('#')
                not in existing}

    def run_setup(self):
        self.guarded('Setup failed', self.run_setup_wizard)

    def run_setup_wizard(self):
        """Show setup for the connected reader, or the part needing none."""
        had_device = self.device is not None
        self._setup_open = True
        try:
            self._show_setup_wizard()
        finally:
            self._setup_open = False
        if (not had_device and self.device is not None
                and not self.settings().get('configured')):
            debug('a reader was connected while setup was open')
            self.run_setup_wizard()

    def _show_setup_wizard(self):
        from calibre.gui2 import gprefs
        from calibre_plugins.pocketbook_utilities import toolbar

        device = self.device
        needs_button = not toolbar.is_reachable(gprefs)
        try:
            planned = columns_mod.plan_setup(
                self.gui.library_view.model().db,
                only_fields=self._fields_needing_columns(),
                reserved=self.settings().get('columns', {}).values())
            preview = columns_mod.describe_plan(planned)
            ready = all(item.action == 'reuse' for item in planned)
        except Exception as err:
            debug('could not work out the column plan: %s' % err)
            preview = ''
            ready = False
        wizard = SetupWizard(self.gui, device, self._create_columns,
                             needs_toolbar_button=needs_button,
                             column_preview=preview,
                             columns_ready=ready)
        if not wizard.exec():
            return
        if wizard.wants_toolbar_button:
            self.guarded('Could not add the toolbar button',
                         toolbar.ensure_button, self.gui)
        if wizard.wants_backup:
            self.guarded('Backup failed', self.backup_now, quiet=True)
        if wizard.wants_dry_run:
            self.guarded('Dry run failed', self._run_sync, Mode.MERGE,
                         None, True)

    def sync_now(self):
        self.guarded('Sync failed', self._run_sync, Mode.MERGE, None, False)

    def sync_selected(self):
        ids = self._selected_ids()
        if not ids:
            return info_dialog(self.gui, 'Nothing selected',
                               'Select some books in the library first.',
                               show=True)
        self.guarded('Sync failed', self._run_sync, Mode.MERGE, ids, False)

    def forced_sync(self, mode, fields):
        self.guarded('Sync failed', self._run_sync, mode, None, False, fields)

    def _require_live_columns(self, settings):
        """Refuse to sync into columns calibre has not loaded yet.

        ``db.create_custom_column`` writes the column immediately, but
        calibre only picks it up when it restarts. Without this check the
        first sync after setup would fail part-way through writing.
        """
        api = self.gui.current_db.new_api
        required = columns_mod.validate_mapping(settings)
        missing = sorted(required.difference(api.field_metadata.custom_field_keys()))
        if missing:
            raise PluginError(
                'calibre has not loaded the new columns yet.',
                'Restart calibre, then sync again.\n\nWaiting for: %s\n\n'
                'The columns exist in the library already; calibre only '
                'picks up new columns when it starts.' % ', '.join(missing))

        columns_mod.validate_mapping(
            settings, columns_mod.current_custom_columns(self.gui.current_db))

    def _run_sync(self, mode, restrict_to, dry_run, only_fields=None,
                  on_connect=None):
        """Run a sync.

        *on_connect* is the automatic mode when this was triggered by
        plugging the reader in, and ``None`` when the user asked from the
        menu. It decides which changes are applied without being shown and
        keeps the run quiet when there is nothing to do.
        """
        device = self.require_device()
        settings = self.settings()
        if not dry_run:
            self._require_live_columns(settings)
        if only_fields is not None:
            settings = dict(settings)
            settings['enabled_fields'] = [
                key for key in settings.get('enabled_fields', ())
                if key in only_fields]
        automatic = on_connect is not None

        if self._sync_running:
            return None
        context = runner.SyncContext(self.gui, device, settings)
        self._sync_running = True
        try:
            plan = context.read(restrict_to=restrict_to, mode=mode)
            self.device = context.device
            if automatic and context.review_after_restore:
                self._status('Backup restored. Run a manual sync to review the reader.')
                return None

            full_manual = (not automatic and not dry_run and mode is Mode.MERGE
                           and restrict_to is None and only_fields is None
                           and not plan.unresolved)
            if plan.is_empty:
                if not dry_run:
                    context.remember()
                if plan.errors:
                    return error_dialog(
                        self.gui, 'Collections template failed',
                        runner.describe_collection_errors(plan.errors), show=True)
                if plan.unresolved:
                    return TextReportDialog(self.gui, 'Unresolved differences',
                                            plan.unresolved_message()).exec()
                if full_manual:
                    context.finish_restore_review()
                if automatic:
                    debug('nothing to do on connect')
                    return None
                return info_dialog(
                    self.gui, 'Nothing to do',
                    'Everything is already in step.\n\n%s' % plan.summary(),
                    show=True)

            if automatic:
                silent, needs_review = runner.split_for_connect(
                    plan, on_connect)
            else:
                silent, needs_review = [], list(plan.all_changes)

            # An automatic run always shows whatever the split held back;
            # that is the whole point of holding it back. A manual run shows
            # everything unless the user turned review off.
            show_review = plan.unresolved or (needs_review and (
                dry_run or automatic
                or settings.get('always_review', True)
                or plan.errors
                or any(change.requires_review or not change.selected
                       or not change.link.is_trusted for change in needs_review)))

            if show_review:
                dialog = ChangeReviewDialog(
                    self.gui, runner.sub_plan(plan, needs_review),
                    FIELD_LABELS, read_only=dry_run,
                    title=('What would change' if dry_run
                           else 'Review changes'),
                    applied=silent)
                accepted = dialog.exec()
                if dry_run:
                    return None
                if not accepted:
                    # Cancelling refuses the changes shown. Anything the
                    # user already chose to apply automatically still goes
                    # ahead, which is what they asked for.
                    for change in needs_review:
                        change.selected = False
            elif needs_review:
                silent = silent + needs_review
                needs_review = []

            # Identity, not equality: two changes can hold identical values.
            silent_ids = {id(c) for c in silent}
            reviewed_ids = {id(c) for c in needs_review}
            for change in plan.all_changes:
                if id(change) in silent_ids:
                    change.selected = True
                elif id(change) not in reviewed_ids:
                    change.selected = False

            if not runner.has_selected_changes(plan):
                return None

            calibre_written, device_written = context.apply()
            if full_manual and not plan.errors and all(
                    change.selected for change in plan.all_changes):
                context.finish_restore_review()
            ejected = False
            if device_written and settings.get('eject_after_write'):
                ejected = self._eject()
            message = runner.completion_message(calibre_written,
                                                device_written, ejected)
            if automatic and not device_written:
                # A quiet load is what was asked for; say so in the status
                # bar rather than interrupting.
                self._status(message.splitlines()[0])
            else:
                info_dialog(self.gui, 'Sync finished', message, show=True)
        finally:
            context.close()
            self._sync_running = False
        return None

    def _status(self, message):
        try:
            self.gui.status_bar.show_message('PocketBook: ' + message, 8000)
        except Exception as err:
            debug('could not show a status message: %s' % err)

    def _eject(self):
        manager = self.gui.device_manager
        try:
            if not manager.is_device_present:
                return False
            manager.umount_device()
            return not manager.is_device_present
        except Exception as err:
            debug('could not eject the device: %s' % err)
            return False

    def push_metadata(self):
        self.guarded('Could not update device metadata',
                     self._push_metadata_inner)

    def _push_metadata_inner(self):
        from calibre_plugins.pocketbook_utilities.sync import metadata_push

        device = self.require_device()
        settings = self.settings()
        context = runner.SyncContext(self.gui, device, settings)
        try:
            context.read()
            ids = [link.calibre_id for link in context.inputs.links]
            meta = runner.read_calibre_metadata(self.gui, ids)

            changes = metadata_push.build_metadata_changes(
                context.inputs.links, context.index.by_book_id, meta,
                context.caps,
                push_title=bool(settings.get('push_title')),
                push_author=bool(settings.get('push_author', True)),
                push_series=bool(settings.get('push_series', True)),
                missing_authors_only=bool(
                    settings.get('push_missing_authors_only')),
                trust_floor=MatchConfidence(
                    int(settings.get('trust_floor', 2))),
                allow_clear=bool(settings.get('allow_clear')))

            if not changes:
                return info_dialog(
                    self.gui, 'Nothing to do',
                    'The device already has the right titles and authors.',
                    show=True)

            dialog = MetadataReviewDialog(self.gui, changes)
            if not dialog.exec():
                return None
            chosen = dialog.selected_changes()
            if not chosen:
                return info_dialog(self.gui, 'Nothing selected',
                                   'No changes were ticked.', show=True)

            context.require_current_device()
            chosen_ids = {change.calibre_id for change in chosen}
            context.validate_calibre_matches(chosen_ids)
            live_meta = runner.read_calibre_metadata(self.gui, chosen_ids)
            if any(live_meta[book_id] != meta[book_id] for book_id in chosen_ids):
                raise PluginError('Calibre metadata changed during review.',
                                  'Run the operation again to review current values.')
            runner.make_backup(
                context.device,
                keep=int(config_mod.plugin_prefs().get('backup_keep', 10)))
            context.require_current_device()
            with context.copy.write() as conn:
                context.validate_device(conn, {change.device_book_id for change in chosen})
                metadata_push.validate_targets(conn, chosen)
                written = metadata_push.apply_metadata(conn, chosen)
            info_dialog(self.gui, 'Device metadata updated',
                        'Updated %d book(s).\n\nEject the reader from '
                        'calibre before unplugging it, so it keeps these '
                        'changes.' % written, show=True)
        finally:
            context.close()
        return None

    def show_device_info(self):
        self.guarded('Could not read the device', self._show_device_info)

    def _show_device_info(self):
        device = self.require_device()
        copy = dbmod.WorkingCopy(device.db_path)
        try:
            conn = copy.open()
            from calibre_plugins.pocketbook_utilities.device.detect import (
                complete_from_db)
            device = complete_from_db(device, conn)
            self.device = device
            counts = []
            for table in ('books_impl', 'files', 'folders', 'books_settings',
                          'bookshelfs', 'bookshelfs_books'):
                if table not in device.caps.tables:
                    continue
                total = conn.execute(
                    'SELECT COUNT(*) FROM "%s"' % table).fetchone()[0]
                counts.append((table, str(total)))
        finally:
            copy.close()

        lines = ['%-22s %s' % (key + ':', value)
                 for key, value in device.summary()]
        lines.append('')
        lines.append('Rows in the device database:')
        lines += ['  %-22s %s' % (name, value) for name, value in counts]
        lines.append('')
        lines.append('What this device supports:')
        for label, available in device.caps.describe():
            lines.append('  [%s] %s' % ('x' if available else ' ', label))
        if not device.caps.is_reference_version:
            lines.append('')
            lines.append('Note: this database reports schema version %s; the '
                         'plugin was developed against 39. Unsupported '
                         'features are disabled above rather than guessed at.'
                         % device.caps.db_version)
        TextReportDialog(self.gui, 'PocketBook device information',
                         '\n'.join(lines)).exec()

    def show_device_only(self):
        self.guarded('Could not read the device', self._show_device_only)

    def _show_device_only(self):
        device = self.require_device()
        context = runner.SyncContext(self.gui, device, self.settings())
        try:
            context.read()
            rows = context.inputs.device_only
            unmatched = context.inputs.unmatched_calibre
        finally:
            context.close()

        lines = ['%d book(s) are in the device database but not matched to '
                 'this library.' % len(rows),
                 'They are never modified by this plugin.', '']
        for row in sorted(rows, key=lambda r: (r.author or '', r.title or '')):
            lines.append('  %-38s %-26s %s'
                         % ((row.title or '')[:38],
                            (row.author or '')[:26], row.relpath))
        if unmatched:
            lines += ['', '%d book(s) in calibre are listed as being on the '
                      'device but were not found in its database:'
                      % len(unmatched)]
            api = self.gui.current_db.new_api
            titles = api.all_field_for('title', unmatched)
            for book_id in unmatched:
                lines.append('  %s' % titles.get(book_id, book_id))
            lines += ['', 'That usually means the reader has not re-scanned '
                      'its library yet.']
        TextReportDialog(self.gui, 'Books on the device', '\n'.join(lines)).exec()

    def check_database(self):
        self.guarded('Could not check the database', self._check_database)

    def _check_database(self):
        device = self.require_device()
        copy = dbmod.WorkingCopy(device.db_path)
        try:
            conn = copy.open()
            from calibre_plugins.pocketbook_utilities.device.schema import (
                introspect)
            report = dbmod.integrity_report(conn, introspect(conn))
        finally:
            copy.close()
        TextReportDialog(self.gui, 'Device database check', report).exec()

    def backup_now(self, quiet=False):
        def run():
            device = self.require_device()
            keep = int(config_mod.plugin_prefs().get('backup_keep', 10))
            path = runner.make_backup(device, keep=keep)
            if not quiet:
                info_dialog(self.gui, 'Backup written',
                            'The device database was copied to:\n\n%s' % path,
                            show=True)
            return path
        return self.guarded('Backup failed', run)

    def restore_backup(self):
        self.guarded('Restore failed', self._restore_backup)

    def _restore_backup(self):
        from qt.core import QInputDialog
        device = self.require_device()
        backups = runner.list_backups(device.serial)
        if not backups:
            return info_dialog(self.gui, 'No backups',
                               'This device has no backups yet.', show=True)

        import time as _time
        labels = ['%s  (%.1f MB, %s)'
                  % (b['name'], b['size'] / 1048576.0,
                     _time.strftime('%Y-%m-%d %H:%M',
                                    _time.localtime(b['mtime'])))
                  for b in reversed(backups)]
        choice, ok = QInputDialog.getItem(
            self.gui, 'Restore a backup',
            'This replaces the reader\'s library database.\n'
            'Reading positions and collections recorded since the backup '
            'will be lost.\n\nChoose a backup:', labels, 0, False)
        if not ok:
            return None
        selected = list(reversed(backups))[labels.index(choice)]

        if not question_dialog(
                self.gui, 'Restore this backup?',
                'Replace the device library database with\n\n%s\n\n'
                'This cannot be undone.' % selected['name']):
            return None

        current = get_device(self.gui)
        if (current is None or current.serial != device.serial
                or current.db_path != device.db_path):
            raise PluginError('The reader changed while choosing a backup.',
                              'Open Restore a backup again for the current reader.')
        runner.restore_with_safety_backup(current, selected['path'])
        info_dialog(self.gui, 'Backup restored',
                    'The device database was restored from %s.\n\n'
                    'Eject the reader before unplugging it.'
                    % selected['name'], show=True)
        return None

    def verify_write(self):
        def run():
            device = self.require_device()
            outcome = runner.verify_last_write(device)
            if outcome is None:
                info_dialog(self.gui, 'Nothing to verify',
                            'This plugin has not written to the device yet.',
                            show=True)
                return
            ok, message = outcome
            if ok:
                info_dialog(self.gui, 'Last write verification', message,
                            show=True)
            else:
                error_dialog(self.gui, 'Reader differs from the last write', message,
                             show=True)
        self.guarded('Could not verify', run)

    def show_configuration(self):
        self.interface_action_base_plugin.do_user_config(self.gui)
        self.rebuild_menus()


def _explain(submenu, enabled, why):
    """Give a disabled submenu a reason instead of echoing its own name."""
    action = submenu.menuAction()
    action.setToolTip('' if enabled else why)
    action.setStatusTip('' if enabled else why)
