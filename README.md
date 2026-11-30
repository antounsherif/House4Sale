# House4Sale

Find homes for sale on [homes.co.nz](https://homes.co.nz) that match your criteria, and get told when new ones appear.

## Run it

```bash
python3 app.py
```

This opens http://localhost:8765. You only need Python 3; there's nothing to install.

1. Type a suburb or town and pick it from the list. It becomes a chip ("Only in: Howick ×") and results stay inside those suburbs. Add several to search more than one. Or pan/zoom the map and press **Search this area** to search exactly what's on screen.
   Or type a street address and pick it (labelled "address") to look up that one property, whether or not it's for sale. It appears at the top of the results as **Address lookup**, showing whether it's for sale, recently sold (with the price), for rent, or not for sale, along with its estimate, CV, land and floor area. You can rate it like any other home.
   Press **📍 Make this my default view** (bottom-left of the map) to open the app at that spot, with those suburbs, every time.
2. Set your filters: bedrooms, bathrooms, price, land area, floor area, how recently it was listed, car spaces, keywords to require or exclude, freehold only, hide auctions.
3. Press **Search this map area**. Results are newest first and pinned on the map. Orange pins and the **NEW** badge mean the home was listed in the last 7 days. **UNSEEN** means the app hasn't shown you that listing before.
4. Click a home's card to open its listing on homes.co.nz (photos, details, agent contact). **📍 Map** shows it on the map instead.
5. Rate homes **👎 Not interested / Potential / Good / ★ Excellent** and add notes. Click a rating again to clear it. Not-interested homes are hidden from results and alerts. Everything you rated is collected in the **My ratings** tab.
6. **Save search** keeps the current area and filters so you can run them again with one click.

## Get notified of new listings

```bash
python3 app.py check
```

This runs every saved search and prints listings you haven't seen before. On macOS it also shows a notification. You can schedule it (for example with cron, or ask Claude to set up a scheduled task) to check every morning.

## Notes

- Data comes from the same API the homes.co.nz website uses. It isn't an official public API, so it could change without notice.
- Sold homes are hidden. homes.co.nz sometimes leaves homes "for sale" after they've sold, so the app also hides listings where the headline says sold or under contract, or where the auction, deadline or tender date has passed. Tick "Show sold / likely sold" to see them with a red badge.
- Many NZ listings (auction, tender, negotiation) have no asking price. The price filter uses homes.co.nz's own matching. Each card also shows the homes.co.nz estimate and the council CV.
- Land and floor areas come from council records. Units and apartments often have no land area. Tick "Keep listings with unknown land/floor size" to include them.
- A search returns at most the newest 3,000 listings in an area. Zoom in or add a "Listed within" filter if the status line says results were cut short.
- Your filters, chosen suburbs, map position and last search are saved automatically, so a refresh puts you back where you were. Opening the app fresh starts at your default view if you've set one.
- Saved searches, ratings and notes, settings and seen-history are stored in `data/`.

## Run it on a home server (Proxmox)

Any small Debian/Ubuntu LXC container or VM with Python 3 works; there's nothing else to install.

```bash
apt install -y python3 git
useradd --system --home /opt/house4sale house4sale
git clone https://github.com/antounsherif/House4Sale.git /opt/house4sale
mkdir -p /opt/house4sale/data && chown -R house4sale: /opt/house4sale
cp /opt/house4sale/deploy/house4sale*.service /opt/house4sale/deploy/house4sale-check.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now house4sale house4sale-check.timer
```

Then open `http://<container-ip>:8765` from any device on your network. To move your existing ratings and settings over, copy your Mac's `data/` folder into `/opt/house4sale/data/` (then `chown -R house4sale: /opt/house4sale/data`).

Settings (environment variables):

- `HOST`: the address to listen on. The default `127.0.0.1` allows this machine only; `0.0.0.0` allows your network.
- `PORT`: default `8765`.
- `DATA_DIR`: where ratings, settings and saved searches are stored. Default `./data`.
- `NO_BROWSER=1`: don't try to open a browser on start.

The app has no login, so keep it on your home network (or behind a VPN such as Tailscale or WireGuard). Don't expose it to the internet. macOS notifications don't exist on Linux; the daily check still records new listings, and they show as **Unseen** in the app.

To update later: `cd /opt/house4sale && git pull && systemctl restart house4sale`.
