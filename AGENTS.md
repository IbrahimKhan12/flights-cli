# Working on flights-cli

## Commands

- Set up: `uv sync`
- Run: `uv run flights SEA LAX +30`
- Test: `uv run pytest` (offline)
- Fix lint and format: `uv run ruff check --fix && uv run ruff format`
- Check before each commit: `uv lock --check && uv run ruff check && uv run ruff format --check && uv run pytest`

The ruff rules are in `pyproject.toml`. Fix a finding in the code. When the code is right, add `# noqa: CODE` with the reason.

## Layout

- `src/flights_cli/query.py`: airport and date specs, and `Filters`.
- `src/flights_cli/search.py`: runs the sources for each leg, then filters, merges and ranks rows.
- `src/flights_cli/config.py`: every setting. Read settings only through it.
- `src/flights_cli/net/`: HTTP requests and their retry, the MCP client, OAuth login, and network exits.
- `src/flights_cli/sources/`: one folder per source. Airline sites go in `sources/airlines/`.
- `src/flights_cli/cli/`: arguments, tables and the live view.

## Add a source

1. Create the folder `sources/<name>/`, or `sources/airlines/<name>/` for one airline's own site.
2. Add a `source.py`. Helper modules for the source go in the same folder.
3. In `source.py`, write `search(origin, dest, day, filters)`. Return a list of `fare(...)` rows.
4. End `source.py` with `SOURCE = Source("<name>", "<one line for --help>", search)`.

The registry finds every `source.py`. `sources/base.py` documents every `Source` field and the `DEEP` and `AWARD` signatures. `sources/kiwi/source.py` is a short example.

Rules for a source:

- Raise an error when a site fails. Return `[]` only when the site says that it has no flights.
- Build the rows with `parse_rows(items, row)`. A flight that `row` cannot read then costs only itself and shows as an error.
- Apply `filters.airlines` and `filters.cabin` in the source. `search.py` checks only stops, times and price again.
- Send the limits on stops, times and price that the site supports, rounded outward. Sites cut long answers, so a limit that is applied only later loses flights.
- Give each row its `route`, from `route_of`, and its `flights`. `search.merge` needs them to tell apart flights with the same times.
- Raise `net.web.Blocked` when the site refuses the client. Three blocks stop that source for the run.
- Send requests with `net.web.fetch_through` or `net.mcp`, so `FLIGHTS_PROXIES` works. With another HTTP client, use `net.web.through`.
- Put each request in `net.web.retry("<name>", ...)`. It tries again when the error has a `wait`. HTTP and network errors get one from `net.web.failure`. Set `wait` yourself when the site reports a passing problem in a normal answer. Read JSON with `net.web.read_json` inside the same call, so a maintenance page is tried again.
- Set `parallel` to a rate that the site accepts.
- Set `setup` when the source needs a key or a login. It returns the next step for the user.
- Import heavy packages inside `search`.

To list the tools of an MCP server, run `uv run python -m flights_cli.net.mcp <URL>`.

## Constraints

- `fast-flights` is pinned because `sources/google_flights/patched.py` replaces its page parser. When you change the version, check the four defects listed there.
- The CLI is read-only. Do not add booking.
- The CLI runs on macOS, Linux and Windows. `.github/workflows/check.yml` runs the check on all three.
- Keep keys, tokens and personal defaults out of the repository. Add new settings to `.env.example` and the README.
- Tests use no network, and today is always 2026-12-24 in them. Save a small real response as the fixture for a new parser.
