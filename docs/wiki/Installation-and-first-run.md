# Installation and first run

## Requirements

* calibre 5.35 or newer. The one-click column setup uses an API that was
  added in 5.35; older calibre versions cannot create the columns for you.
* A PocketBook that keeps its library in `system/explorer-3/explorer-3.db`.
  Developed against an InkPad 3 Color on schema version 39. See
  [Troubleshooting](Troubleshooting) if yours is different.
* The reader connected in **USB storage mode**, so it appears as a drive.

Nothing else is needed. The plugin uses the SQLite that ships inside calibre.

## Installing

Download `PocketBook Utilities v<version>.zip` from the
[releases page](https://github.com/Mattie112/PocketBookUtilities/releases),
then in calibre:

**Preferences → Plugins → Load plugin from file →** pick the zip → restart
calibre when asked.

From the command line it is:

    calibre-customize -a "PocketBook Utilities v0.0.5.zip"

## The toolbar button

calibre's default toolbar layout is a fixed list of built-in actions, so no
plugin ever appears there on its own. Loading a plugin through the GUI offers
to add a button; `calibre-customize -a` does not, and resetting the toolbars
to their defaults removes it again.

If the button is missing, the first-run setup dialog below offers to add it and
rebuilds the toolbars straight away. You can also place it yourself at any time
under **Preferences → Toolbars & menus**.

If you put the button somewhere else, such as the optional toolbar or a menu,
the plugin sees it there and does not offer another one.

## First run

Setup comes in two steps, so the columns are ready before you connect a reader.

### After installing

The first time calibre starts with the plugin, a setup dialog offers to create
the custom columns and, if it is missing, to add the toolbar button. No reader
is needed.

![The setup dialog after installing](https://raw.githubusercontent.com/Mattie112/PocketBookUtilities/main/docs/screenshots/first-start.png)

It opens by itself only once, even if you cancel it. To get it back, use **Run
setup again** in the plugin's menu. It is skipped if the library is already set
up for a reader.

Creating columns needs a calibre restart to take effect, and the plugin says
so. Until you restart, the columns exist but calibre has not loaded them.

### When you connect a reader

The first time a reader is connected, a second dialog appears. It shows the
device it found, the database path and the schema version. If the columns were
made in the first step, it says so and you only have to press **Continue**.
Otherwise it previews the columns it wants to create.

![The first-run setup dialog](https://raw.githubusercontent.com/Mattie112/PocketBookUtilities/main/docs/screenshots/wizard.png)

Three checkboxes:

| | Default |
|---|---|
| Add a PocketBook Utilities button to the toolbar | on, shown only if the button is missing |
| Back up the device database before anything else | on |
| Show me what would change, without writing anything | on |

and, when there are columns to create, three buttons:

* **Create columns and continue** — makes the custom columns, then runs the
  dry run. This is the normal choice.
* **Continue without creating columns** — for when you want to map the fields
  to columns you already have, on the Columns tab of the settings.
* **Cancel** — nothing happens, and the dialog comes back the next time you
  connect the reader.

## After setup

The dry run opens the review dialog read-only, so you can see what a first
sync would do before it does anything. Nothing is written from that dialog.

Settings are stored **per device, per library**, keyed on the storage id in
the reader's `driveinfo.calibre`. Two readers sharing one library keep their
own column mappings and their own sync history. The same reader used with two
libraries likewise.
