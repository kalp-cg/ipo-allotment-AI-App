<img src="docs/allotly.jpg" width="100%" alt="Allotly: IPO allotment for the whole family">

# Allotly

[![Data pipeline](https://github.com/kalp-cg/ipo-allotment-AI-App/actions/workflows/pipeline.yml/badge.svg)](https://github.com/kalp-cg/ipo-allotment-AI-App/actions/workflows/pipeline.yml)

Allotly is an Android app that checks IPO allotments for your whole family with one tap. It's being tested now and is coming to Google Play.

<p>
  <img src="docs/01-family-allotment.jpg" width="24%" alt="Allotment results for five family members">
  <img src="docs/02-all-ipos.jpg" width="24%" alt="Open IPOs with price, GMP and subscription">
  <img src="docs/03-alerts.jpg" width="24%" alt="Alerts for allotments and anchor lists">
  <img src="docs/05-ai-checklist.jpg" width="24%" alt="Analyst checklist for an IPO">
</p>

## What it does

- **Checks every PAN at once** with MUFG Intime, KFin, Bigshare and Skyline.
- **Alerts you** when an allotment is out, a new IPO is announced or an anchor list is published.
- **Shows each IPO clearly**, with dates, price, GMP, subscription and a checklist of its financials.
- **Tracks family money**: what is blocked, and for whom.
- **Speaks your language**: English, हिन्दी and ગુજરાતી.

## Your PANs stay yours

- PANs are stored encrypted on your phone. Our servers never receive them.
- To check an allotment, the phone asks the registrar directly.
- Cloud backup is optional, and is encrypted with your passphrase before it leaves the phone.

Read the [privacy policy](https://kalp-cg.github.io/ipo-allotment-AI-App/privacy.html).

## How it works

```mermaid
flowchart LR
    S["Public IPO, registrar<br/>and market pages"] --> P["Pipeline<br/>(GitHub Actions)"]
    P --> D["Data files<br/>(GitHub Pages)"]
    P --> F["Alerts<br/>(Firebase)"]
    D --> A["Allotly app"]
    F --> A
    A -->|"PAN, straight from the phone"| R["Registrar"]
```

This repository holds the pipeline and the data it publishes. The app's source code is private.

The pipeline runs about every 5 minutes on weekdays from 8:30 AM to 2:30 AM IST, and about every 15 minutes at other times. If a source fails, the last good data stays up.

| Folder | What's inside |
|---|---|
| [`backend/collectors`](backend/collectors) | Reads each source and prepares the data |
| [`backend/data`](backend/data) | The published data |
| [`backend/tests`](backend/tests) | Tests, which need no network |
| [`site`](site) | The privacy policy page |

Run the tests with Python 3.11 or newer:

```bash
cd backend
python3 -m unittest discover -s tests
```

## Please note

Allotly is not registered with SEBI and does not give investment advice. GMP and some other data come from unofficial sources, and AI-written text can be wrong. Check the facts with your broker or a SEBI-registered adviser before you invest.

## License

All rights reserved. You may not copy or reuse this code without permission. See [LICENSE](LICENSE).

Built by [Kalp Patel](https://github.com/kalp-cg). Found a problem? [Open an issue](https://github.com/kalp-cg/ipo-allotment-AI-App/issues), and please don't include your PAN.
