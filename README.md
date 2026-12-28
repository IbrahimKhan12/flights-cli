# flights-cli

Search for flights from your terminal, ASAP!

```
$ flights SEA LAX 1/20 --nonstop --top 3

Best  Route    Airline   Flights  Departs  Arrives  Stops  By source                   Notes
----  -------  --------  -------  -------  -------  -----  --------------------------  ---------------
$229  SEA-LAX  Alaska    AS 505   06:00    08:41    0      gf:$229 sky:$229 kiwi:$244
$229  SEA-LAX  United    UA 1730  06:00    08:48    0      sky*:$99 gf:$229 sky:$229   hidden-city $99
$229  SEA-LAX  American  AA 6420  07:10    10:12    0      sky*:$89 gf:$229 sky:$229   hidden-city $89
```

The tool only searches. You book on the airline's or seller's own site.

## Sources

This tool currently searches for flights from the following sources:
* [Google Flights](https://www.google.com/travel/flights). This generally responds the quickest and shows all available flights from all airlines. It shows up as `gf` in output. Google sometimes throttles this, in which case it retries with backoff.
* [Kiwi](https://www.kiwi.com). It uses their public MCP server and streams HTTP from it. It shows up as `kiwi` in output.
* [Skiplagged](https://skiplagged.com). It also uses their public MCP server. This option is here for the hidden-city fares, which can be a lot cheaper but come with some risks (see [Before you book](#before-you-book)). It shows up as `sky` in output.
* [Frontier Airlines](https://www.flyfrontier.com). The CLI scans their website directly. This option is here specifically for those people who have something like the GoWild pass, as it shows fare costs for those tickets as well. Those prices show up under `Notes`, along with the Discount Den ones. It shows up as `f9` in output.
* [Alaska Airlines](https://www.alaskaair.com). The CLI reads the results page on their website, which also covers Hawaiian and some partner flights. When the cheapest fare is a Saver fare, the Main price shows under `Notes`. It shows up as `as` in output.
* [LetsFG](https://letsfg.co). This searches many airlines and travel sites at once, so it takes longer than the others. It requires an auth token you can get by signing up and entering credit card info. You won't be charged for it. It shows up as `lfg` in output.
* [PointsYeah](https://www.pointsyeah.com) - for award travel. You will need an API key, and their subscription is slightly pricy ($119.95/yr) but you will benefit a lot from the points. It gets its own table in the output, and its name for `--src` is `pts`.

Only Google Flights, Kiwi and Skiplagged are searched by default. To limit a search to specific sources, name each one: `--src gf,kiwi,sky,f9`.

To change the default for every search, save `FLIGHTS_SOURCES` in the .env (`~/.config/flights-cli/.env`) as such:
```
FLIGHTS_SOURCES=[gf kiwi sky f9]
```

Note: Sometimes, rate limiting and temporary blocks apply to the API calls and HTTP requests. To prevent this, the API calls have built-in retry and backoff, usually for up to 3 minutes. There is also an option to configure web proxies for the calls to run through. They are tried in order when a direct connection fails. Only `http://` proxies work. Set up a list in your .env as such:
```
FLIGHTS_PROXIES=[http://user:password@host:8080 http://user:password@host2:8080]
```

## Install

The tool runs on macOS and Linux.

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/). It also downloads Python if you need it.

2. Download this project and install the `flights` command:
   ```
   git clone https://github.com/IbrahimKhan12/flights-cli.git
   cd flights-cli
   uv tool install .
   ```

3. Search for a flight 10 days from now:
   ```
   flights SEA LAX +10
   ```

No account or key is needed for the basic setup. If your terminal cannot find `flights`, run `uv tool update-shell` and open a new terminal.

## Using the CLI

```
flights FROM TO DATE [options]
```

| Part | What you can write |
|---|---|
| `FROM`, `TO` | An airport code (`SEA`), a list (`SEA,PDX`), or a group (`NYC`, `LON`, `SOCAL`) |
| `DATE` | A day (`1/20` or `2027-01-20`), a range of up to 92 days (`1/20..1/27`), a list (`1/20,1/22`), `today`, `tomorrow`, or `+30` for 30 days from now |

| To do this | Run this |
|---|---|
| Search one day | `flights SEA LAX 1/20` |
| Add a return trip | `flights SEA LAX 1/20 --ret 1/23` |
| Find the cheapest day | `flights SEA LAX 1/20..1/27` |
| Fly nonstop after 5 pm | `flights SEA LAX 1/20 --nonstop --after 17:00` |
| Choose airlines | `flights SEA LAX 1/20 --airline AS,DL` |
| Fly business class | `flights SEA JFK 1/20 --cabin business` |
| Find award seats | `flights SEA LAX 1/20 --points` |
| Save every result with booking links | `flights SEA LAX 1/20 --json out.json` |

Run `flights --help` to see every option and airport group.

The live view and the tables fit the width of your window. When it is narrow, some columns move to a second line under each flight.

### Turn on LetsFG

First, run this once and log in with your browser:

```
flights --login lfg
```

Then add `lfg` to `--src` or `FLIGHTS_SOURCES`. A search shows the fast sources first and adds LetsFG later, usually in under 2 minutes. Use `--fast` to skip it for one search.

LetsFG allows 10 searches in 10 minutes. Each date and pair of cities is one search: `SEA,PDX` to `SOCAL` for 2 days is 4 searches. Use `--fast` for long date ranges or many cities.

### Search for award seats

Add `--points` to a search. It shows Frontier miles and Alaska points without any setup. If you use the `FLIGHTS_PROGRAMS` setting, add `F9` and `AS` to it, or it hides them. `Cents/pt` shows the value of each point against the cash price of the same flight.

To add the other programs, save your PointsYeah API key in the .env as such:
```
POINTSYEAH_API_KEY=your-key
```

## Before you book

- **Check the price.** Prices are for one adult in US dollars. Confirm the final price on the site where you book.
- **Frontier:** prices do not include bags.
- **Alaska `Saver`:** the most restricted fare. Read its rules, or compare the Main price beside it.
- **`self-transfer` or `split ticket`:** you get separate tickets. If you miss a connection, no airline has to help you. The name in front is the source of that fare: `kiwi: self-transfer` says nothing about the `gf` price.
- **`LGA/JFK` in `Route`:** you land at the first airport and leave from the second. Leave enough time to travel between them.
- **`hidden-city`:** the ticket goes to a farther city, and you leave at the layover. You cannot check a bag, and airlines penalize repeat use. These prices have a `*` and never count as `Best` unless you add `--hidden-city`.
- **Award seats:** PointsYeah results come from a cache, and `Seen` is its date. Frontier miles and Alaska points are live. Frontier miles are for the Basic fare. Confirm the seat on the airline program's site before you transfer points. You cannot undo a transfer.

## Settings

All settings are optional. Put them in `~/.config/flights-cli/.env`, one `NAME=value` on each line. An environment variable with the same name wins, even when it is empty. [.env.example](.env.example) lists them all. If you set `XDG_CONFIG_HOME`, the folder is `$XDG_CONFIG_HOME/flights-cli` instead.

If you don't have that folder yet, create it as such:
```
mkdir -p ~/.config/flights-cli
```

Write a list in brackets, with spaces between the items: `[gf kiwi sky]`. Commas also work.

Besides the ones covered above, you can also set these:

| Name | What it does | Example |
|---|---|---|
| `FLIGHTS_PROGRAMS` | Shows only the award programs you can use | `[UA AA DL]` |
| `FLIGHTS_GROUPS` | Adds your own airport groups | `HOME:[SEA PAE] HUBS:[LAS DEN]` |

For plain text without color or live updates, set the environment variable `NO_COLOR=1`.

## Problems

- **`ERROR` line:** that source did not answer, gave only part of its answer, or refused the tool. The other results are still good. Try it again alone, for example `--src gf`.
- **`flights are for CDG,ORY, not PAR`:** LetsFG and award searches need airport codes, not a city code. Search `CDG,ORY` instead.
- **`lfg skipped`:** LetsFG needs a login. Run `flights --login lfg`, or remove `lfg` from `FLIGHTS_SOURCES`.

## Terms of use

This project is not affiliated with any source. Some sites restrict automated access. You are responsible for following their terms.

## Contribute

[AGENTS.md](AGENTS.md) explains the code and how to add a source.

## License

[MIT](LICENSE)
