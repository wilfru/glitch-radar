# Glitch Radar — Amazon.ca price-error alerts

Every 15 minutes, a free GitHub job scans for possible Amazon.ca price errors and huge drops.
Your iPhone gets a push alert through the **ntfy** app. The list also shows in an app you install to your home screen.

```
GitHub Actions (every 15 min)          your iPhone
  scanner/scan.py  ── push ──────────▶  ntfy app (alert, tap → Amazon)
        │
        └─ writes docs/deals.json ───▶  Glitch Radar web app (Home Screen)
```

## What it watches

| Source | Cost | What it catches |
|---|---|---|
| RedFlagDeals Hot Deals | free | Amazon.ca posts mentioning a price error, or 70%+ off |
| camelcamelcamel CA top drops | free | Amazon.ca's biggest daily price drops |
| Slickdeals price-mistake search | free | Posts flagged as price mistakes (US) |
| Slickdeals frontpage, 9to5Toys | free | Amazon.com deals 70%+ off (US) |
| MobileSyrup, iPhone in Canada, BargainMoose, SmartCanucks | free | Canadian Amazon deals 70%+ off |
| Keepa (optional) | paid API plan | Any Amazon.ca product far below its 30-day average |

Each scan records whether every feed worked in `data/feeds.json`. A feed's first successful read is saved without alerts, so adding a feed never floods your phone with old posts. Reddit feeds are off because Reddit blocks GitHub's servers.

The free sources alone work. Keepa is what catches errors *before* people post about them.

## Setup (about 10 minutes, all from your phone or a computer)

1. **Create the repo.** Make a free GitHub account, then create a **public** repository (Pages is free for public repos). Upload every file from this folder, keeping the folders, including `.github/workflows/scan.yml`.
2. **Alerts on your iPhone.** Install **ntfy** from the App Store. Tap **+**, then subscribe to a hard-to-guess topic name, such as `glitch-radar-k7q2x9`. Anyone who knows the topic name can read your alerts, so keep it random.
3. **Add secrets.** In the repo, go to **Settings → Secrets and variables → Actions → New repository secret**:
   - `NTFY_TOPIC`: the topic name from step 2
   - `KEEPA_KEY`: optional, your Keepa API key
4. **Turn on the web app.** Go to **Settings → Pages**. Set Source to *Deploy from a branch*, choose branch `main`, and choose folder `/docs`. Your app will be at `https://<username>.github.io/<repo>/`.
5. **Start it.** Under **Actions**, enable workflows, open **Glitch Radar scan** and tap **Run workflow**. The first run only records what's already posted, so you don't get a flood of old alerts. Real alerts start from the second run.
6. **Install the app.** Open the Pages URL in **Safari**, tap **Share**, then **Add to Home Screen**.

## Tuning (`scanner/config.json`)

- `min_drop_percent` (70): smallest drop that counts as a "big drop"
- `glitch_drop_percent` (85): drop size that gets labelled a possible error and sent as a top-priority alert
- `glitch_keywords`: words in forum titles that mark a post as a possible error
- `watchlist`: add `{ "asin": "B0…", "target": 59.99, "note": "…" }`. The ASIN is the `B0…` code in an `amazon.ca/dp/B0…` link.
- `rss_feeds`: add or disable feeds. `require` keeps only titles that contain those words.

Test it on a computer without sending pushes: `python3 scanner/scan.py --dry-run`

## Good to know

- **Act fast, expect cancellations.** Real errors last minutes. Amazon's Conditions of Use let it cancel orders placed at a mistaken price, and it often does. Your card is normally charged only when the order ships.
- **Don't buy dozens.** Large-quantity orders are the ones most likely to be cancelled.
- **This doesn't scrape Amazon.** Amazon blocks automated page scraping and doesn't allow it. This tool reads public RSS feeds and Keepa's licensed price data instead.
- GitHub can delay scheduled runs by a few minutes when it's busy. Scheduled jobs pause after 60 days without repo activity, but the scan commits keep the repo active.
