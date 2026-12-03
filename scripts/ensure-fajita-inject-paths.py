#!/usr/bin/env python3
"""Give etc/inject.conf the full program paths as well as the bare names.

kern.exec_inject matches a group's words against imgp->ip_ndp->ni_cnd.cn_nameptr,
compared byte for byte and to the same length (bsd/kern/kern_exec.c). launchd
starts backboardd as "/usr/libexec/backboardd", so a bare "backboardd" in the
config matches nothing and the library is never inserted -- silently, because the
only signal is that the window server keeps its own software renderer. Both
spellings are listed so the file works whichever form the kernel is handed.
"""
import argparse
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

GROUPS = [
    ("/redwood/lib/libredwood.dylib",
     "/usr/libexec/backboardd backboardd /usr/libexec/containermanagerd containermanagerd containermanagerd_system"),
    ("/redwood/lib/libredwood-sb.dylib",
     "/System/Library/CoreServices/SpringBoard.app/SpringBoard SpringBoard"),
    ("/redwood/lib/libredwood-media.dylib", "/usr/libexec/mediaserverd mediaserverd"),
    ("/redwood/lib/libredwood-app.dylib", "Sileo"),
    ("/redwood/lib/libredwood-tweaks.dylib", "Preferences"),
]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--userland", type=Path, required=True)
    args = ap.parse_args()

    conf = args.userland / "root/etc/inject.conf"
    wanted = "\n".join(f"{lib} {names}" for lib, names in GROUPS)
    if conf.exists() and conf.read_text().strip() == wanted:
        print("inject.conf already names the programs by their full paths")
        return
    conf.parent.mkdir(parents=True, exist_ok=True)
    conf.write_text(wanted + "\n")
    print("inject.conf names the programs by their full paths")

    # build.sh regenerates the file from $INJECT, so leave the same text there
    env_file = args.userland / "inject.conf.fajita"
    env_file.write_text(wanted + "\n")


if __name__ == "__main__":
    main()
