# CLAUDE.md

MsgFlock is a self-hosted notification gateway, a fork of mailrise.
It takes in email (SMTP) and Apprise API calls, routes them to
recipients and sends them on through Apprise. The core is in
`src/msgflock`; the optional web interface is in `src/msgflock_web`
(installed with the `web` extra).

## Workflow
- Trunk-based: branch from `main`, open a PR into `main`, and never
  push to `main` directly. There is no `develop` branch.
- The owner reviews and merges every PR.
- Image tags: PRs build `:pr-N` (dev), `main` builds `:main` and
  `:sha-<commit>` (staging), and `vX.Y.Z` tags build the release
  images and `:latest` (prod). See `docs/environments.rst`.

## Code style
- All Python follows PEP 8: 79-character code lines, 72 for
  comments and docstrings.
- Write PEP 257 docstrings for public code and comment where it helps
  a reader. Don't comment obvious lines.
- Set up with `pip install -e '.[testing,web]'`. Before pushing, run
  `ruff format .`, then `ruff check .`, `mypy src tests` and
  `pytest`. CI fails on any of them.

## Design rules
- The web UI runs in the same process and container as the SMTP
  server (`msgflock --web` or `MSGFLOCK_WEB=1`). Never split it into
  a separate service. `msgflock-web` exists only for development.
- Clean break from mailrise: don't add support for old names
  (`mailrise:` keys, `MAILRISE_*` vars, the `mailrise` command). The
  existing code only warns about them.
- In the container, config lives at `/config/msgflock.conf` and data
  at `/data`. The container starts as root, gives those folders to the
  `msgflock` user (uid/gid 999, or `PUID`/`PGID`) and runs as that
  user (`docker/entrypoint.sh`).
- Every new config option needs a field in the web UI (`msgflock_web`).
- The UI must show which settings an env var overrides, and never
  show secret values.
- New UI colors are CSS variables in `src/msgflock_web/static/app.css`,
  defined for both light and dark mode.

## Docs
- Every user-facing change updates the README and the wiki.
- Write plainly, in a human voice, without marketing filler.
