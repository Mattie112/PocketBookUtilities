"""Configuration storage.

Two layers:

* ``PREFS`` -- a plugin-wide ``JSONConfig`` for things that are true of the
  installation (debug logging, backup retention).
* per-library settings in the library's own database, namespaced, holding one
  entry per device serial. Column mappings belong to a library, not to the
  plugin, because the same reader may be used with more than one library.

Every read goes through :func:`device_settings`, which fills in defaults, so
callers never have to cope with a half-populated dictionary.
"""

import copy

from .common.compat import debug

NAMESPACE = 'pocketbook_utilities'
SETTINGS_KEY = 'settings'
SCHEMA_VERSION = 1

#: Plugin-wide defaults.
PLUGIN_DEFAULTS = {
    'debug': False,
    'backup_keep': 10,
    #: Setup has opened by itself once. It never does so again without a
    #: reader, whatever the user answered.
    'setup_offered': False,
    'schema': SCHEMA_VERSION,
}

#: Per-device defaults, stored inside a library.
DEVICE_DEFAULTS = {
    # field key -> calibre lookup name, filled in by the setup step
    'columns': {},
    # which fields take part in a sync
    'enabled_fields': ['read', 'read_date', 'last_read', 'favourite',
                       'progress', 'position', 'collections'],
    'collections_source': 'column',     # column | tags | series | template
    'collections_template': '',
    'collections_remove_missing': True,
    'skew_seconds': 90,
    'allow_clear': False,
    'always_review': True,
    #: What happens when the reader is plugged in. See ON_CONNECT_CHOICES.
    'on_connect': 'off',
    'trust_floor': 2,                   # MatchConfidence.BASENAME
    'eject_after_write': False,
    'configured': False,
    'schema_fingerprint': '',
    'last_sync': 0,
    # metadata push
    'push_title': False,
    'push_author': True,
    'push_series': True,
    'push_missing_authors_only': False,
}


# --------------------------------------------------------------------------
# What to do when the reader is connected
# --------------------------------------------------------------------------

#: Off, then increasing trust. Each label says exactly what happens, because
#: "don't show a popup" described a consequence rather than the choice: the
#: thing wanted is not to approve the safe direction by hand every time.
ON_CONNECT_OFF = 'off'
ON_CONNECT_ASK = 'ask'
ON_CONNECT_AUTO_LOAD = 'auto_load'
ON_CONNECT_AUTO_BOTH = 'auto_both'

ON_CONNECT_CHOICES = (
    (ON_CONNECT_OFF,
     'Do not sync automatically'),
    (ON_CONNECT_ASK,
     'Sync automatically, ask before applying anything'),
    (ON_CONNECT_AUTO_LOAD,
     'Sync automatically, apply reader → calibre without asking, '
     'ask about the rest'),
    (ON_CONNECT_AUTO_BOTH,
     'Sync automatically, apply everything without asking'),
)

#: Modes that do anything at all on connect.
ON_CONNECT_ACTIVE = frozenset({ON_CONNECT_ASK, ON_CONNECT_AUTO_LOAD,
                               ON_CONNECT_AUTO_BOTH})


def on_connect_mode(settings):
    """The stored choice, falling back to off for anything unrecognised."""
    value = settings.get('on_connect', ON_CONNECT_OFF)
    known = {key for key, _label in ON_CONNECT_CHOICES}
    return value if value in known else ON_CONNECT_OFF


def applies_without_asking(mode, side_is_device):
    """Whether *mode* writes that side without showing the review first."""
    if mode == ON_CONNECT_AUTO_BOTH:
        return True
    if mode == ON_CONNECT_AUTO_LOAD:
        return not side_is_device
    return False


def plugin_prefs():
    """The plugin-wide JSONConfig, created on first use."""
    from calibre.utils.config import JSONConfig
    prefs = JSONConfig('plugins/PocketBook Utilities')
    for key, value in PLUGIN_DEFAULTS.items():
        prefs.defaults[key] = value
    return prefs


def config_dir():
    """Where we keep the state database and the device backups."""
    import os
    from calibre.constants import config_dir as calibre_config_dir
    path = os.path.join(calibre_config_dir, 'plugins', 'pocketbook_utilities')
    os.makedirs(path, exist_ok=True)
    return path


def state_db_path():
    import os
    return os.path.join(config_dir(), 'state.db')


