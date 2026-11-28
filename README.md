# Market Pulse engine

The code behind the Market Pulse app (https://teapoop0001.github.io/market-pulse/). A GitHub Actions workflow
(`.github/workflows/live.yml`) runs `python market_pulse.py cloud site` every 30 minutes: it collects market,
cybersecurity, quantum, banking and deals news from public sources, rebuilds the app's data file and publishes it to the
site repo, so the app stays live around the clock. AI briefs and the Invest screen are produced on the maintainer's PC
and carried into each update.

Standard library only (Python 3.12). Personal settings (email delivery, local folders) are not included here.
A research tool, not investment advice.
