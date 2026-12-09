"""Settings migrations.

Each migration is a file `mNNNN_<what>.py` (NNNN = the schema version it migrates TO, so
m0002_* upgrades version 1 -> 2). m0002 (drop the web-player settings) and m0003 (output routing) exist; schema_version is 3.

    def migrate(data: dict, ctx) -> dict:
        '''data = the nested user overrides ("values" in data/settings.json).
        Return the new dict. Do not do I/O.'''
        # ask only when the answer matters; the installer shows the question
        unit = ctx.ask("unit", "Which unit for X?", choices=["a", "b"], default="a")
        data.setdefault("x", {})["unit"] = unit
        return data

`ctx.ask(id, prompt, choices=None, default=None)` resolves, in order: the `answers` dict given
to settings.migrate(), the interactive `ask` callable, then `default`. If none yields a value
it raises SettingsError. After all migrations the result is validated against schema.json,
the old file is copied to data/backups/settings.json.bak-v<N>-<timestamp>, and the new file is
written atomically. The loader lives in src/amber/settings.py (this directory is not a package
on sys.path; the files are loaded by path).
"""
