# Zuzu Beauty Studio — GitHub + TrueNAS YAML + iOS App

## 1. Build & Publish the Docker Image
- Pushing to `main` publishes `ghcr.io/nivaszuzu/zuzu:latest` and a `sha-<commit>` tag for the same image.
- Set the GHCR package to Public, or configure TrueNAS to authenticate to GHCR.

## 2. Deploy or Update in TrueNAS
- The included `truenas-app.yaml` matches this deployment: image `ghcr.io/nivaszuzu/zuzu:latest`, port `5392`, and persistent data path `/mnt/Nivas office nas/App_config/zuzu`.
- Before a first install, set a strong `ADMIN_PASSWORD`. Keep the volume path unchanged for existing installations so SQLite data remains attached.
- For an existing YAML app, use `image: ghcr.io/nivaszuzu/zuzu:latest` and `pull_policy: always` under the `zuzu` service. If your app was set to a specific image digest, edit the existing app once to restore the `latest` tag.
- In TrueNAS **Apps → Installed → Configuration → Settings**, enable **Check for docker image updates**. TrueNAS shows **Update** after it detects a newer image for the installed app. If an update has just been published, you can also use **Manage Container Images → Pull Image** and redeploy the existing app.
- Open `http://<truenas-ip>:5392`.

## Device Sync

Sign in to the same Zuzu server on each device. Shared app changes and deletions appear automatically on an open screen, typically within two seconds. Returning to the app also refreshes it. Offline edits wait locally and sync when the connection returns. Reload any pages already open when updating from an older build. A deletion made with an older build may need to be repeated if the item was still in the server database.

## 3. Install on iPhone (iOS Home Screen App)
1. Open your TrueNAS URL in **Safari on iPhone**.
2. Tap **Share → Add to Home Screen**. It opens full-screen with your Zuzu Beauty Studio icon.

## 4. 2-Way Radicale Sync
- In **Schedule & Sync**, enter the Radicale server URL or your calendar collection URL, username, and password. Use **Find Calendars** to select the exact collection, then click **Save Settings** and **Sync 2-Way**. To publish from Zuzu, use a login with write access to that collection.
- Sign in to Zuzu with the server credentials configured for the container before syncing.
- Built-in `/api/radicale-proxy` handles CalDAV `PROPFIND`, `PUT`, `DELETE`, and `REPORT` from the TrueNAS container. It uses the Zuzu session and CSRF token, connects without following redirects, and reports upstream HTTP errors.
- For a LAN Radicale host, set `RADICALE_ALLOW_HOSTS` to the approved host/IP (for example, `192.168.0.169`). Use the actual calendar collection URL; if the server reports a redirect, update the URL to the final destination.
- In **Schedule & Sync**, enter the task list URL if your calendar uses a separate collection. Leave it blank if the selected calendar already supports tasks (VTODO). Set the reminder lead time there. In **Quick Appointment & Reminder**, use **Sync Now** to retry saved appointments and publish saved reminders. In DAVx⁵, select the task app integration, refresh the CalDAV collection list, and enable the same task list. Notifications are displayed by your Android task app.

## Radicale CardDAV Contacts

In **Studio Settings → Radicale CardDAV**, enter the URL of your Radicale address book and its credentials. Use the address book collection URL from Radicale, rather than its web page or your CalDAV calendar URL. The CardDAV host must be in the same `RADICALE_ALLOW_HOSTS` list. Test and save the address book, then use **CardDAV** beside a phone field to pick a contact number. Zuzu reads the address book without changing its contacts.


## Immich Timeline

**Choose from Immich** shows photos and videos together in date order. Choose **Recently added** for new uploads, even when their capture dates are older. On Immich v2, Zuzu sorts up to 30 days of uploads, using a shorter window during large imports. Photo fields accept photos, and campaigns accept photos or processed Immich videos up to 8 MB. In TrueNAS, set `IMMICH_BASE_URL=http://192.168.0.169:9875` for the Zuzu container (or the operator-approved URL for your network) and recreate the app. Save a read-only API key in Studio Settings. The key stays in the server's SQLite database on the existing data volume.

The server reads Immich timeline buckets and falls back to the metadata API for Date taken if the bucket endpoint is unavailable. It retrieves thumbnails and campaign video copies only from the configured Immich server. Give the API key `asset.read` and `asset.view` permissions.


## Booking Addresses, Payments, and Photo Imports

New bookings include a client address field. Plain addresses open as a Google Maps search, and pasted HTTP/HTTPS map links open directly.

Invoices show the saved Studio QR and link to the device's UPI handler with the outstanding balance. Zuzu reads the UPI ID from standard UPI QR images on the device using the included jsQR library. For other QR formats, enter the matching Studio UPI ID. Customers can edit **Amount to pay** before tapping the QR, including in the HTML file from **Download for Customer**. How payment apps handle a prefilled amount depends on the app.

New bookings receive a yearly invoice number after syncing to the server. The sequence starts at `2601` for 2026 and `2701` for 2027 using the studio's India time. Existing invoices retain their previous numbers. The printed bridal work showcase appears only when the invoice contains showcase photos.

Immich imports are available beside the booking/client photo, bridal reference photo, invoice showcase, campaign photo, studio logo, and payment QR uploads. Selected photos are copied into Zuzu as resized images. Sign in to Zuzu using the server username and password configured for the container before server syncing, Radicale sync, or saving the Immich API key. Existing local bookings are retained if the server database has no bookings yet.

## Enquiries and Calendar

Start an enquiry with the name, phone, event date, quote and details. **Follow Up** opens the booking form with those details prefilled and adds a follow-up date and time. A scheduled follow-up appears as a phone icon on the calendar. **Confirm & Move to Booking** creates the booking in one step using the saved draft or the current form.

Tap a calendar date to choose Booking, Appointment or Reminder / Task. The selected date is prefilled in the corresponding form.

Close an appointment or mark a reminder done to move it to its **Archive**. Both lists support reopening. The calendar event remains in Radicale when you close an appointment in Zuzu.

## Staff and Expenses

Saved staff appear under **Add Employee**. Choose a saved freelancer when logging a day payment. The **Expense** tab opens the expense and profit view directly. Edit expense category names in **Studio Settings → Expense Categories**. Archiving a category hides it from new entries while keeping its previous expenses.
