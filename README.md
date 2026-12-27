# vault-tools

A set of small Python tools that run a university workflow from an Obsidian vault: they pull
coursework, keep one record of every dated thing, look for internships, and show it all on a
local dashboard. I use the full version every day; this is a cleaned copy of seven of its tools.

| Tool | What it does |
| --- | --- |
| `ledger/` | One append-only, hash-chained record of every exam, class and deadline. A rule-based policy applies safe changes, holds risky ones as questions, and every change can be undone. |
| `scout/` | Finds internships from job boards, alert emails and Telegram channels. A language model only extracts facts, each with a quote; code checks the quote against the posting, and plain rules do the scoring. |
| `dashboard/` | Builds a local web page from the other tools' files. The server listens on this computer only, and its one write is a checked line in an inbox file. |
| `study/` | Picks practice questions by exam weight and past results, and marks numeric, matrix and multiple-choice answers. |
| `canvas_sync/` | Copies courses and assignments from the Canvas LMS API into markdown. |
| `watchdog/` | Sends a Telegram message when one of the background jobs goes quiet. |
| `mdlint/` | Reports markdown that Obsidian would show as raw text. |

## How it was built

Each tool started as a written specification (scope, steps, tests, rollback). I decided what to
build, worked the specifications out with an AI assistant and approved each one. AI coding agents
then wrote the code and tests against it.

## Design choices

- **Text from outside is data, never instructions.** Emails, posts and job adverts can contain
  anything, so no tool acts on what they say.
- **Models extract, rules decide.** Scores can be explained and recomputed without a model.
- **No secrets in the repository.** Tokens are read from the macOS Keychain or from private files outside it.
- **Standard library only**, plus `certifi`; the Telegram reader also needs `telethon`.

## Run the tests

They use sample data, no network and no accounts. Python 3.10 or later:

    for t in canvas_sync dashboard ledger mdlint scout study watchdog; do
      (cd "$t" && python3 -B tests/run_tests.py) || echo "FAILED: $t"
    done

## Limits

- Written for one person on macOS. It is here to be read; it is not a packaged product.
- The tools expect a vault folder at `~/vault`, or wherever `OBS_VAULT_ROOT` points.
- The email reader, the exam-page generator and the brief runner are not included, and comments
  sometimes mention them or the specifications (`§`), which are private.
- The test data is adapted from one real semester: module codes, names, places and wording were changed,
  dates and class times were not. Employer names in the scout's tests are made up; the
  public job boards it reads are real.

`dashboard/vendor/` holds MathJax 3.2.2 (Apache License 2.0).
