"""Dialogs shared by the plugin.

The review dialog is the centrepiece: nothing is ever written to calibre or
to the reader without it having been listed here first, with the reason the
plugin picked that direction.
"""

import datetime

from qt.core import (
    QAbstractItemView, QApplication, QCheckBox, QDialog, QDialogButtonBox,
    QFont, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
    QMessageBox, QPushButton, QSize, QSizePolicy, Qt, QTableWidget,
    QTableWidgetItem,
    QTextBrowser, QVBoxLayout, QWidget)

from ..sync.metadata_push import DERIVED_FROM
from ..sync.model import Side

MAX_VALUE_CHARS = 60


def format_value(value):
    """A short, readable rendering of any value a field can hold."""
    if value is None or value == '':
        return '—'                       # em dash: "nothing"
    if isinstance(value, bool):
        return 'Yes' if value else 'No'
    if isinstance(value, datetime.datetime):
        return value.strftime('%Y-%m-%d %H:%M')
    if isinstance(value, (set, frozenset, list, tuple)):
        items = sorted(str(v) for v in value)
        return ', '.join(items) if items else '—'
    if isinstance(value, float):
        return '%.0f%%' % value
    text = str(value)
    if len(text) > MAX_VALUE_CHARS:
        return text[:MAX_VALUE_CHARS - 1] + '…'
    return text


class ErrorDialog(QDialog):
    """An error the user can actually act on, with the traceback available.

    The plugin this replaces showed every failure as "Unknown error.", which
    made real bugs impossible to report. Here the cause comes first and the
    traceback is one click away.
    """

    def __init__(self, parent, title, message, detail=None):
        QDialog.__init__(self, parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)

        label = QLabel(message)
        label.setWordWrap(True)
        font = label.font()
        font.setBold(True)
        label.setFont(font)
        layout.addWidget(label)

        self.detail_view = QPlainTextEdit(detail or '')
        self.detail_view.setReadOnly(True)
        self.detail_view.setVisible(False)
        self.detail_view.setMinimumHeight(220)
        layout.addWidget(self.detail_view)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        if detail:
            self.toggle = buttons.addButton(
                'Show &details', QDialogButtonBox.ButtonRole.ActionRole)
            self.toggle.clicked.connect(self._toggle_details)
            copy_button = buttons.addButton(
                '&Copy', QDialogButtonBox.ButtonRole.ActionRole)
            copy_button.clicked.connect(self._copy)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self.resize(QSize(620, 200))

    def _toggle_details(self):
        visible = not self.detail_view.isVisible()
        self.detail_view.setVisible(visible)
        self.toggle.setText('Hide &details' if visible else 'Show &details')
        self.adjustSize()

    def _copy(self):
        QApplication.clipboard().setText(self.detail_view.toPlainText())


def show_error(parent, title, message, detail=None):
    ErrorDialog(parent, title, message, detail).exec()


