"""Pure planning logic. Nothing in this package touches the database or Streamlit.

Everything takes plain dataclasses in and returns plain dataclasses out, so each
rule (fixed events never move, capacity, carry-over math…) has a unit test.
"""
