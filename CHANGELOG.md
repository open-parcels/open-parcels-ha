# Changelog

## 0.16.0 (unreleased)

### Changed

- The periodic resync, and the reload after an order, import or connection event, asks the server
  only for what changed since the last one instead of reading every parcel, order and return again
  (AU-6-9). Everything is still read at the start, after a server setting changed, when the server
  cannot continue the last sync, and with **Include history** on. Needs an Open Parcels server
  with `GET /api/v1/sync/cursor`: update the server first.

## 0.15.3 (2026-12-22)

### Changed

- A parcel picture is kept by the browser only as long as the server allows: a collage missing
  an item picture (one failed to load) comes back after a minute instead of 12 hours.

## 0.15.2 (2026-12-21)

### Changed

- Open returns are read a page at a time, following `X-Next-Offset`, like parcels and orders
  (server with paged returns).

## 0.15.1 (2026-12-18)

### Added

- `stops_more` on a parcel's tracker: `true` when `stops_away` is only a lower bound, as when
  DHL says "more than 10 stops" while the courier is still far away (server with `stops_more`).

## 0.15.0 (2026-12-18)

### Removed

- The `carrier` field of the `open_parcels.track_parcel` action: the server picks the carrier from
  the number and has ignored the field since 2.0. An automation that still passes it is refused;
  remove the field there.
- Open Parcels servers without returns are no longer supported (all 2.0 servers have them).

### Changed

