"""Build and apply a sync plan.

The engine never writes anything by itself: :func:`build_plan` produces a
list of proposed changes that the review dialog shows and the user filters,
and only then do :func:`apply_to_calibre` / :func:`apply_to_device` run.

Direction is decided by a three-way merge. Knowing the value each side had at
the last successful sync tells us *which* side moved, so:

* nothing moved            -> no change is proposed at all
* one side moved           -> that value is copied to the other
* both moved               -> combine independent additions or require review

That first case is what keeps an idle run silent and stops the library's
``last_modified`` churning.
"""

import time
from dataclasses import dataclass, field as dc_field
from enum import Enum
from typing import Any, Dict, FrozenSet, List, Optional

from ..common.compat import debug
from .fields import (FIELDS, BY_KEY, FieldSpec, available_fields, canon_datetime)
from .model import BookLink, DeviceState, ProposedChange, Side, SyncPlan
from .state import UNKNOWN

#: Seconds of clock drift tolerated before calling one side newer.
DEFAULT_SKEW = 90

SKIP = 'skip'


class Mode(Enum):
    MERGE = 'merge'
    FORCE_SEND = 'force_send'
    FORCE_LOAD = 'force_load'


@dataclass
class SyncInputs:
    links: List[BookLink]
    device_states: Dict[int, DeviceState]
    calibre_values: Dict[int, Dict[str, Any]]
    calibre_modified: Dict[int, Any] = dc_field(default_factory=dict)
    device_collections: Dict[int, FrozenSet[str]] = dc_field(default_factory=dict)
    calibre_collections: Dict[int, FrozenSet[str]] = dc_field(default_factory=dict)
    prior: Dict[Any, Any] = dc_field(default_factory=dict)
    unmatched_calibre: List[int] = dc_field(default_factory=list)
    device_only: List[Any] = dc_field(default_factory=list)
    collection_errors: Dict[int, str] = dc_field(default_factory=dict)

    def device_state(self, link):
        found = self.device_states.get(link.device_book_id)
        if found is not None:
            return found
        return DeviceState(book_id=link.device_book_id, exists=False)


def _describe_ts(timestamp):
    if not timestamp:
        return 'no date'
    return time.strftime('%Y-%m-%d %H:%M', time.localtime(int(timestamp)))


def decide(spec, dev_c, cal_c, prior_dev, prior_cal, dev_ts, cal_ts,
           mode=Mode.MERGE, skew=DEFAULT_SKEW, allow_clear=False):
    """Which side to write, or ``(SKIP, reason)``, or ``None`` for no change.

    Whatever route the decision takes, a side is never written an empty
    value over a filled one unless *allow_clear* says so. That guard used to
    sit only on the forced paths, so an ordinary merge would happily carry a
    cleared calibre column onto the device and wipe a reading position --
    exactly what the option exists to prevent.
    """
    outcome = _direction(spec, dev_c, cal_c, prior_dev, prior_cal,
                         dev_ts, cal_ts, mode, skew)
    if outcome is None or outcome[0] is SKIP:
        return outcome

    side = outcome[0]
    source = cal_c if side is Side.DEVICE else dev_c
    if source is None and not allow_clear:
        return SKIP, ('would clear the value on the %s; turn on "let an '
                      'empty value overwrite a filled one" if that is what '
                      'you want' % side.label)
    return outcome