def backup_dir(serial):
    import os
    path = os.path.join(config_dir(), 'backups', _safe(serial))
    os.makedirs(path, exist_ok=True)
    return path


def _safe(text):
    keep = '-_.'
    return ''.join(c if (c.isalnum() or c in keep) else '_'
                   for c in str(text))[:64] or 'device'


# --------------------------------------------------------------------------
# Per-library settings
# --------------------------------------------------------------------------

def _raw_settings(library_db):
    stored = library_db.prefs.get_namespaced(NAMESPACE, SETTINGS_KEY, None)
    if not stored:
        return {'schema': SCHEMA_VERSION, 'devices': {}}
    return migrate(copy.deepcopy(stored))


def migrate(settings):
    """Bring stored settings up to the current schema."""
    version = settings.get('schema', 0)
    if version > SCHEMA_VERSION:
        debug('settings schema %s is newer than this plugin understands (%s)'
              % (version, SCHEMA_VERSION))
        return settings
    # No migrations yet; future versions chain here.
    settings['schema'] = SCHEMA_VERSION
    settings.setdefault('devices', {})
    return settings


def _write(library_db, settings):
    library_db.prefs.set_namespaced(NAMESPACE, SETTINGS_KEY, settings)


def device_settings(library_db, serial):
    """Settings for one device in one library, with defaults filled in."""
    settings = _raw_settings(library_db)
    stored = settings['devices'].get(str(serial), {})
    merged = copy.deepcopy(DEVICE_DEFAULTS)
    merged.update(stored)
    return merged


def save_device_settings(library_db, serial, values):
    settings = _raw_settings(library_db)
    current = settings['devices'].setdefault(str(serial), {})
    current.update(values)
    # Remembered so the settings dialog shows this device's values when it
    # is opened with no reader attached.
    settings['last_serial'] = str(serial)
    _write(library_db, settings)
    debug('saved settings for device %s' % serial)
    return current


def known_devices(library_db):
    return sorted(_raw_settings(library_db)['devices'])


def resolve_serial(library_db, device=None):
    """Whose settings to show and save, or ``None`` if there is nobody's.

    Settings are per device, which is right when more than one reader is
    used with a library. But the settings dialog opens with no reader
    attached, and before detection finishes at startup, and falling back to
    the defaults there made every column mapping look unset and quietly
    dropped anything the user changed.
    """
    if device is not None:
        return device.serial
    settings = _raw_settings(library_db)
    devices = settings.get('devices') or {}
    last = settings.get('last_serial')
    if last and last in devices:
        return last
    if len(devices) == 1:
        return next(iter(devices))
    return None


def settings_for(library_db, device=None):
    """Per-device settings with defaults filled in, device or not."""
    serial = resolve_serial(library_db, device)
    if serial is None:
        return dict(DEVICE_DEFAULTS)
    return device_settings(library_db, serial)


def library_key(library_db):
    """A stable identifier for the library, used by the state store."""
    try:
        return str(library_db.new_api.library_id)
    except Exception as err:
        debug('could not read library id: %s' % err)
        return str(getattr(library_db, 'library_path', 'unknown'))


# --------------------------------------------------------------------------
# Helpers the sync layer needs
# --------------------------------------------------------------------------

def column_for_field(settings, field):
    return settings.get('columns', {}).get(field)


def mapped_fields(settings):
    """Fields that are both enabled and have somewhere to come from.

    For every field that is a column, except collections when the names are
    taken from tags, the series or a template: those need no column at all.
    """
    columns = settings.get('columns', {})
    enabled = set(settings.get('enabled_fields', ()))
    return {key for key in enabled
            if columns.get(key)
            or (key == 'collections' and not collections_in_column(settings))}


def collections_in_column(settings):
    """Are collection names kept in the mapped column (the default)?

    Only then can a change made on the reader be written back to calibre.
    Tags, the series and a template are read, never written: the plugin
    will not edit a book's tags to mirror a shelf.
    """
    return settings.get('collections_source', 'column') == 'column'


def missing_columns(settings, caps):
    """Enabled fields the device supports but which have no column yet."""
    from .columns import BY_FIELD
    from .sync.fields import BY_KEY

    columns = settings.get('columns', {})
    out = []
    for key in settings.get('enabled_fields', ()):
        spec = BY_KEY.get(key)
        if spec is None or not spec.available(caps):
            continue
        if not columns.get(key) and key in BY_FIELD:
            out.append(key)
    return out
