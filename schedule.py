"""Opt-in, per-user macOS refresh every four hours."""

import argparse
import os
import plistlib
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import sources
import tracker as t

LABEL = "local.lego-deal-finder.refresh"
PLIST = Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")
DOMAIN = f"gui/{os.getuid()}"


def definition():
    return {
        "Label": LABEL,
        "WorkingDirectory": str(t.ROOT),
        "ProgramArguments": [sys.executable, str(t.ROOT / "schedule.py"), "run"],
        "StartInterval": 4 * t.HOUR,
        "RunAtLoad": True,
        "StandardOutPath": str(t.HOME / "refresh.log"),
        "StandardErrorPath": str(t.HOME / "errors.log"),
    }


def launch(*args, check=True):
    return subprocess.run(["/bin/launchctl", *args], check=check, capture_output=True)


def active():
    return (
        sys.platform == "darwin"
        and launch("print", DOMAIN + "/" + LABEL, check=False).returncode == 0
    )


def desktop(message):
    # Pass the notification body as data, never as AppleScript source.
    script = (
        'on run argv\n display notification (item 1 of argv) with title "LEGO Deal Finder"\nend run'
    )
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", script, "--", message],
            check=False,
            capture_output=True,
            timeout=10,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def refresh(db, only=None):
    messages = t.sync(db, only)
    if messages:
        sent = desktop(f"{len(messages)} new alert(s) · {messages[0]}")
        with db:
            t.status(db, "Desktop", "Sent to macOS" if sent else "Delivery failed · see Alerts")
    return messages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable", "disable", "run", "check"))
    action = parser.parse_args().action
    if sys.platform != "darwin":
        parser.error("This scheduler requires macOS.")
    if action == "check":
        print("Active" if active() else "Inactive")
        return
    if action == "disable":
        if active():
            launch("bootout", DOMAIN + "/" + LABEL)
        PLIST.unlink(missing_ok=True)
        return
    with closing(t.connect()) as db:
        if not t.settings(db).zip_code or not (
            sources.ready("Brick Owl")
            or sources.ready("Brickset")
            or (sources.ready("eBay") and not sources.ebay_sandbox())
        ):
            parser.error("Save a delivery ZIP and configure an approved marketplace first.")
        if action == "run":
            refresh(db)
            for src, stamp, info in db.execute("SELECT * FROM runs"):
                print(t.when(stamp), src, info)
            return
    if PLIST.exists():
        parser.error("Disable the existing schedule first.")
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open("xb") as f:
        plistlib.dump(definition(), f)
    try:
        launch("bootstrap", DOMAIN, str(PLIST))
    except subprocess.CalledProcessError as exc:
        PLIST.unlink(missing_ok=True)
        parser.error(exc.stderr.decode(errors="replace"))


if __name__ == "__main__":
    main()