def _direction(spec, dev_c, cal_c, prior_dev, prior_cal, dev_ts, cal_ts,
               mode, skew):
    """Which side the values alone point at, before the clearing guard."""
    if dev_c == cal_c:
        return None

    if mode is Mode.FORCE_SEND:
        return Side.DEVICE, 'forced send to device'
    if mode is Mode.FORCE_LOAD:
        return Side.CALIBRE, 'forced load from device'

    dev_changed = (prior_dev is UNKNOWN
                   or spec.canonical(prior_dev) != dev_c)
    cal_changed = (prior_cal is UNKNOWN
                   or spec.canonical(prior_cal) != cal_c)

    if dev_changed and not cal_changed:
        return Side.CALIBRE, 'changed on the device'
    if cal_changed and not dev_changed:
        return Side.DEVICE, 'changed in calibre'
    if not dev_changed and not cal_changed:
        # Different, but exactly as different as when we last looked: a
        # disagreement the last sync left on purpose (a collection kept on
        # the device because nothing is ever removed, the device's own
        # casing of a name). Raising it again every run would be noise, and
        # "fixing" it would undo what the user chose.
        return None

    # Either both moved, or we have never synced this field before.
    if dev_c is None:
        return Side.DEVICE, 'only calibre has a value'
    if cal_c is None:
        return Side.CALIBRE, 'only the device has a value'

    if dev_ts and cal_ts:
        if dev_ts > cal_ts + skew:
            return Side.CALIBRE, ('device is newer (%s vs %s)'
                                  % (_describe_ts(dev_ts), _describe_ts(cal_ts)))
        if cal_ts > dev_ts + skew:
            return Side.DEVICE, ('calibre is newer (%s vs %s)'
                                 % (_describe_ts(cal_ts), _describe_ts(dev_ts)))
        return SKIP, 'both sides changed at about the same time'
    if dev_ts:
        return Side.CALIBRE, 'the device has a date, calibre does not'
    if cal_ts:
        return Side.DEVICE, 'calibre has a date, the device does not'
    return SKIP, 'both sides changed and neither has a date'


def _competing_changes(spec, dev, cal, prior_dev, prior_cal):
    if prior_dev is UNKNOWN or prior_cal is UNKNOWN:
        return dev is not None and cal is not None
    return spec.canonical(prior_dev) != dev and spec.canonical(prior_cal) != cal


def _combined_additions(spec, dev, cal, prior_dev, prior_cal):
    """Combine additions only when both sides started from the same set."""
    if prior_dev is UNKNOWN or prior_cal is UNKNOWN or not dev or not cal:
        return None
    base = spec.canonical(prior_dev) or frozenset()
    if base != (spec.canonical(prior_cal) or frozenset()):
        return None
    if not (base <= dev and base <= cal):
        return None
    combined = dev | cal
    # calibre and the reader may collapse names differing only in case.
    if len({name.casefold() for name in combined}) != len(combined):
        return None
    return combined


def _propose(plan, link, spec, side, old, new, reason, trusted, review):
    to_library = side is Side.CALIBRE
    target = plan.calibre_changes if to_library else plan.device_changes
    target.append(ProposedChange(
        link=link, field=spec.key, direction=side, old=old,
        new=spec.to_calibre(new) if to_library else spec.to_device(new),
        reason=reason, selected=trusted and not review, requires_review=review,
        check_timestamps=review,
        display_old=spec.to_calibre(spec.canonical(old)),
        display_new=spec.to_calibre(new)))


