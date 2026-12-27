## What changes, and why

A small example (schema, query, and what the gate said before) helps most.

## Checks

- [ ] `python -m unittest discover -s tests`
- [ ] `python scripts/check_spdx.py`, `ruff check .` and `vulture`
- [ ] Only if you changed a `.lean` file: `lake build` and `lake env lean SqlScorecard/AxiomsCheck.lean`

CI runs all of this again. If something fails and you do not see why, open the pull request anyway and ask.

If you want to follow upcoming issues and releases, feel free to star or watch the repo.
