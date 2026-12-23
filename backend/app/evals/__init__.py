"""Evaluations of any agent: cases people write, run on the real engine (either runtime)
without anything leaving the platform, and graded in plain words.

    session.py  what makes a run an evaluation: bound to the task that runs it, it decides
                every action's answer, records or replays the model and the data read, and
                keeps to the spending limit
    grade.py    the checks a case can make, and what each found
    runner.py   runs a batch of cases on one or two variants of an agent
    bundle.py   a case with its agent and recording as one file, replayed by CI

The development gate over the lighthouse agents (backend/evals/, `pytest -m evals`) is
separate and unchanged; bundles run beside it.
"""
