"""Sync with a reminders/calendar store (Apple via EventKit on the Mac, a fake one in tests/demo).

base.py   the Store interface        plan.py   what to write (pure)
fake.py   in-memory store            runner.py read + write + undo + inbox
"""
