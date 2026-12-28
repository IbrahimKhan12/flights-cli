---
name: flights
description: Search flight fares and award seats with the flights CLI. Use when the user asks for flight prices, the cheapest day or airport to fly, nonstop options, Frontier GoWild fares, or flights bookable with points or miles.
license: MIT
compatibility: Requires the flights command from flights-cli and internet access.
---

# Flights

`flights` compares Google Flights, Kiwi.com and Skiplagged. It can add Frontier, Alaska, LetsFG and award seats. It only searches. It never books.

If the command is missing, install it from a clone of flights-cli with `uv tool install .`.

## Search

```
flights ORIGINS DESTS DATES --fast --json out.json
```

- Airports: codes or groups, comma-separated (`SEA,PAE`, `SOCAL`, `NYC`, `LON`). LetsFG and award seats need airport codes (`CDG,ORY`), not a city code (`PAR`).
- Dates: `YYYY-MM-DD`, `M/D`, `a..b` (at most 92 days), `a,b`, `today`, `tomorrow`, `+N`.
- Return trip: `--ret DATES`, with `--ret-after` and `--ret-before`.
- Outbound times: `--after HH:MM`, `--before HH:MM`, `--arrive-by HH:MM` (on the departure day).
- Limits: `--nonstop`, `--max-stops N`, `--max-price USD`, `--airline AS,DL`, `--cabin business`.
- Award seats: `--points`, with `--max-miles N`. Use `--src pts` for PointsYeah awards alone. Frontier miles and Alaska points need no key. The user's `FLIGHTS_PROGRAMS` setting hides them unless it has `F9` and `AS`; `--all-programs` shows every program.
- Frontier only: `--src f9`. `Notes` shows the Discount Den and GoWild prices.
- Alaska only: `--src as`. `Notes` shows `Saver` and the Main price.

Run `flights --help` for the rest.

## Choose the run

1. Start with the default sources and `--fast`, which skips LetsFG when the user has turned it on.
2. Add Frontier's and Alaska's own sites with `--src gf,kiwi,sky,f9,as`.
3. Run `--src gf,kiwi,sky,f9,as,lfg` when the user wants every option. LetsFG needs `flights --login lfg` once, which the user completes in a browser. The LetsFG deep search usually takes under 2 minutes and stops after 4. A busy source can add about 3 minutes of retries, so allow at least 8 minutes before you stop the command. LetsFG allows 10 searches in 10 minutes, and each date and pair of cities is one search.
4. Keep date ranges and airport groups small. Each pair and date is a separate call to each source.

`--json` writes `{"legs": {title: [rows]}, "points": {title: [rows]}, "errors": [...]}`. It holds every row, with booking links in `links`. The printed table stops at `--top` rows.

## Read the result

- Prices are for one adult in USD. A price is a lead until the airline's checkout confirms it.
- An `ERROR` line means that a source did not answer, or that part of its answer is missing. It does not mean that there are no flights. Run that source again with `--src`.
- When sources disagree on one flight, show each price with its source. Prefer the airline's own site (`f9` for Frontier, `as` for Alaska).
- The `--ret` pair line adds two one-way fares. A round-trip ticket can cost less or more.
- Exit status 1 means that no rows came back and a source failed. Exit status 2 means that the arguments are wrong.

## Tell the user

- `self-transfer` or `split ticket`: separate tickets, with no protection for a missed connection. The note is about the fare of the source in front of it, as in `kiwi: self-transfer`.
- `hidden-city`: the ticket continues past the user's stop. They cannot check a bag, and airlines penalize repeat use. Show the cheapest regular fare beside it.
- Frontier fares exclude bags.
- PointsYeah award seats come from a cache. Give the `Seen` date. Frontier miles (`F9`, for the Basic fare) and Alaska points (`AS`) are live. Tell the user to confirm the seat on the program's site before they transfer points, because transfers are final.