class TextReportDialog(QDialog):
    """A read-only report: device information, integrity check, book lists."""

    def __init__(self, parent, title, text, monospace=True):
        QDialog.__init__(self, parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        if monospace:
            view.setFont(QFont('Consolas' if hasattr(QFont, 'Monospace')
                               else 'monospace'))
        layout.addWidget(view)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        copy_button = buttons.addButton(
            '&Copy', QDialogButtonBox.ButtonRole.ActionRole)
        copy_button.clicked.connect(
            lambda: QApplication.clipboard().setText(view.toPlainText()))
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self.resize(QSize(820, 560))


class CheckTableDialog(QDialog):
    """A sortable table with a tick box in the first column of every row.

    Both review dialogs are this: rows the user can re-sort, each mapped
    back to the thing it stands for however the table is ordered.
    """

    CHECK_COLUMN = 0

    def _make_table(self, row_count, headers):
        table = QTableWidget(row_count, len(headers), self)
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setVisible(False)
        return table

    def _finish_table(self, table, stretch):
        """Call once the rows are in: sorting while filling moves them."""
        header = table.horizontalHeader()
        for column in stretch:
            header.setSectionResizeMode(column,
                                        QHeaderView.ResizeMode.Stretch)
        table.resizeColumnToContents(self.CHECK_COLUMN)
        table.setSortingEnabled(True)

    def _check_item(self, index, checked=True, checkable=True):
        """The tick box for the row that stands for entry *index*."""
        item = QTableWidgetItem()
        # Remember which entry this row is, so the tick boxes still map
        # correctly after the user re-sorts the table.
        item.setData(Qt.ItemDataRole.UserRole, index)
        if checkable:
            item.setFlags(Qt.ItemFlag.ItemIsUserCheckable
                          | Qt.ItemFlag.ItemIsEnabled)
            item.setCheckState(Qt.CheckState.Checked if checked
                               else Qt.CheckState.Unchecked)
        else:
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        return item

    def _check_items(self, entries):
        """``(check_item, entry)`` pairs, correct whatever the sort order."""
        for row in range(self.table.rowCount()):
            item = self.table.item(row, self.CHECK_COLUMN)
            if item is None:
                continue
            index = item.data(Qt.ItemDataRole.UserRole)
            if index is None or not 0 <= int(index) < len(entries):
                continue
            yield item, entries[int(index)]

    def _tick(self, entries, predicate):
        for item, entry in self._check_items(entries):
            item.setCheckState(Qt.CheckState.Checked if predicate(entry)
                               else Qt.CheckState.Unchecked)

    def _selection_buttons(self, pairs):
        row = QHBoxLayout()
        for label, slot in pairs:
            button = QPushButton(label)
            button.clicked.connect(slot)
            row.addWidget(button)
        row.addStretch(1)
        return row

    def _ok_cancel(self, ok_text):
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        return buttons


COLUMNS = ('', 'Book', 'What', 'Direction', 'From', 'To', 'Why')
CHECK_COL, TITLE_COL, FIELD_COL, DIR_COL, OLD_COL, NEW_COL, WHY_COL = range(7)


class ChangeReviewDialog(CheckTableDialog):
    """Lists every proposed change and lets the user veto any of them."""

    def __init__(self, parent, plan, field_labels, read_only=False,
                 title='Review changes', applied=None):
        QDialog.__init__(self, parent)
        self.plan = plan
        self.read_only = read_only
        self.field_labels = field_labels
        # Changes the user asked to have applied without approving, shown
        # so this dialog accounts for the whole sync. They are applied when
        # it closes, whichever button is pressed: reporting "0 changes for
        # calibre" while three were about to be made was worse than saying
        # nothing at all.
        self.applied = list(applied or ())
        # Sorted by book, then by field, so a book's changes stay together
        # and the order is something the reader can predict. Clicking a
        # column header re-sorts.
        #
        # Fields follow the order of *field_labels* rather than their
        # alphabet, so a book reads status, then dates, then progress and
        # position, then collections. Sorting the labels instead produced
        # "Read date, Favourite, Read status", which is an order nobody
        # thinks in.
        order = {key: index for index, key in enumerate(field_labels)}
        last = len(order)

        def sort_key(change):
            return ((change.link.title or '').casefold(),
                    order.get(change.field, last),
                    field_labels.get(change.field, change.field))

        self.changes = sorted(
            list(plan.calibre_changes) + list(plan.device_changes),
            key=sort_key)
        # Already-applied rows sit among the rest, so one book's whole story
        # is in one place rather than split across two lists.
        self.rows = sorted(
            [(c, True) for c in self.changes]
            + [(c, False) for c in self.applied],
            key=lambda pair: sort_key(pair[0]))
        # Identity, not equality: two changes can hold identical values.
        self._index_of = {id(c): i for i, c in enumerate(self.changes)}

        self.setWindowTitle(title)
        layout = QVBoxLayout(self)

        heading = QLabel(self._summary())
        heading.setWordWrap(True)
        layout.addWidget(heading)

        if plan.unresolved:
            differences = QPlainTextEdit(plan.unresolved_message())
            differences.setReadOnly(True)
            differences.setMaximumHeight(110)
            layout.addWidget(differences)

        if plan.errors:
            from ..runner import describe_collection_errors
            failures = QLabel('Collections template failed for %d book(s).'
                              % len(plan.errors))
            failures.setToolTip(describe_collection_errors(plan.errors))
            layout.addWidget(failures)

        sort_note = QLabel('Sorted by book, then by what changes. '
                           'Click a column heading to sort by it.')
        sort_note.setStyleSheet('color: palette(mid);')
        layout.addWidget(sort_note)

        if read_only:
            note = QLabel('This is a dry run. Nothing will be written.')
            note.setStyleSheet('color: palette(mid);')
            layout.addWidget(note)

        self.table = self._make_table(len(self.rows), COLUMNS)
        self._fill()
        self._finish_table(self.table, (TITLE_COL, WHY_COL))
        layout.addWidget(self.table)

        if not read_only:
            layout.addLayout(self._selection_buttons((
                ('Select &all', self.select_all),
                ('Select &none', self.select_none),
                ('Only &confident matches', self.select_trusted))))

        if read_only:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(self.reject)
            buttons.accepted.connect(self.accept)
        else:
            buttons = self._ok_cancel('&Apply selected')
        layout.addWidget(buttons)
        self.resize(QSize(1000, 600))

    def _summary(self):
        """One account of the sync, not one per slice.

        Counting only the rows awaiting approval put "3 will be applied
        automatically" next to "0 change(s) for calibre", when all three
        of them were for calibre.
        """
        plan = self.plan
        if not self.applied:
            return plan.summary()

        to_calibre = sum(1 for c in self.applied
                         if c.direction is Side.CALIBRE)
        to_device = len(self.applied) - to_calibre
        parts = []
        if to_calibre:
            parts.append('%d for calibre' % to_calibre)
        if to_device:
            parts.append('%d for the device' % to_device)
        return ('%s will be applied automatically, whether or not you '
                'approve the rest. Awaiting your approval: %d for calibre, '
                '%d for the device. %d book(s) not matched, %d device '
                'book(s) not in the library.'
                % (' and '.join(parts), len(plan.calibre_changes),
                   len(plan.device_changes), len(plan.unmatched_calibre),
                   len(plan.device_only)))

    def _fill(self):
        for row, (change, editable) in enumerate(self.rows):
            if editable:
                index = self._index_of[id(change)]
                self.table.setItem(row, CHECK_COL, self._check_item(
                    index, checked=change.selected,
                    checkable=not self.read_only))
            else:
                done = QTableWidgetItem('auto')
                done.setFlags(Qt.ItemFlag.ItemIsEnabled)
                done.setToolTip('Applied automatically; not yours to '
                                'approve, as you asked.')
                self.table.setItem(row, CHECK_COL, done)

            title = QTableWidgetItem(change.link.title or
                                     str(change.link.calibre_id))
            if not editable:
                title.setToolTip('Applied automatically when this dialog '
                                 'closes, as you asked.')
            elif not change.link.is_trusted:
                title.setToolTip(
                    'Matched to the device only by %s, so this is unticked '
                    'by default.' % change.link.confidence.label)
            match = 'calibre (%s): %s\nReader (%s): %s' % (
                change.link.library_match or 'unknown match', change.link.lpath,
                change.link.file_match or change.confidence.label, change.link.device_path)
            title.setToolTip((title.toolTip() + '\n' + match).strip())
            self.table.setItem(row, TITLE_COL, title)

            self.table.setItem(row, FIELD_COL, QTableWidgetItem(
                self.field_labels.get(change.field, change.field)))
            direction = ('device → calibre'
                         if change.direction is Side.CALIBRE
                         else 'calibre → device')
            self.table.setItem(row, DIR_COL, QTableWidgetItem(direction))
            for col, value in ((OLD_COL, change.display_old), (NEW_COL, change.display_new)):
                item = QTableWidgetItem(format_value(value))
                item.setToolTip(value if isinstance(value, str) else item.text())
                self.table.setItem(row, col, item)

            reason = change.reason
            if change.field == 'collections':
                old = set(change.display_old or ())
                new = set(change.display_new or ())
                if new - old:
                    reason += '. Add ' + ', '.join(sorted(new - old))
                if old - new:
                    reason += '. Remove ' + ', '.join(sorted(old - new))
            if not editable:
                reason = 'automatic — %s' % reason
            why = QTableWidgetItem(reason)
            why.setToolTip(reason)
            self.table.setItem(row, WHY_COL, why)

    # -- selection helpers ---------------------------------------------
    def select_all(self):
        self._tick(self.changes, lambda change: True)

    def select_none(self):
        self._tick(self.changes, lambda change: False)

    def select_trusted(self):
        self._tick(self.changes, lambda change: (
            change.link.is_trusted and not change.requires_review))

    def apply_selection(self):
        """Copy the tick boxes back onto the plan."""
        if self.read_only:
            return self.plan
        for item, change in self._check_items(self.changes):
            change.selected = item.checkState() == Qt.CheckState.Checked
        return self.plan

    def accept(self):
        self.apply_selection()
        QDialog.accept(self)


META_COLUMNS = ('', 'Book', 'Field', 'From', 'To')
M_CHECK, M_TITLE, M_FIELD, M_OLD, M_NEW = range(5)

#: Device column -> what to call it in the list.
FIELD_LABELS_DEVICE = {
    'title': 'Title',
    'sort_title': 'Title sort',
    'author': 'Author',
    'firstauthor': 'Author sort',
    'first_author_letter': 'Author index letter',
    'series': 'Series',
    'numinseries': 'Series number',
}


class MetadataReviewDialog(CheckTableDialog):
    """Review the metadata push in a table you can read and resize.

    This used to be calibre's question dialog with the whole preview
    crammed into its details box: fixed size, no wrapping, and all or
    nothing. Same shape as the sync review now, including per-row choice.

    A value computed from another one (the author index letter, the title
    sort) has no row of its own when its source is changing too: it goes
    wherever the source's row goes. Ticking one half of such a pair would
    leave the device row contradicting itself.
    """

    def __init__(self, parent, changes, title='Update device metadata'):
        QDialog.__init__(self, parent)
        self.changes = sorted(changes,
                              key=lambda c: (c.display_title or '').casefold())
        self.rows = []
        for change in self.changes:
            for column in sorted(change.columns):
                if DERIVED_FROM.get(column) in change.columns:
                    continue
                self.rows.append((change, column))

        self.setWindowTitle(title)
        layout = QVBoxLayout(self)

        heading = QLabel('%d book(s) and %d value(s) would change on the '
                         'device.' % (len(self.changes), len(self.rows)))
        heading.setWordWrap(True)
        layout.addWidget(heading)

        note = QLabel('Only the device database is changed; the book files '
                      'are left alone. A backup is taken first.')
        note.setStyleSheet('color: palette(mid);')
        note.setWordWrap(True)
        layout.addWidget(note)

        self.table = self._make_table(len(self.rows), META_COLUMNS)
        self._fill()
        self._finish_table(self.table, (M_TITLE, M_OLD, M_NEW))
        layout.addWidget(self.table)

        layout.addLayout(self._selection_buttons((
            ('Select &all', self.select_all),
            ('Select &none', self.select_none))))
        layout.addWidget(self._ok_cancel('&Write to device'))
        self.resize(QSize(1000, 600))

    def _fill(self):
        for row, (change, column) in enumerate(self.rows):
            self.table.setItem(row, M_CHECK, self._check_item(
                row, checked=change.trusted))
            title = QTableWidgetItem(change.display_title)
            if not change.trusted:
                title.setToolTip(
                    'Matched to the device only by %s, so this is unticked '
                    'by default.' % change.match)
            self.table.setItem(row, M_TITLE, title)
            self.table.setItem(row, M_FIELD, QTableWidgetItem(
                FIELD_LABELS_DEVICE.get(column, column)))
            self.table.setItem(row, M_OLD, QTableWidgetItem(
                format_value(change.old.get(column))))
            self.table.setItem(row, M_NEW, QTableWidgetItem(
                format_value(change.columns.get(column))))

    @staticmethod
    def _followers(change, column):
        """Derived columns that travel with *column* in this change."""
        return sorted(name for name, source in DERIVED_FROM.items()
                      if source == column and name in change.columns)

    def select_all(self):
        self._tick(self.rows, lambda row: True)

    def select_none(self):
        self._tick(self.rows, lambda row: False)

    def selected_changes(self):
        """The changes, rebuilt from only the ticked rows."""
        from dataclasses import replace

        keep = {}
        for item, (change, column) in self._check_items(self.rows):
            if item.checkState() != Qt.CheckState.Checked:
                continue
            columns = keep.setdefault(id(change), (change, []))[1]
            columns.append(column)
            columns.extend(self._followers(change, column))

        out = []
        for change, columns in keep.values():
            if len(columns) == len(change.columns):
                out.append(change)
                continue
            out.append(replace(
                change,
                columns={k: v for k, v in change.columns.items()
                         if k in columns},
                old={k: v for k, v in change.old.items() if k in columns}))
        return out


class SetupWizard(QDialog):
    """Explains what the plugin does, then sets it up.

    Shown once per device. With *device* ``None`` it is the version shown
    after installing: only the columns and the button, since a backup and a
    dry run need a reader.

    With *columns_ready* every column is already there, usually because that
    first step made them, so the dialog does not talk about creating any.
    """

    def __init__(self, parent, device, on_setup_columns,
                 needs_toolbar_button=False, column_preview='',
                 columns_ready=False):
        QDialog.__init__(self, parent)
        self.device = device
        self.on_setup_columns = on_setup_columns
        self.columns_done = False
        self.needs_toolbar_button = needs_toolbar_button
        self.column_preview = column_preview
        self.columns_ready = columns_ready

        self.setWindowTitle('Set up PocketBook Utilities')
        layout = QVBoxLayout(self)

        intro = QTextBrowser()
        intro.setOpenExternalLinks(False)
        if device is None:
            heading = (
                '<h3>PocketBook Utilities is installed</h3>'
                '<p>No reader is needed for this step. When you connect your '
                'PocketBook, the plugin shows you what a first sync would '
                'change.</p>')
        else:
            heading = (
                '<h3>A PocketBook was detected</h3>'
                '<p><b>%s</b><br/>Database: %s (schema version %s)</p>'
                % (device.device_name or 'PocketBook',
                   device.db_path, device.caps.db_version))
        if columns_ready:
            create_text = 'Continue'
            about_columns = (
                '<p>The custom columns it needs are already in this library, '
                'so there is nothing to create. You can change which column '
                'holds what on the Columns tab of the plugin settings.</p>')
        else:
            create_text = ('Create columns' if device is None
                           else 'Create columns and continue')
            about_columns = (
                '<p>It needs a few custom columns to put that information '
                'in. <b>%s</b> makes all of them in one go, and reuses any '
                'it created before. Your own columns are left alone.</p>'
                % create_text)
        intro.setHtml(
            heading +
            '<p>This plugin can keep your reading status, reading position, '
            'progress, favourites and collections in step between the reader '
            'and calibre.</p>' + about_columns)
        intro.setMaximumHeight(200)
        layout.addWidget(intro)

        if column_preview and not columns_ready:
            preview = QPlainTextEdit(column_preview)
            preview.setReadOnly(True)
            preview.setMinimumHeight(150)
            font = QFont('Consolas')
            font.setStyleHint(QFont.StyleHint.Monospace)
            preview.setFont(font)
            layout.addWidget(preview)

        self.result_label = QLabel('')
        self.result_label.setWordWrap(True)
        layout.addWidget(self.result_label)

        self.toolbar_box = QCheckBox(
            'Add a PocketBook Utilities button to the toolbar')
        self.toolbar_box.setChecked(True)
        self.toolbar_box.setToolTip(
            'calibre\'s default toolbar contains built-in actions only, so '
            'no plugin button appears there unless one is added. Without it '
            'the plugin has no menu you can open.')
        self.toolbar_box.setVisible(needs_toolbar_button)
        layout.addWidget(self.toolbar_box)

        self.backup_box = QCheckBox(
            'Back up the device database before anything else')
        self.backup_box.setChecked(True)
        self.backup_box.setVisible(device is not None)
        layout.addWidget(self.backup_box)

        self.dry_run_box = QCheckBox(
            'Show me what would change, without writing anything')
        self.dry_run_box.setChecked(True)
        self.dry_run_box.setVisible(device is not None)
        layout.addWidget(self.dry_run_box)

        layout.addStretch(1)

        # The action lives in the button rather than in a separate control
        # above it, so nobody has to read the dialog to work out what OK
        # will do.
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create_button = buttons.addButton(
            create_text,
            QDialogButtonBox.ButtonRole.AcceptRole)
        self.skip_button = buttons.addButton(
            'Continue without creating columns',
            QDialogButtonBox.ButtonRole.AcceptRole)
        self.create_button.setDefault(True)
        self.create_button.setToolTip(
            'Uses the columns this library already has.' if columns_ready else
            'Creates every custom column the plugin needs, reusing any it '
            'already made before. Your other columns are left alone.')
        self.skip_button.setToolTip(
            'Use this if you want to map the fields onto columns yourself, '
            'on the Columns tab of the plugin settings.')
        self.create_button.clicked.connect(self._create_and_accept)
        self.skip_button.clicked.connect(self.accept)
        # Nothing to skip when the columns exist; and with no reader and no
        # button to add, skipping is just Cancel.
        self.skip_button.setVisible(
            not columns_ready
            and (device is not None or needs_toolbar_button))
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(QSize(620, 300 if columns_ready else 440))

    def _create_and_accept(self):
        text = self.on_setup_columns()
        self.columns_done = True
        self.result_label.setText(text)
        if not self.columns_ready:
            QMessageBox.information(self, 'Column setup', text)
        self.accept()

    @property
    def wants_toolbar_button(self):
        return (self.needs_toolbar_button
                and self.toolbar_box.isChecked())

    @property
    def wants_backup(self):
        return self.device is not None and self.backup_box.isChecked()

    @property
    def wants_dry_run(self):
        return self.device is not None and self.dry_run_box.isChecked()
