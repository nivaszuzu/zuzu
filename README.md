# Zuzu Beauty Studio — GitHub + TrueNAS YAML + iOS App

## 1. Build & Publish the Docker Image
- Pushing to `main` runs `.github/workflows/publish-image.yml` and publishes `ghcr.io/nivaszuzu/zuzu:latest`.
- Set the GHCR package to Public, or configure TrueNAS to authenticate to GHCR.

## 2. Deploy or Update in TrueNAS
- The included `truenas-app.yaml` matches this deployment: image `ghcr.io/nivaszuzu/zuzu:latest`, port `5392`, and persistent data path `/mnt/Nivas office nas/App_config/zuzu`.
- Before a first install, set a strong `ADMIN_PASSWORD`. Keep the volume path unchanged for existing installations so SQLite data remains attached.
- After a new image is published, pull `ghcr.io/nivaszuzu/zuzu:latest` in TrueNAS **Apps → Installed → Configuration → Manage Container Images**, then restart or update the app.
- Open `http://<truenas-ip>:5392`.

## 3. Install on iPhone (iOS Home Screen App)
1. Open your TrueNAS URL in **Safari on iPhone**.
2. Tap **Share → Add to Home Screen**. It opens full-screen with your Zuzu Beauty Studio icon.

## 4. 2-Way Radicale Sync
- In **Schedule & Sync**, enter your Radicale calendar URL, username, and password, then click **Sync 2-Way**.
- Sign in to Zuzu with the server credentials configured for the container before syncing.
- Built-in `/api/radicale-proxy` handles CalDAV `PUT`, `DELETE`, and `REPORT` directly from your TrueNAS container without extra CORS setup. It sends the required session CSRF token, connects directly without following redirects, and reports upstream HTTP errors.
- For a LAN Radicale host, set `RADICALE_ALLOW_HOSTS` to the approved host/IP (for example, `192.168.0.169`). Use the actual calendar collection URL; if the server reports a redirect, update the URL to the final destination.


## Immich Bridal Reference Photos

The app can browse Immich albums and attach selected thumbnail copies to a booking's Bridal Look & Reference Photos. In TrueNAS, set `IMMICH_BASE_URL=http://192.168.0.169:9875` for the Zuzu container (or the operator-approved URL for your network) and recreate the app. The app settings page displays this fixed URL and accepts an Immich API key; create a read-only key in Immich and save it there. The key is stored in Zuzu's SQLite database on the existing persistent data volume. It is never returned to the browser, written to local storage, or included in dataset exports.

The server proxy allows only the Immich ping/version check, album listing, album asset search, and thumbnail routes, validates asset/album UUIDs, and does not follow redirects. Browser-provided URLs cannot change the upstream destination. Immich v3.2+ uses cursor paging; older versions use page-number paging. Create a read-only API key with `album.read`, `asset.read`, and `asset.view` permissions. The existing Journiv link and manual photo upload remain available.


## Booking Addresses, Payments, and Photo Imports

New bookings include a client address field; plain addresses open as a Google Maps search, and pasted HTTP/HTTPS map links open directly. Invoices display the QR image saved in Studio Settings and provide a UPI app link with the current balance prefilled. Configure the Studio UPI ID for the payment link; customers can adjust the amount in their payment app when supported.

Immich imports are available beside the booking/client photo, bridal reference photo, invoice showcase, campaign photo, studio logo, and payment QR uploads. Selected photos are copied into Zuzu as resized images. Sign in to Zuzu using the server username and password configured for the container before server syncing, Radicale sync, or saving the Immich API key. Existing local bookings are retained if the server database has no bookings yet.
