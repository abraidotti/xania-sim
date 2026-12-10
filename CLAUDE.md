# Xania Sim

Bot players on an isolated test MUD: trials (`python -m xania_sim <trial>`) and live pytest scenarios
(`scenarios/`). Cross-tool rules, including live-run safeguards, live in the workspace `CLAUDE.md` one folder up.

- **Platform-neutral.** The README, CLI help and config examples describe what Sim does, not Sandro's setup.
  Platform specifics (WSL distro, wsl.exe keep-alive) go only in the README's closing "Platform notes", and
  platform code paths sit behind detection (e.g. `server.ON_WINDOWS`) with neutral defaults.
- **Where checks go:** `scenarios/test_live_bugs.py` for known bugs (passes while the bug is there, fails once it's
  fixed and asks to be retired); `scenarios/test_live_fixed.py` for fixed bugs (regression checks). When a fix
  merges upstream, its known-bug check moves to `test_live_fixed.py`.
- **The test MUD runs the installed binary** (`install/bin/xania`), not the build directory: check it's fresh
  before trusting a run.
- `Bot.do()` presses Return at "[Hit Return to continue]" by itself; to test the pager, read the raw connection.
- Unit tests: `pytest -m "not live"`. Live scenarios need a built Xania.