def build_plan(inputs, caps, enabled_fields=None, mode=Mode.MERGE,
               skew=DEFAULT_SKEW, allow_clear=False, trust_floor=None,
               calibre_read_only=None):
    """Compare every linked book field by field.

    *calibre_read_only* maps a field key to why its calibre side cannot be
    written (collections built from tags or a template have no column to
    put a device change in). Such a change is listed as skipped, with that
    reason, rather than written somewhere the next sync will not look.
    """
    calibre_read_only = calibre_read_only or {}
    plan = SyncPlan()
    plan.unmatched_calibre = list(inputs.unmatched_calibre)
    plan.device_only = list(inputs.device_only)

    specs = available_fields(caps, enabled_fields)
    enabled_keys = {s.key for s in specs}
    for spec in FIELDS:
        if spec.key not in enabled_keys:
            reason = ('not enabled' if spec.available(caps)
                      else 'not supported by this device database')
            plan.skipped.append((spec.label, reason))

    counts = {'compared': 0, 'conflicts': 0, 'unchanged': 0}

    for link in inputs.links:
        state = inputs.device_state(link)
        values = inputs.calibre_values.get(link.calibre_id, {})
        cal_ts = _canon_modified(inputs.calibre_modified.get(link.calibre_id))

        for spec in specs:
            if spec.key == 'collections' and link.calibre_id in inputs.collection_errors:
                plan.errors.append((link.title or str(link.calibre_id),
                                    inputs.collection_errors[link.calibre_id]))
                continue
            if spec.key == 'collections':
                raw_device = inputs.device_collections.get(link.device_book_id)
                raw_calibre = inputs.calibre_collections.get(link.calibre_id)
            else:
                raw_device = spec.read_device(state)
                raw_calibre = values.get(spec.key)

            dev_c = spec.canonical(raw_device)
            cal_c = spec.canonical(raw_calibre)
            prior_dev, prior_cal = inputs.prior.get(
                (link.calibre_id, spec.key), (UNKNOWN, UNKNOWN))
            dev_ts = spec.device_timestamp(state)

            counts['compared'] += 1
            outcome = decide(spec, dev_c, cal_c, prior_dev, prior_cal,
                             dev_ts, cal_ts, mode=mode, skew=skew,
                             allow_clear=allow_clear)
            if outcome is None:
                counts['unchanged'] += 1
                continue

            side, reason = outcome
            label = '%s - %s' % (link.title or link.calibre_id, spec.label)
            trusted = trust_floor is None or link.confidence >= trust_floor
            conflict = mode is Mode.MERGE and _competing_changes(
                spec, dev_c, cal_c, prior_dev, prior_cal)
            if conflict:
                counts['conflicts'] += 1
                if spec.key == 'collections' and spec.key not in calibre_read_only:
                    combined = _combined_additions(
                        spec, dev_c, cal_c, prior_dev, prior_cal)
                    if combined is not None:
                        for destination, current in ((Side.CALIBRE, cal_c),
                                                     (Side.DEVICE, dev_c)):
                            if current != combined:
                                _propose(plan, link, spec, destination, current, combined,
                                         'keep additions from both sides', trusted, False)
                        continue

            blocked_write = False
            if side is Side.DEVICE and not spec.syncs_to_device:
                side, reason = SKIP, 'this field is only ever read from the device'
            elif side is Side.DEVICE and spec.device_ts_column and not caps.has(
                    'books_settings', spec.device_ts_column):
                blocked_write = True
                side, reason = SKIP, 'reader lacks %s' % spec.device_ts_column
            elif side is Side.CALIBRE and spec.key in calibre_read_only:
                side, reason = SKIP, calibre_read_only[spec.key]
            if side is SKIP:
                plan.skipped.append((label, reason))
                if (blocked_write or conflict or
                        (mode is Mode.MERGE and spec.syncs_to_device
                         and spec.key not in calibre_read_only)):
                    plan.unresolved.append((
                        label, '%s. Reader %r, calibre %r' % (
                            reason, spec.to_calibre(dev_c), spec.to_calibre(cal_c))))
                continue

            # last_modified covers the entire book, including fields this
            # plugin just imported. It can suggest a direction, never prove it.
            if conflict:
                reason = 'Review both values. ' + reason
            old, new = ((raw_calibre, dev_c) if side is Side.CALIBRE
                        else (raw_device, cal_c))
            _propose(plan, link, spec, side, old, new, reason, trusted, conflict)

    plan.stats = counts
    debug('plan: %s' % plan.summary())
    return plan


def _canon_modified(value):
    return canon_datetime(value)


# --------------------------------------------------------------------------
# Applying
# --------------------------------------------------------------------------

def calibre_updates(plan, column_for):
    """``{lookup_name: {calibre_id: value}}`` for ``new_api.set_field``."""
    updates = {}
    for change in plan.selected(Side.CALIBRE):
        column = column_for(change.field)
        if not column:
            continue
        updates.setdefault(column, {})[change.link.calibre_id] = change.new
    return updates


def device_settings_rows(plan, profile_id, timestamp=None):
    """Group the device-bound changes into upsertable rows.

    Returns ``{(column, ...): [(values..., book_id, profile_id), ...]}`` ready
    for ``executemany``; each group shares one statement.
    """

    timestamp = int(timestamp if timestamp is not None else time.time())

    per_book = {}
    for change in plan.selected(Side.DEVICE):
        spec = BY_KEY[change.field]
        if not spec.device_column:
            continue
        slot = per_book.setdefault(change.link.device_book_id, {})
        slot[spec.device_column] = change.new
        if spec.device_ts_column:
            slot[spec.device_ts_column] = timestamp

    groups = {}
    for book_id, columns in per_book.items():
        key = tuple(sorted(columns))
        groups.setdefault(key, []).append(
            tuple(columns[name] for name in key) + (book_id, profile_id))
    return groups