- **Device names:** a connection with a label is named by its label alone, without the carrier in
  front ("Germany (7c6c9a)" instead of "DHL Germany (7c6c9a)"); without a label it is still named
  after its carrier. This renames the device of every labelled connection. Entity IDs that exist
  keep theirs, but entities created from now on (a new parcel's tracker, for example) take the new
  device name as their prefix: give the connection a label that matches the old name ("DHL Germany
  (7c6c9a)") to keep the prefix. This also brings back the entity IDs of the old DHL integration,
  which the DHL and Deutsche Post merge ("DHL & Deutsche Post") had broken.
- **Show in the sidebar** is offered only when the server's address is `https://` or a loopback
  address: the proxied pages run on Home Assistant's own origin, so over plain http on the network
  anyone who can alter that traffic could act in Home Assistant as whoever opens the panel. An
  entry that has the option on with such an address keeps the sidebar item off and shows a repair
  issue; switch to `https://` with Reconfigure, or save the options to drop the setting.
- Each event rebuilds only the parcel it names, and the device and entity registries are only
  walked when a connection's device, the tracked parcels or the order sensors changed: much less
  work for Home Assistant with thousands of parcels.
- A burst of server setting changes reloads everything once (plus once more afterwards), not once
  per change.
- The per-parcel status sensors and courier trackers of releases before 0.2 are removed once, when
  the entry is migrated (config entry version 2.2), instead of being searched for on every update.

### Fixed

- Under the "days" filter, a delivered parcel without a delivery time stayed in the delivered lists
  for ever: its last change stands in for the time now, and without either it counts as old.

## 0.14.3 (2026-12-05)

### Changed

- The sidebar proxy passes a request's own Open Parcels API token through unchanged (the API
  reference's "Try it" with a pasted token), for admins and other users alike; only without one
  does an admin's request carry the integration's token. Only the server's token shape
  (`Bearer opk_…`) passes: Home Assistant's own access tokens and any other `Authorization` stay
  behind as before.

## 0.14.2 (2026-12-04)

### Fixed

- The sidebar panel filled only a strip at the top: it now takes the whole page height. Its
  script address carries the version, so browsers load a changed panel without a cache clear.

## 0.14.1 (2026-12-04)

### Changed

- The sidebar proxy passes each browser's address (as Home Assistant resolved it) to the server in
  `X-Forwarded-For`, instead of every visitor arriving as Home Assistant. The server believes it
  once Home Assistant's address is in its `OPENPARCELS_TRUST_PROXY`; without that nothing changes.

## 0.14.0 (2026-12-04)

Needs an Open Parcels server that takes the `X-Open-Parcels-Base` header (builds since
2026-12-04) for the new option.

### Added

- **Show in the sidebar** option (off by default; not offered for entries the HA app created): the
  server's web UI as a sidebar item for every user, passed through Home Assistant under
  `/api/open_parcels/ui/<entry id>` with the live event stream, so it works remotely while the
  server stays on the LAN. Admins are signed in with the integration's API token; other users see
  the Open Parcels login.

## 0.13.0 (2026-12-03)

Needs an Open Parcels server whose parcels have `orders` (builds since 2026-12-03).

### Added

- `open_parcels_parcel_updated` and `open_parcels_order_updated`: one event for every change, with
  `changes` (`{what: {old, new}}`), so one automation hears of everything, every new tracking step
  included. `parcel_updated` is a device trigger too.

### Changed

- A parcel can carry items of several orders: its `order` attribute is now the list `orders`, and
  every one of those orders counts the parcel.

## 0.12.0 (2026-11-26)

### Changed

- The open-returns sensor's `drop_off` and `cost` attributes and the return bus events word
  drop-off kinds and costs in Home Assistant's language (English or German), like the calendar;
  a language change applies from the next full load.
- The status fixture follows the server's `database.error` code (was `database.detail`).

## 0.11.0 (2026-11-26)

Needs an Open Parcels server whose `GET /inbox-form` lists the inbox's actions (2.0.0-dev
builds with "Read old emails again"); it is read on every load.

### Added

- Inbox actions as buttons: "Read old emails again" on every inbox's device, from
  `GET /api/v1/inbox-form` (inboxes are no carrier, so `GET /carriers` does not list them).

## 0.10.0 (2026-11-26)

Needs an Open Parcels server with imported history (`parcel.imported`, server migration 0030).

### Changed

- Server events marked `imported: true` (what an import job stores, such as Amazon's "Import
  history") update the data but fire no bus event, so imported orders and deliveries never run
  automations; `parcel.imported` reloads the data.

## 0.9.0 (2026-11-26)

Needs an Open Parcels server with connection actions and jobs (it reads `GET /jobs` on every
load).

### Added

- Connection actions: a button per action marked for Home Assistant, and the services
  `open_parcels.run_action` and `open_parcels.cancel_job`.
- `sensor.<device>_job`: the connection's newest job, kept current by the `job.*` live events,
  and the bus events `open_parcels_job_paused` and `open_parcels_job_finished`.

## 0.8.0

Needs an Open Parcels server with connection state reasons (2.0.0-dev builds after server commit `ed2426e`). See
[MIGRATION.md](MIGRATION.md#upgrading-from-07).

### Changed (breaking)

- Connection state sensors: the `detail` attribute is replaced by `state_reason` (a code) and
  `carrier_message` (the provider's or carrier's own words); so is `detail` in the bus event
  `open_parcels_connection_state_changed`.
- `error` of `sensor.open_parcels_last_backup` and `open_parcels_backup_failed` is a code
  (`no_space`, `permission_denied`, `read_only`, `not_a_folder`, `failed`).
- The deliveries calendar builds a return's drop-off and cost lines from `drop_off` and `cost`
  (the server no longer sends English `details`) and writes every title and description line in
  Home Assistant's language (English or German), statuses included.
- Discovery texts name the HA app ("The Open Parcels HA app at … offers its API token").

## 0.7.0

Needs an Open Parcels server with `GET /api/v1/status`, `/api/v1/data/backups` and order totals
(2.0.0-dev or newer). See [MIGRATION.md](MIGRATION.md#upgrading-from-06).

### Added

- `binary_sensor.open_parcels_server_health`: on while the server reports `degraded`, with each
  part's state; re-read after connection changes and backups.
- `sensor.open_parcels_last_backup`: the newest backup's time, result, reason, file and size,
  kept current by the `backup.finished` live event.
- `button.open_parcels_back_up_now` (only with a token that holds the admin scope).
- Bus events `open_parcels_order_created` (an email started an order, with its total) and
  `open_parcels_backup_failed`.
- Order sensors: `order_id`, `order_status` and `total` (from `GET /api/v1/orders`).
