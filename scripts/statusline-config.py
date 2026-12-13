#!/usr/bin/python3
"""Install or remove the Usage Guard statusLine wrapper in Claude Code settings.

  statusline-config.py install   SETTINGS INSTALLED_SCRIPT STATE
  statusline-config.py uninstall SETTINGS STATE

install: the user's existing statusLine object is saved verbatim to STATE, then
settings get the same object with only `command` pointed at the wrapper, so
padding and any other options survive. Re-running keeps the saved original.
uninstall: puts the saved object back (or removes statusLine if there was none).
A statusLine the user changed to something else after install is left alone.
Settings are written atomically (temp file + rename), through symlinks.
"""
import json
import os
import shlex
import sys
import tempfile

MARK = "statusline-snapshot.py"


def is_ours(sl):
    return isinstance(sl, dict) and MARK in str(sl.get("command", ""))


def write_atomic(path, obj):
    path = os.path.realpath(path)  # keep a symlinked settings.json a symlink
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=2)
            f.write("\n")
        try:
            os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_settings(path):
    if not os.path.exists(path):
        return {}
    with open(path) as f:
        s = json.load(f)
    if not isinstance(s, dict):
        raise ValueError("settings is not a JSON object")
    return s


def install(settings, script, state):
    s = load_settings(settings)
    cur = s.get("statusLine")
    if not is_ours(cur):
        write_atomic(state, {"version": 1, "had_statusline": "statusLine" in s, "statusLine": cur})
    new = dict(cur) if isinstance(cur, dict) else {}
    new["type"] = "command"
    new["command"] = "/usr/bin/python3 " + shlex.quote(script)
    if s.get("statusLine") != new:
        s["statusLine"] = new
        write_atomic(settings, s)
    print("statusline -> " + settings)


def uninstall(settings, state):
    try:
        s = load_settings(settings)
    except OSError:
        s = None
    st = None
    try:
        with open(state) as f:
            st = json.load(f)
    except (OSError, ValueError):
        pass
    if s is not None and is_ours(s.get("statusLine")):
        if isinstance(st, dict) and st.get("had_statusline"):
            s["statusLine"] = st.get("statusLine")
        else:
            s.pop("statusLine", None)
            if not isinstance(st, dict):
                print("warning: no saved statusLine found; removed ours", file=sys.stderr)
        write_atomic(settings, s)
        print("statusline restored")
    for p in (state,):
        try:
            os.unlink(p)
        except OSError:
            pass


def main(argv):
    try:
        if argv[1] == "install" and len(argv) == 5:
            install(*argv[2:])
        elif argv[1] == "uninstall" and len(argv) == 4:
            uninstall(*argv[2:])
        else:
            raise IndexError
    except IndexError:
        print(__doc__, file=sys.stderr)
        return 2
    except (OSError, ValueError) as e:
        print("statusline-config: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
