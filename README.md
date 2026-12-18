# House4Sale

Find homes for sale on [homes.co.nz](https://homes.co.nz) that match your criteria, and get told when new ones appear.

## Run it

```bash
python3 app.py
```

This opens http://localhost:8765. You only need Python 3; there's nothing to install.

1. Type a suburb or town and pick it from the list. It becomes a chip ("Only in: Howick ×") and results stay inside those suburbs. Add several to search more than one. Or pan/zoom the map and press **Search this area** to search exactly what's on screen.
   Or type a street address and pick it (labelled "address") to look up that one property, whether or not it's for sale. It appears at the top of the results as **Address lookup**, showing whether it's for sale, recently sold (with the price), for rent, or not for sale, along with its estimate, CV, land and floor area. You can rate it like any other home.
   Or press **◎ Draw a circle** on the map and click where its centre should be. Drag the centre to move it and the edge dot to resize it, or pick a distance (0.5–20 km) in the "Only within" chip. Only homes inside the circle are shown, with their distance; sort by **Nearest** to see the closest first. An address lookup has a **◎ Search around here** button that does the same around that address.
   Or press **✏️ Draw an area** and click the corners of the area you want (for example along a river, a main road or a school zone), then click the first corner or **✓ Finish** to close it. Drag a corner to move it, drag a small midpoint dot to add a corner, and right-click (long-press on a phone) a corner to remove it. Only homes inside the shape are shown. While drawing, **↶ Undo** (or Backspace) removes the last corner, and Esc cancels.
   Press **📍 Make this my default view** (bottom-left of the map) to open the app at that spot, with those suburbs, every time.
2. Set your filters: bedrooms, bathrooms, price, land area, floor area, how recently it was listed, car spaces, keywords to require or exclude, freehold only, hide auctions.
3. Press **Search this map area**. Results are newest first and pinned on the map. Orange pins and the **NEW** badge mean the home was listed in the last 7 days. **UNSEEN** means the app hasn't shown you that listing before.
4. Click a home's card to open its listing on homes.co.nz (photos, details, agent contact). **📍 Map** shows it on the map instead.
5. Rate homes **👎 Not interested / Potential / Good / ★ Excellent** and add notes. Click a rating again to clear it. Not-interested homes are hidden from results and alerts. Everything you rated is collected in the **My ratings** tab.
   Homes you rated Potential, Good or Excellent are re-checked on homes.co.nz (every 2 hours on the server, and when you open the app). When one sells it gets a red **SOLD** sticker, a grey map pin and drops to the bottom of its group; a phone alert tells you. NZ auction prices are often kept private for a few weeks ("$TBC"), so the app also checks realestate.co.nz, which usually has the price within a day of the sale, and sends a second alert with the price as soon as either site shows it. Homes taken off the market without a sale get a grey **OFF MARKET** sticker.
6. **Save search** keeps the current area and filters so you can run them again with one click.
   To change a saved search, click it in **Saved searches**. It opens in the Search tab with its results and a purple "Editing" bar. Change the area or filters, then press **💾 Update search** (you can rename it too). **Save as new** keeps the original and saves a copy instead; **Done** stops editing without changing anything.

## Get notified of new listings

Save a search (a circle, a drawn area, suburbs or a map area, plus filters). On the server, every saved search is checked every 2 hours from 7am to 9pm, and you get a phone notification listing any new homes.

Notifications can go through **Home Assistant** (the HA phone app; set up in this install, with a webhook automation named "House4Sale new listings") and/or **[ntfy](https://ntfy.sh)** (its own app and icon). Enter either in **Saved searches → Phone notifications**. Alerts show 🏡, a subtitle and the listing photo, and stack in their own group.

To use ntfy (free, no account):

1. Install the ntfy app (iOS or Android).
2. In House4Sale, open **Saved searches**. Under **Phone notifications**, keep the suggested random topic and press **Save**.
3. In the ntfy app, subscribe to that same topic, then press **Test** in House4Sale.

Anyone who knows the topic name can read the notifications (addresses and prices of new listings), so keep it random. You can also point it at a self-hosted ntfy server by entering a full URL such as `https://ntfy.example.com/house4sale`.

Every home you get an alert about also waits in the **New alerts** tab until you rate it (up to 60 days); the number on the tab is how many are waiting. Rating it, including Not interested, moves it to **My ratings**. That way you can still find it after your search's filters would hide it, for example once it's older than "Listed within 24 hours".

Only saved searches create alerts; searches you run yourself don't. A new home that matches a saved search always alerts once, even if it has already shown up in the Search tab, unless you've rated it or had already seen it when you saved (or last edited) that search.

To run a check by hand:

```bash
python3 app.py check
```

This runs every saved search and prints homes it hasn't alerted you about yet. On macOS it also shows a desktop notification.

## Notes

- Data comes from the same API the homes.co.nz website uses. It isn't an official public API, so it could change without notice.
- Sold homes are hidden. homes.co.nz sometimes leaves homes "for sale" after they've sold, so the app also hides listings where the headline says sold or under contract, or where the auction, deadline or tender date has passed. Tick "Show sold / likely sold" to see them with a red badge.
- Many NZ listings (auction, tender, negotiation) have no asking price. The price filter uses homes.co.nz's own matching. Each card also shows the homes.co.nz estimate and the council CV.
- Land and floor areas come from council records. Units and apartments often have no land area. Tick "Keep listings with unknown land/floor size" to include them.
- A search returns at most the newest 3,000 listings in an area. Zoom in or add a "Listed within" filter if the status line says results were cut short.
- The 🌙/☀️ button (top right of the panel) switches between night and light mode, map included. Until you press it, the app follows your device's setting; after that, each device remembers its own choice.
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

Then open `http://<container-ip>:8765` from any device on your network. On a phone, use **Add to Home Screen** (Share menu on iPhone, ⋮ menu on Android) to get it as an app with its own icon. To move your existing ratings and settings over, copy your Mac's `data/` folder into `/opt/house4sale/data/` (then `chown -R house4sale: /opt/house4sale/data`).

Settings (environment variables):

- `HOST`: the address to listen on. The default `127.0.0.1` allows this machine only; `0.0.0.0` allows your network.
- `PORT`: default `8765`.
- `DATA_DIR`: where ratings, settings and saved searches are stored. Default `./data`.
- `NO_BROWSER=1`: don't try to open a browser on start.

The app has no login, so keep it on your home network (or behind a VPN such as Tailscale or WireGuard). Don't expose it to the internet. macOS notifications don't exist on Linux; the daily check still records new listings, and they show as **Unseen** in the app.

To update later: `cd /opt/house4sale && git pull && systemctl restart house4sale`.
