# Lede

**See how a news story rises, spreads and fades, and whether the market noticed.**

Type a topic. Lede reads the open GDELT news archive and draws one page: how big the story got, how fast it faded, which sites covered it first, and how a stock or index moved around it.

![A Lede story page](docs/screenshots/readme-top.png)

*Example: "blue wave" around the 2026 US midterms. [See the full page.](docs/screenshots/readme-story.png)*

## Contents

- [What it shows](#what-it-shows)
- [Install and run](#install-and-run)
- [Use real data with your own Google account](#use-real-data-with-your-own-google-account)
- [Searching](#searching)
- [Cost control](#cost-control)
- [Features](#features)
- [Limits](#limits)
- [Data sources and citations](#data-sources-and-citations)
- [Project layout and tests](#project-layout-and-tests)

## What it shows

| Question | What you get |
|---|---|
| How big did the story get, and how fast did it fade? | An attention curve with the start, the peak, the half-life and a plain-language summary. |
| Who covered it first? | A network of up to 60 sites with arrows from early sites to later ones, and a replay of how the story spread. |
| Who are the early voices, and how do they frame it? | Sites grouped by role, by tone, and by the sub-topics they write about. |
| Did the market react? | Price, attention and trading volume on one shared time axis. |

## Install and run

You need Python 3.11 or newer (tested on 3.13) and a terminal. Download to a running demo takes about five minutes.

**1. Download Lede.**

```bash
git clone https://github.com/n0xet3rnal/lede.git
cd lede
```

No git? On this page click the green **Code** button, then **Download ZIP**, unzip it, and open a terminal in that folder.

**2. Install the libraries.**

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

**3. Start the demo.** It needs no Google account and shows a made-up story, labelled "Demo data".

```bash
python app.py --demo
```

Your browser opens on `http://127.0.0.1:8000`. Press `Ctrl+C` in the terminal to stop it.

## Use real data with your own Google account

Real data comes from GDELT's public BigQuery dataset. Every Google account gets 1 TB of free queries a month. Lede also sets its own, lower cap.

1. **Create a Google Cloud project.** Open the [Cloud console](https://console.cloud.google.com/), create a project and copy its **project ID**. Billing is not needed to stay in the free tier.
2. **Turn on BigQuery.** In the console, search for "BigQuery API" and click **Enable**.
3. **Install the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install)** and sign in. A browser window opens for the sign-in:
   ```bash
   gcloud auth application-default login
   ```
4. **Tell Lede your project.** Copy the settings file, then open `.env` in any text editor and set `BQ_PROJECT=your-project-id`:
   ```bash
   cp .env.example .env             # Windows: copy .env.example .env
   ```
5. **Check the setup.** This is a free dry run and bills nothing. If something is wrong, it prints a numbered list of fixes.
   ```bash
   python app.py --check
   ```
6. **Start Lede on real data.**
   ```bash
   python app.py
   ```
   The "Demo data" badge is gone when real data is on.

Next time, open a terminal in the `lede` folder, run `source .venv/bin/activate` (Windows: `.venv\Scripts\activate`), then `python app.py`.

Your credentials stay on your machine. Lede never sends them anywhere except to Google.

## Searching

Use one search bar. Lede matches **whole words** in article URLs.

| You type | It matches |
|---|---|
| `blue wave` | Both words, in order, with up to three other words between them. |
| `"blue wave"` | The exact phrase. |
| `"blue wave" OR "democratic surge"` | Either phrase. |
| `theme:ECON_INFLATION` | Articles GDELT tags with that theme. |

Whole-word matching means `apple` does not match `pineapple`, and `ai` does not match `said`.

As you type, a dropdown shows how your words will be read and suggests themes. After a run, a **What matched** list shows example article URLs, so you can check the search found what you meant.

![Search with suggestions](docs/screenshots/readme-search.png)

Options (ticker and dates) are behind the **Options** button. Pick the date range as **Ending on** a date, **Starting from** a date, or **Centred on** a date, then set the number of days (3 to 730; long windows show their size first and need a confirm click above 5 GB). The default is the last 60 days, ending yesterday.

## Cost control

BigQuery bills by how much data a query scans, not by how many rows match. Lede is built around that.

- **Estimate first.** Before every run you see the scan size in GB and its share of your monthly allowance. The estimate is a free dry run.
- **Confirm big runs.** Anything over 5 GB needs an explicit click.
- **Hard caps.** A per-query cap (20 GB) and a monthly cap (set in `.env`, 100 GB by default) refuse to run past the limit.
- **Day-by-day cache.** Lede saves every day it fetches. A repeat search costs nothing. Extending a window fetches only the new days.
- **Short windows for the heavy views.** Tone and angles read more columns, so they run on a window you choose. The default is 3 days from the surge start. The maximum is 7.

![The cost preview](docs/screenshots/readme-preview.png)

This search was already saved, so it shows 0.00 GB. A new search shows its estimated size here.


## Features

### 1. Attention curve and lifecycle

The curve shows the share of all news that mentions your topic, day by day. The grey strip is the normal range before the story started. Lede finds the start, the peak and the half-life, and writes one sentence about the shape.

**How it works.** Each day's count is divided by all articles that day, so busy news days do not inflate it. A day counts as a surge when it sits far above the previous 30 days. A story is called a "topic" instead when it never really stops.

**Useful for.** Telling a one-day spike from a slow burn, and seeing how quickly attention drains after the peak.

### 2. Who covered it first

The page has three tabs: **Attention**, **Who covered it first** and **Market**. The second tab draws each site as a dot, with arrows from earlier sites to the sites that followed them.

- **Layout.** *Network* groups connected sites. *Ripple* puts the first site in the centre and later sites on rings by hours behind. *Timeline* places sites by when they first covered the story.
- **Replay.** Press **Play** to watch the story spread. A dot travels along an arrow when the later site appears.
- **Hover** a site to light every site before and after it. **Click** it for its hourly coverage.
- **Min strength** hides the weaker arrows. **Show lead-lag arrows** turns them all off.

![The spread network](docs/screenshots/readme-network.png)

**How it works.** A site's first-seen time is its second article inside the surge window. An arrow from A to B appears only when B's coverage reliably follows A's, and only if that pattern beats what shuffled timings produce by chance. Lede draws up to 60 sites and 80 arrows.

**Useful for.** Finding the sites that tend to break news, and seeing whether a story spread from a few outlets or appeared everywhere at once.

### 3. Colour by role, tone or topic

- **Role** is free. Sites are grouped as early breakers, fast followers, late amplifiers or one-offs.
- **Tone** shows whether each site's coverage reads more negative or more positive than the rest. It loads on request for a short window.
- **Angles** is a separate view. Sites that write about the same sub-topics sit together, and each group is named by its distinguishing themes. It also loads on request.

![Tone view](docs/screenshots/readme-tone.png)

![Angles view](docs/screenshots/readme-angles.png)

**Useful for.** Seeing whether finance outlets and general outlets frame the same event differently.

### 4. Did the market react?

Add a ticker in **Options**. The **Market** tab shows its price, the attention curve and trading volume against its usual level, all on one axis. It reports how much volume rose in the three trading days after each attention surge, and tests that against shuffled dates.

**Useful for.** A quick check of whether news attention lines up with trading activity.

**Note.** One surge is too few to test. Lede says so and shows only a description, such as "volume ran about 2 times normal", instead of a made-up result.

## Limits

- **Timing is GDELT's, not the publisher's.** Order is as seen in the GDELT feed. Treat "first" as "first seen by GDELT".
- **GDELT is not all news.** It covers a large and changing set of sites. Coverage varies by language and region.
- **Matching uses article URLs.** A story whose URLs do not contain your words will be missed. Check the **What matched** list.
- **Two clocks.** Roles count hours from the surge start. "Behind leader" counts hours from the first site. They can differ.
- **The market test needs several surges.** With one surge you only get a description.
- **Not financial advice.** Lede shows patterns in public data. It does not predict prices.

## Data sources and citations

**The GDELT Project.** Lede is built on GDELT. All news counts, timings, tones and themes come from the GDELT 2.0 Global Knowledge Graph (GKG), read through its public Google BigQuery dataset `gdelt-bq.gdeltv2.gkg_partitioned`. GDELT is free to use. Its terms ask that any use of the data cite the GDELT Project and link to <https://www.gdeltproject.org/>. Lede does not redistribute GDELT data.

> Leetaru, Kalev, and Philip A. Schrodt. "GDELT: Global Data on Events, Location and Tone, 1979–2012." ISA Annual Convention (2013). <https://www.gdeltproject.org/>

- GDELT Project: <https://www.gdeltproject.org/>
- GKG 2.1 codebook: <https://www.gdeltproject.org/data.html#documentation>
- BigQuery public dataset: <https://blog.gdeltproject.org/gdelt-2-0-our-global-world-in-realtime/>

**Inspiration.** The GDELT Project and its open tools showed how much can be learned from news at scale. Lede adds the story lifecycle, the first-mover view and the market check on top of that data.

**Market prices.** Daily prices and volume come from Yahoo Finance through the [`yfinance`](https://github.com/ranaroussi/yfinance) library. They are for personal, non-commercial use under Yahoo's terms. Lede is not affiliated with Yahoo.

**Libraries.** [pandas](https://pandas.pydata.org/), [NumPy](https://numpy.org/), [SciPy](https://scipy.org/), [NetworkX](https://networkx.org/), [FastAPI](https://fastapi.tiangolo.com/), [Uvicorn](https://www.uvicorn.org/) and [google-cloud-bigquery](https://cloud.google.com/python/docs/reference/bigquery/latest).

**Fonts.** Newsreader and Instrument Sans, bundled under the [SIL Open Font License 1.1](https://openfontlicense.org/).

## Project layout and tests

```
app.py              start the app (--demo, --check)
src/
  analysis/         lifecycle, sources, network, clusters, market (pure functions)
  story_data.py     BigQuery access, budget guard, day-by-day cache
  story_jobs.py     runs a story and emits its events
  server.py         FastAPI endpoints
  auth.py           setup checks and friendly errors
site/               the web app (plain HTML, CSS and JavaScript)
tests/              automated tests
```

Run the tests. They never call BigQuery or the network.

```bash
pip install -r requirements-dev.txt
python -m playwright install chromium     # only for the browser tests
python -m pytest -q -m "stage1 or stage2 or stage3"   # core tests
python -m pytest -q -m ui                              # browser tests
```
