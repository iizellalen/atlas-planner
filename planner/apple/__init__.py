"""Everything that only works on a Mac lives here, and nowhere else.

- launchd.py  : install the web app + 5-minute background job as LaunchAgents
- (Phase 2)   : EventKit writes to Apple Reminders / Calendar, with dry-run,
                action_log and undo.

The rest of the app never imports this package, so it can run on a Linux server.
"""
