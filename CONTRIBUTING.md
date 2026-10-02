# Contributing to PickLens

Thanks for helping. Bug reports, new shop adapters, extraction fixes and documentation are all welcome.

## Getting started

```bash
make install   # Python 3.12 with uv, browser extras
make up        # Postgres, Redis, SearXNG, API and worker in Docker
make test      # must pass without network access
make lint      # ruff and mypy --strict
```

Read [AGENTS.md](AGENTS.md) for the code rules and [docs/architecture.md](docs/architecture.md) for the
big picture. Design decisions live in [docs/adr](docs/adr).

## Adding a shop

1. Research the site with `uv run python scripts/research_site.py <url>` and note where it keeps
   structured data (JSON-LD, embedded state, an internal API).
2. Add `config/domains/<domain>.yaml` with rate limits, fetch levels and URL patterns.
3. Add an adapter in `src/picklens/sites/adapters/` implementing search, keyword search and extraction.
4. Record fixtures in `tests/fixtures/sites/<domain>/` and add tests in `tests/sites/`. Strip personal
   data (seller names, phones) from fixtures before committing.
5. Document the site in `docs/sites/<domain>.md`.

## Pull requests

- Keep changes focused; one topic per pull request.
- Tests first for bug fixes: a failing test that reproduces the bug, then the fix.
- Explain the why in the commit message and the pull request description; the code carries no comments.
- `make test`, `make lint` and, for identity or extraction changes, `make eval` must stay green.

By contributing you agree that your contribution is licensed under the AGPL-3.0.

## Conduct

We follow the [Contributor Covenant 2.1](https://www.contributor-covenant.org/version/2/1/code_of_conduct/).
Report unacceptable behaviour to conduct@picklens.ai.
