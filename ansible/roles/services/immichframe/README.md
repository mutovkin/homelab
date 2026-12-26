# ImmichFrame

Slideshow server for [Immich](../immich/) (#384). The ImmichFrame app on the photo
frames, and any browser, loads its pictures from here; this server reads them from
Immich with a read-only API key. Runs on n5pro_docker (CT 201) beside Immich and is
proxied as `immichframe.<domain>`.

## What is managed where

| Piece | Where | In the repo |
| ----- | ----- | ----------- |
| Container, port, firewall | this role | yes |
| `Settings.yml` (what the frames show, clock, interval) | `immichframe_general` / `immichframe_accounts` in host_vars | yes |
| Immich API key, frame secret | `vault_immichframe_api_key`, `vault_immichframe_auth_secret` | vaulted |
| Proxy host for `immichframe.<domain>` | NPM's database on eq12_docker | **No.** Created by hand |
| The key itself in Immich | Immich, Account Settings → API Keys | **No.** Created by hand |

## File mode, on purpose

ImmichFrame's default keeps settings in a database edited at `/admin` and imports a
`Settings.yml` only once. This role sets `IMMICHFRAME_CONFIG_SOURCE=file`: the templated
`Settings.yml` is the only source, the admin UI is off, and the config directory is
mounted read-only. Two consequences:

- Settings are read once at startup. The role restarts the container when either config
  file is newer than the container's start time.
- An unknown key stops startup. The deploy then fails at "Wait for ImmichFrame to
  answer"; read `docker logs immichframe`.

Set only keys that differ from upstream. The key list and defaults are in
`docker/Settings.example.yml` of the ImmichFrame repository, at the running version.

## Immich API key

Create it as the Immich user whose library the frames should show, with exactly these
permissions (upstream's list for full functionality; none is a write permission):

`album.read`, `album.statistics`, `asset.read`, `asset.view`, `asset.statistics`,
`face.read`, `memory.read`, `person.read`, `person.statistics`, `tag.read`

It is delivered as `/app/Config/api.key` (`ApiKeyFile`), never as an environment
variable, so it does not appear in `docker inspect`.

## Network and access

- The stack joins `immich_network` as an external network and calls
  `http://immich-server:2283`. It has no network of its own (the n5pro subnet pins are
  full) and needs Immich deployed first; the role asserts the order in `services`.
- Accepted cost of sharing that network: this container, which the reverse proxy
  exposes, can also open connections to `immich-postgres`, `immich-redis` (no
  password) and `immich-machine-learning`, not just `immich-server`. A network holding
  only `immich-server` and `immichframe` would close that; it needs a free subnet and a
  recreate of `immich-server`.
- Port `immichframe_port` (8087) is restricted by `nft_scoped_fw` to
  `immichframe_firewall.always`: the reverse proxy and the operator subnet.
- The picture, calendar and weather routes require the `AuthenticationSecret`
  (`[Authorize]` on those controllers at v1.0.41.0). Display settings (`/api/Config`),
  the version and `/api/Admin/Status` answer without it; none returns a key or secret.
- Enter the secret in the app's authorization-secret field, or in the field the web
  page shows when it gets a 401. `?authsecret=<secret>` in the URL also works but leaves
  the secret in browser history and in the proxy's access log; rotate it if those leak.
  Read the value from `ansible/` with
  `ansible-vault view inventory/host_vars/n5pro_docker/vault.yml`.
- `?client=<name>` gives a frame a name, which the server remembers for that client.

## What the frames show

`immichframe_accounts` is a list. Every entry becomes one ImmichFrame account on the
same Immich user and key, and the frame draws from all of them. The rules below were
read from `ImmichFrame.Core/Helpers/SearchFilters.cs` at v1.0.41.0, not from the docs:

- Inside one entry, `Albums`, `People`, `Tags` and `ShowFavorites` are OR-ed.
- `Rating` is a minimum (1 to 5) and NARROWS the entry, as do the date bounds and
  `ExcludedAlbums`. An entry with only `Rating` searches the whole library.
- So "album A, or anything rated" is two entries, and "album A, rated only" is one.

`Albums` and `People` take Immich UUIDs (the last part of the album's URL). A photo
matched by two entries is simply drawn more often. The frame searches assets, not
stacks, so a rated RAW file and its rated export can both appear.

On n5pro_docker the frames show one entry: album "Edited" with `Rating: 3`, that is
finished exports rated 3 stars or more. A rating-only entry was dropped on 2026-12-25
because RAW and DNG files carry the same stars as their export and made up about 60% of
what it served.

## Proxy host (manual)

In NPM: domain `immichframe.<domain>`, forward `http` to the Docker host on port 8087, the
wildcard certificate, Force SSL, Websockets on.

## What the deploy proves

After the container answers, a probe on the host (reading the secret and key from the
deployed files) checks, and the role asserts:

| Check | Catches | Seen failing |
| ----- | ------- | ------------ |
| Asset list without the secret is 401 | no secret loaded: ImmichFrame then turns auth off | No. Argued from upstream's handler |
| Asset list with the secret is 200 and non-empty | wrong API key, missing list permissions, nothing matches | Yes: bogus key gives 500 |
| One picture fetched through the frame | key without `asset.view` | No |
| Every declared album and person UUID exists in Immich, albums non-empty | a dead entry hiding behind a live one | Yes: unknown album UUID |
| Version is 1.0.41.0 or newer | a release that cannot talk to Immich v4 | No |

Not covered: `Tags` entries (matched by name inside the frame) and whether an entry
narrowed by `Rating` still matches anything.

## Updates

Floating `latest`, watchtower `enable` + `monitor-only`: notified, never auto-updated.
A deploy (`--tags immichframe`) pulls the current release. Immich itself auto-updates
within v4, so a frame that stops working after an Immich update is the cue to redeploy
this role; the asset check above then says whether the new pair works.

| Date | Landed version | Note |
| ---- | -------------- | ---- |
| 2026-12-24 | 1.0.41.0 (`sha256:207b342bdc76`) | First deploy (#384), against Immich v4.0.1 |