def upsert_statement(columns):
    """INSERT ... ON CONFLICT upsert for ``books_settings``.

    Column names come from the field registry, never from data.
    """
    names = list(columns) + ['bookid', 'profileid']
    placeholders = ', '.join('?' * len(names))
    assignments = ', '.join('%s = excluded.%s' % (c, c) for c in columns)
    return (
        'INSERT INTO books_settings (%s) VALUES (%s) '
        'ON CONFLICT(bookid, profileid) DO UPDATE SET %s'
        % (', '.join(names), placeholders, assignments)
    )


def _write_without_profiles(conn, columns, rows):
    """Update-or-insert for a ``books_settings`` with no ``profileid``.

    The upsert names ``(bookid, profileid)`` as its conflict target, which
    such a table cannot have, and nothing says ``bookid`` alone is unique
    there. So: update what is there, and insert only when nothing was.
    """
    assignments = ', '.join('%s = ?' % c for c in columns)
    update = 'UPDATE books_settings SET %s WHERE bookid = ?' % assignments
    insert = ('INSERT INTO books_settings (%s) VALUES (%s)'
              % (', '.join(list(columns) + ['bookid']),
                 ', '.join('?' * (len(columns) + 1))))
    for row in rows:
        values = row[:-1]                # drop the profile id
        if conn.execute(update, values).rowcount == 0:
            conn.execute(insert, values)


def apply_to_device(conn, plan, profile_id, timestamp=None,
                    has_profiles=True):
    """Write the selected device-bound changes. Caller owns the transaction."""
    groups = device_settings_rows(plan, profile_id, timestamp)
    written = 0
    for columns, rows in groups.items():
        if has_profiles:
            conn.executemany(upsert_statement(columns), rows)
        else:
            _write_without_profiles(conn, columns, rows)
        written += len(rows)
    debug('wrote %d books_settings row(s) in %d statement group(s)'
          % (written, len(groups)))
    return written


def touched_device_ids(plan):
    return sorted({c.link.device_book_id for c in plan.selected(Side.DEVICE)})


def record_entries(plan, inputs, caps, enabled_fields=None):
    """What to remember after a successful apply.

    Each side is recorded as it stands once the plan has been applied, so
    the next run sees "nothing moved" and proposes nothing. For a change
    written to the device that is what the device holds now, which need not
    be calibre's value to the letter: with removal switched off it keeps
    collections calibre no longer lists. Recording calibre's value for both
    would make those look like a fresh change on the device next time and
    carry them straight back into calibre. *inputs* must therefore hold the
    device state as re-read after the write.
    """
    specs = available_fields(caps, enabled_fields)
    # A two-way shelf union can be accepted in only one direction. Do
    # not turn the declined half into an intentionally different baseline.
    applied = {(c.link.calibre_id, c.field) for c in plan.all_changes if c.selected}
    applied.difference_update((c.link.calibre_id, c.field)
                              for c in plan.all_changes if not c.selected)

    entries = []
    for link in inputs.links:
        state = inputs.device_state(link)
        values = inputs.calibre_values.get(link.calibre_id, {})
        for spec in specs:
            if spec.key == 'collections' and link.calibre_id in inputs.collection_errors:
                continue
            if spec.key == 'collections':
                raw_device = inputs.device_collections.get(link.device_book_id)
                raw_calibre = inputs.calibre_collections.get(link.calibre_id)
            else:
                raw_device = spec.read_device(state)
                raw_calibre = values.get(spec.key)
            dev_c = spec.canonical(raw_device)
            cal_c = spec.canonical(raw_calibre)

            if (link.calibre_id, spec.key) in applied:
                entries.append((link.calibre_id, spec.key, dev_c, cal_c))
            elif dev_c == cal_c:
                prior_dev, prior_cal = inputs.prior.get(
                    (link.calibre_id, spec.key), (UNKNOWN, UNKNOWN))
                if (prior_dev is UNKNOWN or prior_cal is UNKNOWN
                        or spec.canonical(prior_dev) != dev_c
                        or spec.canonical(prior_cal) != cal_c):
                    entries.append((link.calibre_id, spec.key, dev_c, dev_c))
            # Otherwise: not applied and still different. Do not claim
            # agreement, or the next run would treat it as "nothing moved".
    return entries
