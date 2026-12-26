"""Glue between the database (planner.models) and the pure engine (planner.engine).

Pages call these functions; these functions read the DB, call the engine, and
write the results back. Every plan-changing write is recorded in action_log.
"""
