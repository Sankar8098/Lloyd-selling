# Lloyd Sales Tracker V6 — MongoDB + 500 KB bill photos

## What changes
The V4 sales tracker, 110 catalogue variants, NEW prices, Vasanth & Co photo/PDF OCR, invoice confirmation, customer phone search, original bill retrieval and monthly PDF remain. No paid AI API. Data is no longer dependent on a Railway volume. The bot runs a temporary in-memory SQLite working database and saves its complete state to MongoDB Atlas as content-addressed binary chunks with an atomic revision manifest. Only changed chunks are uploaded. Original bills are included. MongoDB is the durable source of truth; the data is not stored as ordinary per-customer MongoDB documents. No local fallback: if Atlas is unavailable, the bot stops rather than silently saving data to an ephemeral disk. Save confirmations are sent after a cloud save. Keep exactly one bot replica active, and stop the previous Railway deployment before switching accounts. Do not share connection credentials or customer bills.

## V6 photo archive update
New bill photos are scanned at incoming quality before archiving. Photos at or below 500,000 bytes are retained unchanged; larger photos are compressed as WebP to at most 500,000 bytes. If compression fails at the configured quality and dimensions, the upload is rejected without adding a sale. Review the OCR and verify the saved image when necessary; perfect legibility cannot be guaranteed. PDF uploads retain their previous 10 MB limit and are not compressed. Previously archived bills are unchanged. The same V5 MongoDB settings and namespace work with V6; stop V5 before starting V6, and take a private backup first. No new variables required.

## 1. Atlas setup
1. Go to https://cloud.mongodb.com/ and create a regular Free M0 cluster in your own persistent Atlas account (not a temporary ephemeral cluster).
2. Create a separate database user with a strong unique password and readWrite permission scoped to `lloyd_sales`. No administrator privileges needed. Store the password securely. In the Atlas Network Access list allow the Railway outbound IP if fixed. If a fixed IP is not available, allowing all IPs (`0.0.0.0/0`) is a less secure fallback; use only if necessary, enforce TLS and strong scoped credentials, and restrict access as soon as possible.
3. Under Connect > Drivers > Python, copy the `mongodb+srv://...` URI. Replace the password placeholder; URL-encode any special characters in the username/password. Do not send it in chat or commit it to Git.

## 2. Deploy on Railway
Upload this project to a private Git repository, deploy from the repository with the included Dockerfile. One worker replica, no HTTP server or port required. Set Railway Variables (not source code):

```
BOT_TOKEN=your_existing_botfather_token
OWNER_ID=your_numeric_telegram_user_id
MONGODB_URI=mongodb+srv://USER:PASSWORD@CLUSTER.mongodb.net/?retryWrites=true&w=majority
MONGODB_DB=lloyd_sales
AUTO_PDF=1
REQUIRE_EXISTING=0
```

Only on first setup use REQUIRE_EXISTING=0. If starting from V4 data, follow migration instructions below BEFORE starting an empty V5 database. After initial setup and confirming the data, set REQUIRE_EXISTING=1 to prevent accidental creation of a blank DB. Optional MONGODB_NAMESPACE defaults to OWNER_ID; keep it identical across deployments. Do not change bot token to a different bot: Telegram event IDs/offset belong to the original bot. No Railway volume is required after migration. Do not deploy a second instance with the same namespace.

## 3. Existing V4 data migration (do not delete old Railway account first)
If no previous sales exist, skip this section. Stop the old bot. Back up the SQLite database and any WAL sidecar using SQLite's backup API (or copy after a clean shutdown/checkpoint). If the old Railway volume remains mounted, deploy V5 to the same old service temporarily with `IMPORT_SQLITE_PATH=/data/sales.db`, `REQUIRE_EXISTING=0` and the MongoDB variables. V5 imports from the old file only when the cloud namespace is empty; it does not overwrite an existing cloud dataset. If the old file cannot be accessed, export it first, then run the offline utility on a computer:

```
python -m pip install -r requirements.txt
# set MONGODB_URI, MONGODB_DB and OWNER_ID in environment
python migrate.py import sales.db
```

The utility accepts `.db.gz` as well. It refuses to overwrite an existing namespace. If an empty cloud dataset was already created, use a fresh namespace for import, then keep that namespace on future deployments. Verify monthly totals and open a known original bill in V5 before removing the old volume/account. Set REQUIRE_EXISTING=1 and remove IMPORT_SQLITE_PATH afterward. V4 bills with no originally stored image cannot be recreated.

## 4. Next monthly Railway account change
Stop the old bot. Use the same ZIP/repository in the new Railway account and copy the exact same BOT_TOKEN, OWNER_ID, MONGODB_URI, MONGODB_DB, optional MONGODB_NAMESPACE, AUTO_PDF. Set REQUIRE_EXISTING=1. Start one replica. Check /month, /pdf YYYY-MM and a known mobile number. The old Railway account can then be removed without deleting the Atlas data. Do not delete the Atlas cluster or database. Atlas availability, account security and storage limits still matter.

## 5. Commands
- Send a model alone: 43QX600G. Repeat to add another unit. No quantity text.
- /today, /month, /pdf, /pdf YYYY-MM, /undo, /help.
- Send bill photo or PDF, confirm details or edit, select new sales or attach to unbilled sales. /bill, /billcancel, /billname, /billdate, /billno, /billaddress, /billmobile, /billmodels.
- Send ten-digit mobile number or /search MOBILE; /billfind BILLNO, /setmobile BILLNO MOBILE. Original bill button for archived bills.
- /backup sends a gzip-compressed SQLite copy (max 45 MiB compressed) to the authorized private Telegram chat only. Contains customer personal data; store securely, do not forward. For larger backups use offline export. A cloud save is not an independent backup; make periodic external copies.

```
# Stop bot first; use same variables, destination must not exist
python migrate.py export private-backup.db.gz
# Restore only into a new empty namespace; never silently overwrite live data
python migrate.py import private-backup.db.gz
```

No in-chat destructive restore or automatic daily Telegram backup is provided. Cloud saves occur on every change. Monthly auto-PDF behavior from V4 is preserved (requires bot online, after 9 AM IST).

## 6. Limits and safety
Atlas Free has a 512 MB hard storage limit including indexes; bill images take space. This implementation caps the uncompressed SQLite database at 180 MiB to limit memory and preserve room for changes. It is suited to modest personal sales volumes, not unlimited archives. Old unused chunks are cleaned after successful publication; interrupted writes can leave orphan chunks and require maintenance. If storage or connectivity fails, the bot stops instead of acknowledging an unpersisted sale. Restart after resolving the issue. Cloud state is in binary chunks, not directly editable customer records. Use one active bot only. TLS is provided by the Atlas SRV connection. Restrict DB access, collect only authorized customer details, and protect backups. No live Atlas or Railway credentials were provided; local tests use a fake cloud backend and do not validate real network connectivity or deployment.

## 7. Tests
`python -m unittest -v test_v4 test_v5 test_v6` — eleven local tests (including three photo archive tests): V4 sales/invoice/search, migration, PDF, cloud restart recovery (including original bill), import, failed cloud write before acknowledgement, stale revision detection. Docker includes OCR dependencies; original bill OCR logic unchanged from V4. Atlas setup links: https://www.mongodb.com/docs/atlas/tutorial/deploy-free-tier-cluster/ and https://www.mongodb.com/docs/atlas/driver-connection/.
