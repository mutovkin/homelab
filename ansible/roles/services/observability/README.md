# Observability Stack

Metrics, logs and dashboards for the homelab, on the VictoriaMetrics ecosystem.
Five containers in one compose project, deployed by Ansible onto **eq12_docker only**.

**Everything here is deployed by the pipeline.** There are no `scp`, `chown` or
`docker compose -f …` steps: the role owns the config files, the deploy dir and the
`.env`, and an ad-hoc change on the host is overwritten by the next run (Critical
Rule 1 in [CLAUDE.md](../../../../CLAUDE.md)). The instructions this file used to
carry did the opposite and are gone.

## Why this stack

- **VictoriaMetrics** (metrics) — Apache 2.0, ~10-20x better compression than
  InfluxDB, single binary, PromQL/MetricsQL. 5-year retention. It also runs a
  native InfluxDB line-protocol listener on `:8089` — **nothing writes to it**;
  see [Home Assistant integration](#home-assistant-integration).
- **VictoriaLogs** (logs) — Apache 2.0, LogsQL, far lighter than Loki. 90-day
  retention.
- **Vector** (log shipper), **Telegraf** (metrics collector), **Grafana** (UI).

Chosen over InfluxDB 3.x (proprietary) and Loki (heavier, weaker full-text search).

## Components and ports

| Service | Published | Auth | Notes |
| ------- | --------- | ---- | ----- |
| victoriametrics | 8428/tcp, **8089/tcp+udp** | `--httpAuth.*` on 8428 only | 8089 = InfluxDB ingest, see [Firewall](#firewall-8089-and-9428) |
| victorialogs | 9428/tcp | `--httpAuth.*` | scratch image — no healthcheck is possible |
| vector | none | — | reads `/var/log` + the docker container log dir |
| telegraf | none | — | writes to VM, holds the docker socket |
| grafana | 3000/tcp | admin user/password | provisioned datasources, dashboards, alerts |

Full port map and conflicts: **[PORT_REFERENCE.md](PORT_REFERENCE.md)**.

The four VM/VL credentials are **mandatory** — an empty `--httpAuth` value means
"auth disabled", not "no password", so `tasks/main.yml` asserts all six credential
vars non-empty before anything is touched (#88), `env.j2` fails the template, and
compose's `${VAR:?}` is the last backstop.

`DOCKER_GID` (telegraf's supplementary group for the docker socket) is **derived at
deploy time** by stat'ing `/var/run/docker.sock` on the target host — 996 on
deb-docker, 990 on n5pro-docker. It is deliberately never defaulted: the old `999`
fallback existed on neither host, so it could only ever hand telegraf a group that
cannot read the socket, silently costing every docker metric (#94). `env.j2` fails
if the stat is undefined and compose uses `${DOCKER_GID:?}`.

## Repo file map

```
roles/services/observability/
├── tasks/main.yml                  firewall → rsyslog stream → data dirs → configs → deploy → restarts
├── tasks/vector-buffer-reset.yml   opt-in, destructive; tagged `never` (see below)
├── templates/env.j2                the .env, templated from vault + host_vars
├── files/compose.yaml              the five services
└── files/data/                     bind-mounted config, rsync'd to {{ data_mount }}
    ├── vector/vector.yaml
    ├── telegraf/telegraf.conf
    └── grafana/
        ├── config/grafana.ini
        ├── dashboards/             hot-reloaded by Grafana, no restart needed
        └── provisioning/
            ├── datasources/datasources.yaml   uids pinned — alerts reference them
            └── alerting/
                ├── ingest-health.yaml          three ingest-stalled rules (#108/#143/#154)
                ├── per-host-ingest-health.yaml per-host shipper rule (#134)
                ├── probe-health.yaml           three http_response rules (#139)
                ├── vector-health.yaml          four Vector internal-metric rules (#151)
                ├── delivery-health.yaml        heartbeat + delivery-failure (#152)
                ├── truenas-health.yaml         NAS thermals, pool/scrub, drive-health, liveness (#174/#176/#183)
                └── retired.yaml                deleteRules: tombstones ONLY, no rules (#220)
                    (contact-points.yaml AND notification-policies.yaml are
                     TEMPLATED, not files here — see templates/*.j2. Both are
                     --exclude'd from the provisioning rsync; see Alerting.)
```

The rsyslog drop-in and its logrotate policy used to live in `files/` here. #134
moved them to the shared **[`roles/rsyslog_structured`](../../rsyslog_structured/README.md)**,
which this role now `include_role`s (before the Vector config copy, as before).
They are host-log plumbing and all four hosts need the identical stream.

## Deploy

```bash
task deploy:service -- --tags observability            # both hosts (only eq12 runs it)
task deploy:service -- --tags observability --limit eq12_docker
task deploy:services -- --check --diff --limit eq12_docker   # dry run first
```

`compose.yaml` bind-mounts config directly from `{{ data_mount }}`, not from the
deploy dir, so the role copies each file there itself. Compose does **not** track
bind-mount *contents*, so a config edit alone would restart nothing — the role pairs
each copy with an explicit restart of the affected container, and does it after the
stack exists so a first deploy works too.

**Config-change flow:** edit the file in this repo → deploy → the role syncs it and
restarts only the containers whose config changed. Grafana *dashboards* are the
exception: Grafana hot-reloads them, so they sync without a restart.

## Data paths and ownership

Everything lives under `{{ data_mount }}` (`/data` on eq12_docker) and survives
container recreation:

| Path | Owner | Contents |
| ---- | ----- | -------- |
| `/data/victoriametrics` | container | the TSDB (5y of metrics) |
| `/data/victorialogs` | container | the log store (90d) |
| `/data/vector` | **root** | `vector.yaml` + `data/` (disk buffer + checkpoints) |
| `/data/telegraf` | root | `telegraf.conf` |
| `/data/grafana` | 472 (grafana) | `data/` (grafana.db), config, dashboards, provisioning |

> **NEVER `chown -R` `/data/vector`.** The buffer under `/data/vector/data` is
> written by the container as **root** and is live state, not scaffolding. The role
> creates these directories and deliberately does not manage their ownership
> recursively; a recursive chown (the old README told you to run one) corrupts the
> buffer's permissions and takes the log pipeline down silently (#109).

## Recovering a wedged Vector buffer

Vector can stop shipping while its container stays `Up` and every deploy stays green
— a full or corrupt disk buffer, or a 401 after an upstream change. Symptoms and the
full runbook:
[docs/solutions/integration-issues/vector-wedged-disk-buffer-reset.md](../../../../docs/solutions/integration-issues/vector-wedged-disk-buffer-reset.md).

The reset is a normal Ansible task, opt-in behind a tag so no ordinary run can
trigger it:

```bash
cd ansible
ansible-playbook playbooks/deploy-services.yml \
  --limit eq12_docker --tags vector_buffer_reset
```

It stops Vector, deletes the **contents** of `/data/vector/data` (never the
directory — it is a bind-mount target), starts Vector, and asserts it is running.
Queued events and the file-source checkpoints are lost; that is the price.

## Alerting

**Thirty-six** provisioned rules (29 `obs-*` + 7 `truenas-*`), all in the
**Observability** folder — count the uids in
`files/data/grafana/provisioning/alerting/` before trusting that number. It has
drifted twice already, each time in the same way: a rule was added and the
spelled-out total was not bumped, so the prose disagreed with the folder. Every
count on this page is a snapshot of that directory, not a fact this file can
enforce — adding a rule means editing the number AND the table in the same change.

#151, #152 and #154 added eight of them (four Vector-health, one docker-ingest
twin, three delivery-path); #174/#176 added the six TrueNAS rules; #178 added
**two**, and the pair is the point. The `host` label reaches VictoriaMetrics by
two INDEPENDENT delivery paths, so a detector on one is blind to the other:
`obs-telegraf-metrics-absent` watches the AGENT path (telegraf's `[agent]
hostname` stops resolving, so the expected series stops) and is the mirror of
`obs-vector-metrics-absent` for the METRICS path, while
`obs-docker-metrics-unlabelled` watches the PER-PLUGIN FILTER path (`taginclude`
strips `host` off every `docker_*` series while `system_uptime` keeps flowing,
perfectly labelled — the state that existed for the whole life of the
deployment). Every other telegraf-fed rule here aggregates the `host` dimension
away, so nothing else can see telegraf alive but stamping the wrong host.

The table below itemises **all thirty-six**. It is what someone consults to
answer "does this signal already have an absence owner?", which is exactly the
question #178 got wrong once — so a rule missing from it is worse than a wrong
total. Routing is no longer "all by email" — see
[Notification channel](#notification-channel).

**Absence ownership, so the table is not read as covering more than it does.**
Absence is deliberately owned exactly once per signal. Every family with its
OWN production mechanism now has an owner; the table records which rule, because
"is this already covered?" is the question #178 got wrong once — so it also has
to record what is **not** individually owned, or it overstates its own coverage.

| signal | absence owner |
| ------ | ------------- |
| `system_uptime` (telegraf AGENT stream) | `obs-telegraf-metrics-absent` |
| `http_response` (probe stream) | `obs-http-probe-absent` |
| `vector_uptime_seconds` | `obs-vector-metrics-absent` |
| `docker_*` | `obs-docker-metrics-absent` (#189) |
| `ping_*` | `obs-ping-metrics-absent` (#189) — anchored on `ping_percent_packet_loss`, see below |
| `rapl_power_watts` | `obs-rapl-power-absent-{eq12,n5pro}` (#194) |
| `rapl_energy_uj` | `obs-rapl-power-absent-{eq12,n5pro}` (#206) — the raw counter rides the SAME printf line as the watts, so a zone emits both fields or neither and the two domain sets cannot diverge; the telegraf role proves both from VictoriaMetrics at deploy time, because the parse and the output path are not covered by that coupling |
| `smart_device_*` | `obs-smart-metrics-absent-{eq12,n5pro}` (#202) — anchored on `smart_device_health_ok`, see below |
| `sensors_temp*` | `obs-sensors-metrics-absent-{eq12,n5pro}` (#202) |
| `acpi_fan_state_*` | `obs-fan-state-absent-eq12` (#202) |
| `http_response` (probe stream) | `obs-http-probe-absent` |
| `truenas_*` (graphite / poller) | `truenas-metrics-absent` / `truenas-poller-absent` |
| **`cpu`, `disk`, `diskio`, `kernel`, `mem`, `processes`, `swap`, `net`, `netstat`, `zfs`** | **not individually owned — see below** |

**Why those last ones have no rule of their own, and what that is worth.** Every
family above them is produced by a mechanism that can fail *on its own*: an
external binary (`smartctl`, `/usr/bin/ping`), a library (`lm-sensors`), a shell
script (`acpi_fan_state.sh`, `rapl_power.sh`), or a socket (`/var/run/docker.sock`).
That is what makes a separate liveness rule necessary — #174's "two delivery
paths need two liveness rules".

The gopsutil-based inputs have no such mechanism: they read `/proc` and `/sys`
in-process, with no external dependency, on the same collection tick and through
the same code path as `[[inputs.system]]` — which *is* owned, by
`obs-telegraf-metrics-absent*`. So they are covered by coupling rather than by a
rule of their own.

**That is a coupling argument, not a proof, and it is written down as such.** The
coupling is strong but not total: `/proc/stat` becoming unreadable would take out
`cpu` while `system_uptime` (from `/proc/uptime`) kept flowing. Nothing here would
see that. It is accepted because the shared failure modes dominate and because
none of these families is read by an alert rule either — but if one of them ever
acquires a consumer, or a real per-input failure is ever observed, it needs an
owner and this row is where to notice that.

`obs-docker-metrics-unlabelled` is **not** the absence owner for `docker_*` — it
catches those series arriving *mislabelled*, and its `noDataState: OK` is correct
precisely because its signal only exists while something is broken. Absence is a
different fault and `obs-docker-metrics-absent` owns it. Per-input death with a
healthy agent is measured here, not hypothetical — `no_new_privs` once stripped
the file capability off `/usr/bin/ping` and eight ping metrics went NO DATA while
the container stayed healthy.

**The ping anchor is the whole design of that rule, and the obvious field is
wrong.** `[[inputs.ping]]` emits nine fields and they do not disappear together:

| field | plugin cannot run | genuine 100% packet loss |
| ----- | ----------------- | ------------------------ |
| `ping_result_code` | **present**, pinned at 2 | **present**, 1 |
| `ping_percent_packet_loss` | absent | **present**, 100 |
| `ping_average_response_ms` and the four other timing fields | absent | absent |

Both columns are measured, not argued. The left one twice over: the #95 incident
recorded beside telegraf's `security_opt` block in `files/compose.yaml`, and a
53-sample window in VictoriaMetrics itself where the retired
`host="homelab-telegraf"` series carried 7391 `result_code` samples against 7338
for the rest. The right one from a disposable `telegraf --test` against
`192.0.2.1` (RFC5737 TEST-NET-1) on 2026-08-25, with `8.8.8.8` in the same run as
a positive control that produced all nine fields.

So an absence rule on `ping_result_code` is a guard that can never fire, and one
on `ping_average_response_ms` would page on every ISP blip while being unable to
tell that apart from a dead plugin. `ping_percent_packet_loss` is the only field
that survives a real outage and disappears only when the plugin cannot execute.
Do not "simplify" that selector — a `ping_.+` regex has the same defect, because
`result_code` matches it.

**The SMART anchor has the same shape, and it is measured too.** Running
`telegraf --test` under `setpriv --reuid=65534` on eq12 (2026-08-25) — the real
failure mode, the unit losing its ambient capabilities so `smartctl` opens the
device and the NVMe admin ioctl is denied — emits exactly this and nothing else:

```
> smart_device,device=nvme0 exit_status=2i
```

One field of fourteen survives, and the `model`/`serial_no` tags go with the
rest. So a presence check over `smart_device_.+` still matches and reports
healthy while the disk data has stopped. That is not hypothetical: the deploy
assert in `roles/telegraf_agent` used that regex until #207, which means it would
have **passed on the capability regression its own `fail_msg` tells you to check**.
The two neighbouring failures are not silent, measured in the same run — a
`smartctl` that runs and fails at `--scan` emits nothing at all, and a *missing*
`smartctl` stops telegraf initialising, which takes out `system_uptime` and pages
via the agent rule.

### Retiring an alert rule (#220)

**Deleting the rule from its YAML does not retire it.** Grafana's file provisioner
reconciles the rules a file *declares* and never removes the ones it stopped
declaring, so a deleted or renamed rule keeps living in Grafana's database, keeps
being evaluated and keeps paging — while git says it is gone and every deploy
stays green. Measured on eq12_docker: three rules dropped from these files
survived both the `delete: true` rsync and a full Grafana restart. A rename leaves
**both** uids firing.

The API cannot fix it either. `DELETE /api/v1/provisioning/alert-rules/<uid>`
returns HTTP 409 `cannot delete with provided provenance '', needs
'classic-file-provisioning'` for a file-provisioned rule, and
`X-Disable-Provenance: true` makes it *worse* — that header is what sets the
provided provenance to `''` and causes the mismatch. It works only on a rule that
was created through the API in the first place.

So, in ONE commit:

1. Delete the rule from its file in `files/data/grafana/provisioning/alerting/`.
2. Append its uid to `alerting/retired.yaml`: `- orgId: 1` / `uid: <uid>`.
3. Deploy. #212's served-set guard asserts served == declared, so a forgotten
   tombstone fails the deploy and names the uid.

Tombstones **stay** — a rebuilt host replays the file from scratch, and an entry
pruned early resurrects the rule. Pruning is a deliberate, separate decision.

### Why every per-family absence rule is `severity: warning` (#189, #194, #202)

The nine per-input absence owners — and the two frozen-counter detectors that
ride the same grading (#206) — are email-only, and the three agent-liveness rules
are `critical`. That split is **derived**, not a default:

- No rule in this folder reads `docker_*`, `ping_*`, `smart_device_*`,
  `sensors_temp*`, `acpi_fan_state_*`, `rapl_power_watts` or `rapl_energy_uj`
  **as data about the machine** — they feed dashboards. The `-absent` and
  `-frozen` rules do query them, and that is not an exception to this claim: they
  read the family only as evidence about the PIPELINE, at the same severity as
  the family's own absence owner (see the health-owner paragraph below). Nothing
  safety-relevant goes blind while one of them fires. That is the same condition
  #193 used to demote `truenas-metrics-absent`.
- The case that *is* worth waking someone — the agent or the whole machine gone —
  is already owned at `critical` by `obs-telegraf-metrics-absent*`.

**It is enforced, not remembered.** `tasks/main.yml` carries a static guard that
fails the deploy if any rule outside the declared owners reads one of those
families, because at that moment the grading becomes false and the owner has to
be re-graded. It parses the rule YAML rather than grepping, since these files
name the families throughout their prose.

**Proving a rule fires WITHOUT paging a human (#206).** A rule nobody has watched
evaluate true is not a guard, but a drill rule that reaches `Alerting` delivers a
fake alert to the operator's real email — the root policy routes everything, and
no label sends an alert nowhere. So a drill must be un-pageable **by
construction**, and there are three tools, best first:

1. `POST /api/v1/eval` with the rule's own `data`/`condition` — Grafana's
   condition evaluator, nothing scheduled, nothing notifiable. It returns the
   reduced value and the condition result (`C: 1` = would fire). This is how
   #206's detector was shown to fire on a frozen counter *and* stay quiet on both
   live hosts, in one table, with zero delivery risk.
2. A scheduled drill rule created `isPaused: true`, or with a `for:` longer than
   the drill's own life (`for: 1h` for a 3-minute observation) — the condition
   still evaluates and the state still moves to `pending`, which never notifies.
3. Never: unpausing a drill rule with a real `for` and watching it fire.

Feed drill data under a **synthetic host label** (`rapl-freeze-drill-206`), never
a real host's, and delete both the series
(`POST /api/v1/admin/tsdb/delete_series`) and the rule afterwards. **Deleting the
rule must be an explicit API `DELETE`** — Grafana's file provisioner never
removes a rule its file stops declaring (#220), so a drill rule left behind is
served forever.

**Why `obs-rapl-power-frozen-*` counts as an owner and not a consumer (#206).**
It reads `rapl_power_watts`, so the guard would flag it — and the grading it
protects is not violated: a frozen-counter rule is a second *health* owner of the
same family, at the same severity, and its whole blind spot (the family gone) is
the sibling `-absent` rule's *firing* condition, which is why it carries
`noDataState: OK`. It never reads the value as data about the machine, only as a
statement about the pipeline. The guard's owner derivation therefore admits
`-frozen` beside `-absent`; a rule that consumes one of these families to decide
something about the *hardware* — an `obs-sensors-temp-high` — still lands in the
consumer half, where it belongs.

**The accepted cost, as arithmetic.** When a whole agent dies its liveness rule
*and* every family rule for that host fire together — for eq12 that is one page
plus four emails, batched at `group_interval: 5m`. Suppressing the family rules
in that case was considered and is **not implementable** in this rule shape:
`count(family) and on() count(system_uptime{...})` returns an empty result when
the agent is dead, which is NoData, which `noDataState: Alerting` fires on
anyway. Making it work would need `noDataState: OK`, which destroys the family
rule's own absence detection. The two are mutually exclusive, so the co-fire is
accepted and the severity split is what keeps it cheap. Merging the families into
one rule per host would fix the count and produce a `[FIRING:4]` naming none of
them — the #188 defect.

| uid | rule | fires when | noData |
| --- | ---- | ---------- | ------ |
| `obs-log-ingest-stalled` | VictoriaLogs ingest stalled | `_time:5m \| count()` < 1, `for: 10m` | **Alerting** |
| `obs-host-log-ingest-stalled` | Host log ingest stalled (fleet-wide) | `_time:10m source:host \| count()` < 1, `for: 10m` | **Alerting** |
| `obs-docker-log-ingest-stalled` | Docker log ingest stalled (#154) | `_time:10m source:docker \| count()` < 1, `for: 10m` | **Alerting** |
| `obs-host-log-ingest-stalled-per-host` | A host stopped shipping logs | `_time:24h source:host "homelab-heartbeat" \| stats by (hostname) count() if (_time:20m)` < 1, `for: 5m` | OK |
| `obs-http-probe-failing` | HTTP probe failing | `max by (server, check_type) (http_response_result_code)` > 0, `for: 5m` | OK |
| `obs-http-probe-bad-status` | HTTP probe returning a bad status | `max by (server, check_type) (http_response_http_response_code)` outside 200-399, `for: 5m` | OK |
| `obs-http-probe-absent` | HTTP probe stopped reporting | `min by (server, check_type) (lag(http_response_result_code[24h]))` > 600, `for: 5m` | **Alerting** |
| `obs-vector-discarding-events` | Vector is discarding events (#151, #217) | `sum by (host, component_id, intentional) (increase(vector_component_discarded_events_total[15m]))` > 0, `for: 0s` | OK |
| `obs-vector-component-errors` | Vector component errors (#151, #217) | `sum by (host, component_id, error_type) (increase(vector_component_errors_total[15m]))` > 0, `for: 0s` | OK |
| `obs-vector-metrics-absent` | Vector metrics export stopped (#151, #160) | `min by (host) (lag(vector_uptime_seconds[24h]))` > 600, `for: 5m` | **Alerting** |
| `obs-vector-buffer-filling` | Vector disk buffer filling (#151, #216, #217) | `max by (host, component_id) (vector_buffer_size_bytes)` > 128MiB, `for: 15m` | OK |
| `obs-telegraf-metrics-absent` | Telegraf metrics stopped arriving for eq12_docker (#178) | `min by (host) (lag(system_uptime{host="eq12_docker"}[24h]))` > 600, `for: 5m` | **Alerting** |
| `obs-docker-metrics-unlabelled` | Docker metrics have lost their host label (#178) | `count({__name__=~"docker_.+", host=""})` > 0, `for: 5m` | OK |
| `obs-docker-metrics-absent` | Docker metrics stopped arriving for eq12_docker (#189) | `count by (host) (last_over_time(docker_n_containers{host="eq12_docker"}[10m]))` < 1, `for: 5m` | **Alerting** |
| `obs-ping-metrics-absent` | Ping metrics stopped arriving for eq12_docker (#189) | `count by (host) (last_over_time(ping_percent_packet_loss{host="eq12_docker"}[10m]))` < 2, `for: 5m` | **Alerting** |
| `obs-telegraf-metrics-absent-eq12` | Telegraf metrics stopped arriving for eq12 (#186) | `min by (host) (lag(system_uptime{host="eq12"}[24h]))` > 600, `for: 5m` | **Alerting** |
| `obs-telegraf-metrics-absent-n5pro` | Telegraf metrics stopped arriving for n5pro (#186) | `min by (host) (lag(system_uptime{host="n5pro"}[24h]))` > 600, `for: 5m` | **Alerting** |
| `obs-rapl-power-absent-eq12` | RAPL power domains stopped arriving for eq12 (#194) | `count by (host) (last_over_time(rapl_power_watts{host="eq12"}[10m]))` < 3, `for: 5m` | **Alerting** |
| `obs-rapl-power-absent-n5pro` | RAPL power domains stopped arriving for n5pro (#194) | `count by (host) (last_over_time(rapl_power_watts{host="n5pro"}[10m]))` < 1, `for: 5m` | **Alerting** |
| `obs-rapl-power-frozen-eq12` | RAPL package power frozen at zero for eq12 (#206) | `max_over_time(rapl_power_watts{host="eq12",domain="package-0"}[6h])` < 0.001, `for: 5m` | OK |
| `obs-rapl-power-frozen-n5pro` | RAPL package power frozen at zero for n5pro (#206) | `max_over_time(rapl_power_watts{host="n5pro",domain="package-0"}[6h])` < 0.001, `for: 5m` | OK |
| `obs-smart-metrics-absent-eq12` | SMART attributes stopped arriving for eq12 (#202) | `count by (host) (last_over_time(smart_device_health_ok{host="eq12"}[10m]))` < 1, `for: 5m` | **Alerting** |
| `obs-smart-metrics-absent-n5pro` | SMART attributes stopped arriving for n5pro (#202) | `count by (host) (last_over_time(smart_device_health_ok{host="n5pro"}[10m]))` < 1, `for: 5m` | **Alerting** |
| `obs-sensors-metrics-absent-eq12` | Sensor temperatures stopped arriving for eq12 (#202) | `count by (host) (last_over_time({__name__=~"sensors_temp[0-9]+_input", host="eq12"}[10m]))` < 7, `for: 5m` | **Alerting** |
| `obs-sensors-metrics-absent-n5pro` | Sensor temperatures stopped arriving for n5pro (#202) | `count by (host) (last_over_time({__name__=~"sensors_temp[0-9]+_input", host="n5pro"}[10m]))` < 9, `for: 5m` | **Alerting** |
| `obs-fan-state-absent-eq12` | ACPI fan state stopped arriving for eq12 (#202) | `count by (host) (last_over_time(acpi_fan_state_state{host="eq12"}[10m]))` < 5, `for: 5m` | **Alerting** |
| `obs-alert-delivery-heartbeat` | Alert delivery heartbeat (#152) | `vector(1)` > 0 — **always**, by design | **Alerting** |
| `obs-alert-delivery-failing` | Alert notification delivery failing (#152) | `sum by (integration) (increase(grafana_alerting_notifications_failed_total[15m]))` > 0, `for: 0s` | OK |
| `obs-alert-delivery-telemetry-absent` | Alert delivery telemetry stopped (#152) | `min(lag(grafana_alerting_alertmanager_receivers[24h]))` > 600, `for: 5m` | **Alerting** |
| `truenas-hdd-temp-warning` | TrueNAS HDD temperature above 47C (#176, repointed #174) | `max by (devname) (last_over_time(truenas_disk_temperature_celsius{host="truenas", media="hdd"}[10m]))` > 47, `for: 0s` | OK |
| `truenas-hdd-temp-critical` | TrueNAS HDD temperature above 52C (#176, repointed #174) | `max by (devname) (last_over_time(truenas_disk_temperature_celsius{host="truenas", media="hdd"}[10m]))` > 52, `for: 0s` | OK |
| `truenas-metrics-absent` | TrueNAS graphite stream stopped (#176) | `count(last_over_time(truenas_arcstats_size_size{host="truenas"}[10m]))` < 1, `for: 10m` | **Alerting** |
| `truenas-poller-absent` | TrueNAS API poller has stopped (#174) | `count(last_over_time(truenas_poller_up{host="truenas"}[10m]))` < 1, `for: 10m` | **Alerting** |
| `truenas-pool-degraded` | TrueNAS pool is not healthy (#174) | `min by (pool) (truenas_pool_healthy{host="truenas"})` < 1, `for: 0s` | OK |
| `truenas-scrub-overdue` | TrueNAS pool scrub is overdue (#174) | `max by (pool) (truenas_pool_scrub_age_seconds{host="truenas"})` > 3024000 (35d), `for: 1h` | OK |
| `truenas-smart-degradation` | TrueNAS middleware reports a drive-health (SMART) alert (#183) | `max by (klass) (last_over_time(truenas_alert_active{host="truenas"}[10m]))` > 0, `for: 0s` | OK |

`execErrState: Alerting` on all thirty-six — a datasource that cannot be reached
is not evidence of health. Counted, not assumed: 36 uids and 36
`execErrState: Alerting` lines across the seven files in `alerting/`, with no
other value present.

### Why so many of the new rules are `noDataState: OK` (#151, #152)

Not a uniform default, and not laziness. Two reasons, and the second is the
non-obvious one.

**Absence must be owned exactly once**, or one dead component pages three times.
`obs-vector-metrics-absent` owns absence for the whole `vector_*` family;
`obs-alert-delivery-heartbeat` owns it for the delivery path.

Since #160 that rule groups **`by (host)`**, and that is not cosmetic labelling: a
bare `min` collapses every exporter into ONE value, so the healthiest host sets the
result and a single quiet agent is masked by its peers. That was correct while the
container was the only exporter; with four it would report Normal while one was
dead.

And **a Prometheus counter does not exist until something increments it**. Measured
on the live Grafana before these rules were written:
`grafana_alerting_notifications_total{integration="email"}` is present,
`grafana_alerting_notifications_failed_total` is **not present at all** — because
nothing has ever failed to send. Same for Vector's discard and error counters on a
healthy pipeline. `noDataState: Alerting` on those would page continuously, in
perfect health, from the moment the file lands. That is the same false-alarm shape
#134 shipped twice, and it is why the two Vector counter rules and
`obs-alert-delivery-failing` are OK on NoData while the absence owners are not.

### Vector's own health (#151)

Everything else in this stack detects only **total** absence. The ingest-stalled
rules count rows; the role's deploy-time assert waits for one marker to come back
out of VictoriaLogs. All of them are satisfied by a pipeline that is dropping half
its events — a remap abort, a stalled sink, a sink rejecting a subset. #143 replaced
Vector's fallible `!` coercions with defaulted forms precisely because an abort
drops the event with no dead-letter and no counter; that mitigation was blind by
construction until these metrics existed.

`vector.yaml` now carries an `internal_metrics` source (60s — these land in a
5y-retention TSDB, per-second scrapes of hundreds of series buy nothing) and a
`prometheus_remote_write` sink to the same VictoriaMetrics endpoint telegraf
already writes to.

**Fleet-wide since #160.** #151 scoped this to the container, so these four rules
covered `eq12_docker` and nothing else. `roles/vector_agent` now renders the same
source and sink on `eq12`, `n5pro` and `n5pro_docker`, which write to `:8428` over
the LAN — so all four hosts are covered. #160 needed no rule change beyond the `by (host)`
above, because the other three aggregated `by (component_id)` with no host
selector and the extra instances simply joined the existing series — which is
exactly the blindness #216 measured. **#217 regrouped all four rules
`by (host, ...)`**, so each instance is evaluated on its own and each alert names
its machine — but note what that does and does not fix: it buys per-host
evaluation and attribution, not detection. These rules are `noDataState: OK`, so a
host whose series stops still resolves to Normal silently; per-host absence for
`vector_buffer_size_bytes` is unowned and tracked in #222. Two things travel with it: `vault_vm_auth_*` moved to
`group_vars/all/vault.yml` (host_vars are invisible to other hosts) and the three
agent IPs were added to the `:8428` nftables allowlist — without that grant the
writes are dropped at the firewall with no application-level error. The sink sets
`healthcheck.enabled: false` because VictoriaMetrics answers the remote-write path
with `204 No Content` while Vector's probe expects `200`, which logged a
`Healthcheck failed` ERROR on every start while the sink worked perfectly.

**Which counter covers what is not the obvious split, and it was measured on
0.57.0 rather than assumed** (both counters are absent in health, so they were
forced on a throwaway container):

| counter | covers |
| ------- | ------ |
| `vector_component_errors_total` | sink errors including **auth failures** — the exact signature of the ~30-day silent 401 ([vector-057](../../../../docs/solutions/integration-issues/vector-057-silent-log-pipeline-failure.md)) — **and VRL remap aborts** (`error_type=conversion_failed`, `stage=processing`) |
| `vector_component_discarded_events_total` | the #153 throttle engaging (`component_id=throttle_vector_own`, `intentional=true`), or a sink dropping a batch. **Not** a full buffer — this sink is `when_full: block`, so a full buffer back-pressures and stalls the sources instead of discarding; only `drop_newest` discards, and nothing here uses it |

The surprise is in the first row: **a remap abort does NOT increment the
discarded-events counter.** An aborted remap drops the event with no dead-letter
(`drop_on_abort` defaults true, nothing is rerouted), and `component_errors_total`
is the only counter that sees it — so `obs-vector-component-errors`, not
`obs-vector-discarding-events`, is what covers the silent-abort hazard #143 left
behind. Do not read a quiet discard counter as proof nothing is being dropped.

The discard series also carries an `intentional` tag — true for a throttle, false
for real loss — which answers "is this the flood bound or is this data loss?"
faster than any log.

Two couplings that nothing enforces, so both ends say so:

- The `vector_` prefix is Vector's default namespace for that sink. Vector has
  renamed internal metrics across releases (#151 says so), so a version bump means
  **re-checking** the four names in `vector-health.yaml` against
  `/api/v1/label/__name__/values`, not assuming them.
- `obs-vector-buffer-filling`'s threshold `134217728` is exactly **128 MiB**,
  i.e. half of a true 256 MiB, against `vector.yaml`'s `buffer.max_size` of
  `268435488` — which is *not* 256 MiB but 16 bytes over it, so the threshold is
  ~49.99999%, not 50%. Nothing turns on the rounding and the live `max_size` is
  deliberately left alone (changing it would resize the on-disk buffer), but the
  two numbers are coupled by hand: change both together.

### The two-rule split for log ingest, and why the per-host query looks odd (#134)

`obs-host-log-ingest-stalled` counts host records **across the whole fleet**.
eq12_docker alone contributes on the order of a thousand records per fifteen
minutes, so a hypervisor's shipper can die completely and that rule stays Normal
forever. That is why `obs-host-log-ingest-stalled-per-host` exists: the fleet-wide
rule owns **total** absence, the per-host rule owns **partial** absence.

Hence the `noData` column: the per-host rule is `noDataState: OK`, because absence
is owned by exactly one rule and one dead VictoriaLogs must not fire both.

**The naive per-host query cannot work**, and this is the same defect review caught
in #139's `[1h]` lookbehind. Written the obvious way —
`_time:15m source:host | stats by (hostname) count()` — a host that stopped
shipping produces **no row at all**, so its alert instance vanishes, Grafana marks
it stale and *resolves* the alert. It would fire for one evaluation and then
declare the dead host healthy.

The working form keeps a 24 h outer window and counts recency inside it. **The
deployed expression is:**

```
_time:24h source:host "homelab-heartbeat" | stats by (hostname) count() if (_time:20m) as recent
```

Two independent things are load-bearing there, and the sections below cover them in
turn: the **24 h outer window** (why the naive query cannot work) and the
**`"homelab-heartbeat"` filter** (what is actually counted). Dropping either one
breaks the rule in a different way.

#### The outer window

A dead shipper is still in the 24 h window, so it returns a row with `recent = 0` —
which a `< 1` threshold can fire on. Measured 2026-08-19 against the live
VictoriaLogs, running that shape and then the naive form as a control. The **pair**
is the proof; neither line means much on its own:

```
Q1 — the deployed shape, measured here with a 15m inner clause (the deployed expr
     uses 20m; the point of the control is the OUTER window, not the inner)
_time:24h source:host | stats by (hostname) count() if (_time:15m) as recent
  {"hostname":"d7d7d4e8c59e","recent":"0"}    <- stopped, and STILL RETURNED
  {"hostname":"eq12_docker","recent":"116"}   <- alive

Q3 — the naive form, as a control
_time:15m source:host | stats by (hostname) count() as rows
  {"hostname":"eq12_docker","rows":"116"}     <- the dead host is simply GONE
```

Q1 emits the zero-count group; Q3 drops the series entirely. That difference is the
whole reason the 24 h outer window is load-bearing.

**These two queries predate the heartbeat filter and are reproduced as they were
run** — they were measured to settle the outer-window question, and they settle it
regardless of what the inner filter counts. Adding `"homelab-heartbeat"` narrows
which records are counted; it does not change the fact that Q3's shape drops a dead
host's series entirely.

#### What it counts: the heartbeat, not incidental traffic

The `"homelab-heartbeat"` filter is the difference between this rule working and
this rule paging all night, and it is **not** an optimisation that can be dropped
for brevity.

An earlier draft counted ANY `source:host` record in a 15-minute window. Measured
2026-08-20, host logs here arrive in **bursts** with long silences between them —
one 10 m bucket held 1288 records, another held 1 — so "no records" is the *normal*
state of a healthy host, not a stall:

| host | empty 10 m windows | empty 15 m | max gap |
| ---- | ------------------ | ---------- | ------- |
| `eq12_docker` | 66.2% | 57.5% | 3600.0 s |
| `eq12` | 39.7% | 33.8% | 3600.0 s |
| `n5pro` | 0.0% | 0.0% | 448 s |
| `n5pro_docker` | 0.0% | 0.0% | 396 s |

A 15 m clause maps to 33.8% empty on `eq12` — a third of its life firing on a
healthy hypervisor. Two things that look like fixes and are not: **widening the
window** (the max gap is *exactly* 3600.0 s, which is one incidental hourly event
holding it open, not headroom) and **per-host tuning** (burstiness does not track
volume — the busiest host is the worst offender).

So the rule does not ask "did anything arrive". It asks "did the beat arrive":
`roles/rsyslog_structured` emits `homelab-heartbeat <inventory_hostname>` every
5 minutes on every host, through the same `*.*` selector and the same
`structured.log` that every real host log line travels. 20 m is four consecutive
missed beats. Absence becomes a **fact** rather than an ambiguity, and it needs no
per-host tuning because the signal is identical on a busy container host and an
idle hypervisor.

> **One contract in two files.** The marker string in the rule and
> `vector_heartbeat_marker` in `roles/rsyslog_structured/defaults/main.yml` must
> match. If they drift apart, every host reads as dead — and nothing but the role's
> own end-to-end probe would notice.

The `victoriametrics-logs-datasource` plugin returns this as a **multi-series**
frame — one frame per hostname, carrying `hostname` as a field label — so Grafana
produces one alert instance per host and the notification names which one.
Confirmed empirically through `POST /api/ds/query`, not read off a doc page.

**Adding a host to the fleet needs no rule edit.** There is deliberately no
`hostname:` matcher, the same property #139 established for the probe rules.

The 24 h window cuts both ways, and both sides are real:

- **A retired hostname keeps alerting for up to 24 h.** The mirror of
  `obs-http-probe-absent`'s cost, accepted for the same reason — a shipper dead
  longer than a day has already paged and been ignored, and `7d` would be alert
  fatigue after an intentional decommission.
- **A host with no rows in the window is invisible, and that is the dangerous
  half.** No rows → no series → no instance → **silence**. That covers a host that
  has never shipped (freshly built, rebuilt guest, reverted deploy) *and* a host
  dead for more than 24 h, whose series ages out and whose alert goes quiet again.
  Worse, at the 24 h boundary Grafana sends a **resolved** notification for a host
  that is still dead. `roles/vector_agent`'s deploy-time ingest assert covers the
  never-shipped case **at deploy time only** — it proves the host shipped once, not
  that it still is. Closing this needs a rule driven by an *expected-hosts list*
  rather than by observed series, which gives up the "no rule edit per host"
  property above; it is a tracked follow-up, and widening the window only moves the
  boundary.

**Absence is owned by exactly one RULE — which is not the same as one email.**
`obs-http-probe-absent` owns it: its query returns a row for every probe seen in the
last 24 hours, so an empty result means not one probe has reported in a day —
telegraf or its write path is dead. The two threshold rules therefore use
`noDataState: OK`; if they alerted on NoData too, one dead telegraf would fire three
rules instead of one.
Per *incident*, though, a dead telegraf sends **one email per probed target** —
four today — then four resolved notices, because `server` is in the root policy's
`group_by`. That is deliberate: two different services failing must be two
notifications, not one merged digest whose subject names only the first. The cost is
paid when the common cause is telegraf itself.

**Adding a probe needs no rule edit.** The probe rules carry no `server` matcher —
they aggregate `by (server, check_type)`. Add a URL to `[[inputs.http_response]]` in
`files/data/telegraf/telegraf.conf` and it becomes its own alert instance on the
next collection. Never write a `server=` matcher into those queries; that property
is the point (#139).

Detection latency: ~5 min for a failing probe (1 m interval x `for: 5m`), ~15 min
for one that goes silent (600 s of `lag` plus `for: 5m`).

The `[24h]` lookbehind on the absence rule is load-bearing and was `[1h]` until
review caught it: a series with no sample inside the lookbehind is not returned at
all, so with `[1h]` a dead probe was alertable only between 10 and 60 minutes of
silence — past an hour its instance vanished, Grafana marked it stale and
**resolved** the alert. Partial absence (one target dead, the rest healthy) is the
likely case and had no coverage at all past an hour; `noDataState: Alerting` only
catches *total* absence. Proven against the retired `http://searxng:8080` probe from
#94, which `lag[1h]` cannot see and `lag[24h]` can.
The deliberate cost: **removing a URL from `telegraf.conf` alerts for up to 24 h
afterwards** (two emails at `repeat_interval: 12h`). `[7d]` was rejected — a week of
firing after an intentional removal is alert fatigue, and a probe dead for more than
a day has already paged and been ignored.

### Notification channel

The root notification policy (`provisioning/alerting/notification-policies.yaml`)
routes **everything in the org** — not just this folder — to the `homelab-email`
contact point, which is templated by `templates/grafana-contact-points.yaml.j2`
because its address is a vault value. A `policies:` entry with no `routes:` IS the
root route, so every rule in every folder inherits it, including #108's. That is the
intent; adding a folder matcher to "scope" it would orphan every rule outside this
folder back to Grafana's stub receiver.

That contact point and Grafana's `GF_SMTP_*` settings reuse the host's **shared
Gmail relay** — the `vault_watchtower_email_*` vars, the same relay watchtower
sends release notifications through. Deliberate: it is the one SMTP path this CT
has and it is already proven to deliver from here; a second copy of the same Gmail
app password would rot independently. The coupling is enforced, not just
documented — all six var names are in the credential assert at the top of
`tasks/main.yml`, so renaming one fails the play by name instead of producing a
silent no-send.

Two mechanical consequences, both of which have bitten this repo's shape before:

- `Deploy Grafana provisioning` runs `synchronize` with `delete: true` over that
  directory, so it carries `--exclude=alerting/contact-points.yaml` **and, since
  #152, `--exclude=alerting/notification-policies.yaml`**. Remove either exclude
  and the rsync deletes the templated file every run, the template writes it back,
  and Grafana restarts on every deploy forever.
- A provisioned root policy and provisioned contact points are **read-only in the
  Grafana UI**. Routing changes go in these files.

#### The second channel, and why one channel is not a control (#152)

Until #152 there was exactly one channel and **nothing watched it**. If the Gmail
app password were revoked or rotated, if Google blocked the sender, or if egress to
587 were filtered, every alert in the stack would fail silently into
`docker logs grafana` — including `obs-log-ingest-stalled` and
`obs-host-log-ingest-stalled`, whose entire job is reporting that the log pipeline
is dead. The primary signal and its watchdog go quiet at the same moment.

The obvious fix cannot stand alone: **a rule that emails you to say email is broken
is not a control.** So the load-bearing half is a second, independent channel.

`observability_alert_telegram` (role default `false`, **`true` on eq12_docker**)
gates everything Telegram-shaped. False, delivery is email-only — the same
*channel coverage* #139 shipped, though not the same routing tree, since the
flag-false render still carries the heartbeat, thermal and severity routes (#152,
#176). So this role
still deploys on a host whose vault has no Telegram keys. True, it
requires `vault_grafana_telegram_bot_token` and `vault_grafana_telegram_chat_id`,
both asserted BY NAME at the top of the play — a blank key fails the deploy loudly
rather than provisioning a contact point that can never send. (The chat id is
stored as a **quoted string** on purpose: unquoted it parses as an integer and
Grafana's contact point wants the textual form.)

Three receivers and a five-route tree, order-sensitive (first match wins, no
`continue` anywhere):

| route matcher | receiver | channels | why |
| ------------- | -------- | -------- | --- |
| `channel = telegram-only` **and** `integration = telegram` | `homelab-email` | email | a **Telegram** delivery failure must not be reported by Telegram. More specific, so it goes FIRST |
| `channel = telegram-only` | `homelab-telegram` | Telegram | everything else carrying that label (in practice `integration = email`). Second of the pair, and must stay second — promoted, it would swallow the Telegram case |
| `heartbeat = true` | `homelab-critical` | email + Telegram, `repeat_interval: 24h` | the dead-man's switch, below |
| `component = nas-thermal` **and** `severity = warning` | `homelab-critical` | email + Telegram | thermal warnings page immediately despite warning severity (#176) — the matcher is the **component**, so no other warning is promoted. It cannot collide with the row below: that one needs `severity = critical` |
| `severity = critical` | `homelab-critical` | email + Telegram | critical rules page on both |
| *(root, no matcher)* | `homelab-email` | email | everything else, unchanged from #139 |

The `channel = telegram-only` label reads as **"route me off the failing
channel"**, not "always Telegram" — the name is historical, from before the
mirrored pair existed. The principle is symmetric: an alert reporting that a
channel failed must not travel by that channel, in *either* direction. Without the
first row, a "Telegram is broken" page would have gone out over Telegram —
reintroducing, for the Telegram half, exactly the defect #152 removed for the
email half.

`homelab-critical` **degrades to email-only** when the flag is false, which is why
the heartbeat, thermal and severity routes render unconditionally: a route pointing at a
receiver that does not exist is a **fatal** Grafana provisioning error, and this
shape means they can never dangle as the flag flips. The two `telegram-only` rows
are not rendered at all in that state, so `obs-alert-delivery-failing` is caught by
the `severity = critical` route and arrives by email — including when email is what
failed. That is the irreducible single-channel gap, and it is the reason the flag is
not meant to stay false. (`homelab-email` is unconditional, so the first row is safe
to render whenever the block is rendered at all.)

**Three rules, because each covers a failure the other two cannot see.**
`obs-alert-delivery-failing` catches "Grafana tried and the send failed".
`obs-alert-delivery-telemetry-absent` catches "the telemetry died, so the first
rule is blind" — without it, a dead telegraf or a `fieldpass` that stops matching
after a Grafana metric rename leaves the failure rule permanently NoData → **OK**:
a rule that cannot fire, reporting Normal.

> **The obvious series for that rule does not work, and finding out why is the
> most useful thing in this section.** The natural choice is
> `lag(grafana_alerting_notifications_total[24h])`, on the reasoning that telegraf
> writes it every 60s whether or not it increments. Telegraf can only write what
> Grafana *exports*, and Grafana exports that counter **only transiently**, around
> the time notifications are actually sent. Measured: sampled every 30s for 4.5
> minutes on a healthy idle instance, `grafana_alerting_notifications_total` was
> absent from **every** sample, while `grafana_alerting_alertmanager_receivers`
> and `grafana_alerting_active_configurations` were present in all of them; in
> VictoriaMetrics the notifications series exists for about six minutes after a
> notification and then vanishes for the rest of a completely healthy hour. An
> absence rule on it would fire forever — the third instance of the category error
> this repo has already shipped twice.
>
> A trap inside the trap: an instant query issued *within five minutes* of the
> last sample still returns it, because that is VictoriaMetrics' default lookback,
> and the result is stamped with the *query* time rather than the sample's. A
> vanished series looks alive for five more minutes — long enough to "confirm" it
> during a deploy and be wrong. The general rule and its measurements live in
> [docs/solutions/conventions/instant-query-cannot-prove-a-series-is-live.md](../../../../docs/solutions/conventions/instant-query-cannot-prove-a-series-is-live.md);
> choosing a series that can carry an absence rule at all is
> [absence-alerts-need-a-continuously-exported-sentinel.md](../../../../docs/solutions/conventions/absence-alerts-need-a-continuously-exported-sentinel.md).

So the rule watches `grafana_alerting_alertmanager_receivers`, which Grafana
exports for its whole process lifetime and which travels the identical path
(grafana `/metrics` → telegraf → VictoriaMetrics). Its *value* is a bonus signal:
`state="active"` should equal the number of provisioned receivers. Its
`noDataState: Alerting` is genuinely false-alarm-free on that series, which it
would not have been on the counter — and it must stay inside telegraf's
`fieldpass`, which is a hand-coupled pair called out in both files.

The heartbeat still matters to this rule, but not as a dependency: it is what
guarantees the *notifications* counter appears at least once a day, which is what
makes `obs-alert-delivery-failing` able to observe a failure at all.

**`obs-alert-delivery-heartbeat` is supposed to fire forever.** It is not broken. It
is a dead-man's switch: one notification per channel per 24 hours, so a channel
going quiet for more than a day is that channel's failure signal — and noticing it
costs nothing from the broken channel. A counter cannot cover this case (Grafana can
believe it delivered), which is why the heartbeat exists alongside
`obs-alert-delivery-failing` rather than instead of it. Same principle as #134's
host-log heartbeat, one layer up: absence of incidental traffic proves nothing, so
make the signal deliberate. Do not "fix" it by making it resolve, and do not silence
it — silencing removes the only control that does not depend on the channel it tests.

#### Drilling the delivery chain (done once, 2026-08-22 — repeat after changing routing)

Config that validates is not delivery that works, so the whole chain was exercised
once against a real failure: **broken send → Grafana counter → telegraf scrape →
VictoriaMetrics → rule fires → route → message on the *other* channel.**

The recipe, and the two dead ends that are worth knowing before you repeat it:

1. Deploy with `-e vault_watchtower_email_server=smtp.invalid`, scoped
   `--tags observability` so only Grafana's `.env` moves (watchtower's own config
   is not in that play).
2. **A restart alone does not produce a notification.** Grafana persists alert
   state across restarts, and `repeat_interval` (24h on the heartbeat route)
   suppresses a re-send for an instance that has already notified. Eight minutes of
   polling after the broken deploy showed nothing at all.
3. **Grafana's per-receiver test endpoint does not move the counters.** It reports
   the send accurately — `status: failure` in 50 ms against `smtp.invalid`,
   `status: success` in 1.2 s against the real relay — but it bypasses the
   notification pipeline, so `grafana_alerting_notifications_*` never changes. It
   is a good SMTP check and a useless delivery-monitoring check, which is a second
   reason not to build anything on it (the first is in
   [grafana-alerting-provisioned-but-undeliverable](../../../../docs/solutions/integration-issues/grafana-alerting-provisioned-but-undeliverable.md)).
   Note the endpoint name is the **unpadded** base64 of the receiver title —
   `homelab-email` → `aG9tZWxhYi1lbWFpbA`, no `==`, or it 404s.
4. What works: force a **new alert instance**, by adding a temporary label to the
   heartbeat rule (its labels are its identity, so a new label is a new instance
   with no notification history). Apply, then watch.

Measured result, with email broken and Telegram live throughout:

```
06:32  grafana  notifications_failed_total{email}=1  notifications_total{telegram}=1
06:34  VM       failed_total{email}=1                      (scrape + remote write)
06:37  rule     obs-alert-delivery-failing = firing        (VM -> rule)
06:37  grafana  notifications_total{telegram}=1 -> 3       (routed to the OTHER channel)
```

Restore by re-deploying without the override; prove it, do not assume it — a test
send returned `success` in 1.2 s (a real Gmail round trip) and the next heartbeat
notification incremented `{email}` again with no new `failed_total`. The
delivery-failing rule keeps firing for up to 15 minutes afterwards, because that is
its `increase()` window, and then resolves itself.

Telegraf scrapes Grafana's `/metrics` for the delivery counters (nothing did
before). Two measured facts live in `telegraf.conf` because both are traps:
`metric_version` 1 and 2 produce the *reverse* of the obvious shapes, and the
`*pass` filters match the **measurement** name — which under `metric_version = 2`
is the literal string `prometheus` for every metric, so `namepass` matches nothing
and the input silently yields **zero** metrics. It must be `fieldpass`. Filtering
itself is not optional: Grafana exposes 505 metric names / 3615 series into a
5-year-retention TSDB.

Datasource **uids are pinned** in `provisioning/datasources/datasources.yaml`
because alert rules reference datasources by uid, never by name. Those strings are
identities: changing one re-points every dashboard and alert that uses it.

> `http://grafana:3000` reports **301**, and 301 is inside the accepted range on
> purpose: `grafana.ini` sets `enforce_domain = true`, so every request that does
> not use the configured domain is redirected. Do not "fix" the bad-status rule by
> narrowing it to 2xx. The same setting means every Grafana **API** call by IP must
> send `-H 'Host: grafana.<domain>'` (`/api/health` is exempt, which is why the
> role's readiness gate works without it).

## Firewall (:8089 and :9428)

### Port manifest — what is governed, what is open, and why

Every port this stack publishes, with its posture stated explicitly. The point of
the table is that "not in the allowlist" is a **decision with a reason**, never an
oversight — an ungoverned port here has been looked at and left open on purpose.

| Port | Posture | Auth | Why |
| ---- | ------- | ---- | --- |
| **8089** VM InfluxDB | **governed** (tcp+udp) | **none** — `--httpAuth` guards `:8428` only | An unauthenticated *write* endpoint. Nothing but the allowlist stands between the LAN and it (#122). |
| **9428** VictoriaLogs | **governed** (tcp+udp) | basic, cleartext | Became a fleet ingest endpoint in #134: machine-to-machine writes, on a schedule, carrying cleartext credentials. The allowlist is the compensating control until TLS lands. |
| **8428** VictoriaMetrics | open | basic, cleartext | Authenticated read surface. Same credential-over-cleartext class as `:9428` **minus** the scheduled machine traffic. Its client set has not been established the way `:9428`'s was; narrowing it needs the same NPM-table check and its own blocked-source proof. Tracked separately. |
| **3000** Grafana | open | admin user/password | Authenticated UI, reached by humans and by NPM. Same reasoning as `:8428`. |

The asymmetry between `:9428` and `:8428` is deliberate and is the whole content
of this table: they carry the same class of credential, and only one of them
changed what kind of traffic it receives. Do not extend the `:9428` allowlist to
the other two by analogy — establish their clients first.


`--influxListenAddr=:8089` is an **unauthenticated write endpoint** on TCP *and*
UDP — `--httpAuth.username/password` guards `:8428` only. Its one intended client is
the Home Assistant VM, so the role installs a scoped nftables table
(`inet observability_fw`) that drops :8089 from every source outside
`observability_firewall.ports[8089]` in host_vars (#122).

The table is built by the **shared `roles/nft_scoped_fw`** role (#114), included with
`nft_fw_name: observability` — which yields exactly these identifiers: table
`inet observability_fw`, file `/etc/nftables.d/observability-firewall.nft`, unit
`observability-firewall.service`. This consumer is the reason that role takes
`nft_fw_protocols`: :8089 is governed over **`[tcp, udp]`**, and the terminal
`<proto> dport != {…} accept` rules are emitted one per protocol, all ahead of the
scope guard, so a packet of neither protocol still falls through to `policy accept`.

Shape (identical to the postgres/vaultwarden precedent, see
[docs/solutions/integration-issues/nftables-input-hook-inert-for-docker-published-ports.md](../../../../docs/solutions/integration-issues/nftables-input-hook-inert-for-docker-published-ports.md)):
`hook prerouting` at priority **-150** (before Docker's dstnat at -100 — an
`input` hook never sees DNAT'd published ports), policy `accept`, only the governed
ports ever dropped, and unloading the table leaves those ports open rather than the
host unreachable.

### :9428 is governed too, since #134

The **LAN is one flat `192.168.0.0/18`** with no segmentation between hypervisors,
guests and workstations. Nothing else constrains who can reach a published port, so
this nftables table is the only control there is — which is why #134 narrowed
`:9428` in the same change that turned it from a port only this host's own container
wrote to into a **fleet ingest endpoint** accepting writes from three other hosts.

The allowlist is built from **configuration facts, not observed traffic**, and
deliberately: measured 2026-08-20, the `:9428` DNAT rule had passed 3 packets in the
~24 h since the container started, and conntrack held no `:9428` flows at all. A
sample that size would have "proved" nothing needs access.

| Source | Why | Evidence |
| ------ | --- | -------- |
| `192.168.25.5/32` | eq12 agent | writer, `roles/vector_agent` |
| `192.168.30.5/32` | n5pro agent | writer, `roles/vector_agent` |
| `192.168.30.15/32` | n5pro_docker agent | writer, `roles/vector_agent` |
| `192.168.25.20/32` | NPM | **verified**: CT 104's `proxy_host` row id 11, `vl.<domain>` → `deb-docker.lan:9428`, `is_deleted=0` |
| `192.168.48.0/24` | operators | VictoriaLogs UI at `/select/vmui` |

NPM was checked, not assumed — #140 established that inherited NPM grants in this
repo have been wrong before, so this went to CT 104's own `proxy_host` table the
same way. Unlike #140's portainer case, the answer came back **yes**. Deleting that
proxy host is what would make the grant stale.

**Grafana is unaffected and gets no grant**, confirmed rather than asserted: its
provisioned datasource URL is `http://victorialogs:9428`, the compose service name
on `172.20.0.0/24`, so its queries never traverse `eth0`. The same is true of the
local `vector` and `telegraf` containers, and the role's own ingest assert uses
`localhost` (covered by the table's `iif "lo"` rule).

`:8428` (VictoriaMetrics) and `:3000` (Grafana) stay **ungoverned**. That is now a
live asymmetry rather than a blanket "read ports are open" rule — this section used
to lump `:9428` in with them. Narrowing those needs the same NPM-table check and its
own from-a-blocked-source verification; it is tracked separately, and the `:9428`
list must not be extended to them by analogy.

Note the ingest path is **plain HTTP with basic auth**, like every other internal
hop in this homelab, so these credentials cross the LAN in cleartext. VictoriaLogs'
`--httpAuth` is one credential pair for the whole instance, so every shipping host
necessarily holds read+write credentials — which is why they live in
`group_vars/all/vault.yml`. TLS on the ingest path is a tracked follow-up, stated
here rather than shipped quietly.

```bash
ssh root@192.168.25.15 'nft list table inet observability_fw'   # read-only check
```

Verify from a **blocked** source, not an allowed one — an allowed source proves
nothing about the drop rule. Two traps here, both real:

- **This repo's operator workstations are inside `192.168.48.0/24`, which is on the
  allowlist.** A `curl` from the machine running Ansible is an *allowed* source and
  proves nothing. The blocked source used for `:9428` was the **Home Assistant VM**
  (`192.168.25.10`), reached over the hypervisor console — it is granted `:8089`
  only, so it exercises the per-port shape at the same time.
- **The drop rules carry a `counter` (`nft_fw_count_drops`), and a counter is not
  the proof.** It shows a packet *matched* the rule, not that a blocked source
  exists to generate one; a counter sitting at 0 reads exactly like a rule nothing
  ever tried to traverse. Use it to confirm the rule keeps firing after later
  reloads, never as the verification itself.

## Metric attribution — the `host` label (#178)

Every metric in VictoriaMetrics answers "which machine is this from?" the same
way: **`host` = Ansible `inventory_hostname`**, plus `host="truenas"` for the
appliance. Three producers, one convention:

| producer | how `host` is set | value here |
| -------- | ----------------- | ---------- |
| telegraf (`[agent] hostname`) | `${TELEGRAF_HOSTNAME}` from `.env` (`inventory_hostname`), passed through by `compose.yaml` | `eq12_docker` |
| Vector (containerized + native agents) | `${VECTOR_HOSTNAME}` from `.env`, same expression | `eq12_docker`, `eq12`, `n5pro`, `n5pro_docker` |
| TrueNAS (graphite stream + API poller) | exporter `namespace` segment → `host` label; poller sets it itself | `truenas` |

Before #178 telegraf pinned the literal `hostname = "homelab-telegraf"`, a name
matching no machine, so eq12_docker's own vitals were unattributable.
**Label boundary 2026-08-24T03:14Z** (= 2026-08-23 20:14 PDT — stated in UTC
because that is what VictoriaMetrics displays, and the local date is a day
earlier): samples before that instant carry `host="homelab-telegraf"`. Nothing consumed the old value (audited), so the break
was accepted rather than shimmed.

Two traps live in `telegraf.conf` because of it, both measured on the running
1.39.3 image rather than assumed:

- **An unset `TELEGRAF_HOSTNAME` is not an error.** `telegraf --test` with the
  variable absent from the container env emits `host=${TELEGRAF_HOSTNAME}` — the
  literal string — with exit 0 and a healthy agent; with it empty it falls back to
  `os.Hostname()`, a 12-char container id. 1.38+ "strict environment variable
  handling" catches neither. The `:?` guard in `compose.yaml` covers the
  `.env` → compose hop; `obs-telegraf-metrics-absent` covers the rest.
- **`taginclude` is an allowlist over the FINAL tag set.** `[[inputs.docker]]`
  had `taginclude = ["container_id", "container_name", "container_image"]`, which
  is applied *after* the agent adds `host` and `[global_tags]` — so all 448
  `docker_*` series arrived with no host, no environment and no location, for the
  life of the deployment, with no error anywhere. `"host"` is in that list now and
  must stay: `container_name` is not unique across machines, so without it two
  hosts' per-container series merge silently.

## Log record schema

What Vector stores in VictoriaLogs, per record (#143). Only the **labels** become
part of `_stream`; everything else is a plain JSON field — which VictoriaLogs still
makes queryable, so `level:err` works without paying for stream cardinality.

| Field | Label? | Sources | Example | Origin |
| ----- | ------ | ------- | ------- | ------ |
| `source` | **label** | all | `host` / `docker` / `pkg` | literal, set per transform |
| `hostname` | **label** | all | `eq12_docker` | `VECTOR_HOSTNAME` from `.env` (Ansible `inventory_hostname`) |
| `host` | no | all | `eq12_docker` | same value; VictoriaLogs stores both keys and both used to be wrong |
| `container_name` | **label** (docker only) | docker | `grafana` | Docker daemon metadata |
| `level` | no | all | `err`, `warning`, `notice`, `info` | RFC5424 `<PRI>`; literal `info` for docker/pkg |
| `facility` | no | host | `authpriv`, `daemon` | RFC5424 `<PRI>` |
| `appname` | no | host | `sshd` | RFC5424 header |
| `procid` | no | host | `1234` (`null` when the header says `-`) | RFC5424 header |
| `syslog_hostname` | no | host | `deb-docker` | RFC5424 header — the CT's real OS hostname |
| `parse_failed` | no | host | `syslog` | set only when a line is not RFC5424; `level` is then `unknown`, never a fabricated `info` |
| `timestamp_source` | no | all | `event` / `ingest` | provenance of `_time`. `ingest` = the record carried no time of its own. **Was `event` for every record until #154** — see below |
| `file`, `source_type` | no | host, pkg | `/var/log/structured.log`, `file` | Vector's file source |
| `_msg` | — | all | the message text | `message`, with the RFC5424 header stripped on host records |
| `_time` | — | all | — | host: the line's own timestamp, to the microsecond. docker: the **Docker daemon's** log timestamp. pkg: the line's own timestamp where the line carries one, ingestion time otherwise — check `timestamp_source` (see limitation 4) |

> **`timestamp_source` used to be unable to say `ingest`, and nothing reported
> it.** `finalize` stamps `now()` + `ingest` only when nothing upstream supplied a
> timestamp — but BOTH upstream sources pre-set one: `docker_logs` from the
> daemon's log timestamp (legitimate, that IS the event time) and the `file`
> source from the **read** time (not an event time at all). So the
> `!is_timestamp` branch never fired for host or pkg records and every single one
> was labelled `event`. Measured 2026-08-22 UTC — dates in this README are UTC,
> which is why late-evening local (America/Los_Angeles) measurements carry the
> next day's date; the pkg examples below deliberately show both. 1672 pkg records claiming `event`
> while carrying ingest time, 0 claiming `ingest`, ever. The one field built to
> make that distinction queryable was the one field that could not express it —
> and because the value it reported was a plausible one, nothing looked wrong.
> #154 adds `del(.timestamp)` to `parse_pkg`'s and `parse_host`'s no-timestamp
> branches, which is what makes the fallback reachable and the label honest.

`hostname` is deliberately the **Ansible inventory name**, not the container ID
(`get_hostname!()`, the old value — it changed on every recreate) and not the CT's
OS hostname. Per-host alerting (#134) keys on it, and an alert must be written
against the name the inventory uses or it needs a second, hand-maintained mapping.

### How host records get a severity

Debian writes `/var/log/syslog` and `/var/log/auth.log` in `RSYSLOG_FileFormat`,
which carries **no `<PRI>`** — severity and facility are simply not in those lines
and cannot be parsed out. So the role deploys
`/etc/rsyslog.d/40-vector-structured.conf` (from `roles/rsyslog_structured/files/rsyslog-vector-structured.conf`),
which re-emits every message in **RFC5424** to `/var/log/structured.log`, and Vector
tails *that* instead. `parse_syslog()` then yields severity, facility, appname,
procid, hostname and the real timestamp.

`*.*` in that drop-in is exactly Debian's `*.*;auth,authpriv.none` (syslog) plus
`auth,authpriv.*` (auth.log), so the one file replaces both — and `vector.yaml` must
**not** also tail syslog/auth.log or every host event is ingested twice. The
human-facing files are untouched in format and content; growth of the duplicate is
bounded by `/etc/logrotate.d/vector-structured` (weekly, `rotate 4`).

Backfill posture: both file sources use `read_from: beginning` with **no**
`ignore_older_secs`. The old `end` + 600 s pair made any Vector outage longer than
ten minutes a permanent hole even though the files on disk were intact — including
after a [buffer reset](#recovering-a-wedged-vector-buffer), which is supposed to be
the recovery. The cost is the mirror image: a reset wipes checkpoints, so
`structured.log` is re-read from its start and up to one logrotate period is
duplicated.

### Known limitations (four; two now closed or bounded)

1. **No kernel or OOM-kill events — on eq12_docker. PARTIALLY CLOSED fleet-wide by
   #134.** This entry used to say "there is no kernel ring buffer in an LXC", and
   that generalisation is wrong; the corrected, measured claim (2026-08-19) is:

   | Host | `/var/log/kern.log` | Kernel events reach VictoriaLogs |
   | ---- | ------------------- | -------------------------------- |
   | `eq12_docker` (CT 101, **unprivileged**) | does not exist | **no** — `imklog` produces nothing here |
   | `n5pro_docker` (CT 201, **privileged**) | exists, carries live `veth*`/`docker0` lines | yes, since #134 |
   | `eq12`, `n5pro` (hypervisors) | exist | yes, since #134 |

   So it is privilege, not LXC-ness, that decides it. On the three hosts that do
   get kernel messages, they arrive **through the `*.*` selector in the structured
   drop-in**, which carries the `kern` facility — *not* through a `kern.log`
   source. `roles/vector_agent`'s config deliberately does not tail `kern.log`
   either: that would double-ingest every kernel line the selector already carries.
   The gap that remains is eq12_docker's, and it is structural.
2. **Boot-window blind spot — NOT closed.** #143 asked for a `journald` source to
   fix two things at once: the lost structured metadata, and units that log before
   `rsyslog.service` starts. Only the first half is solved (RFC5424 gives us
   `level`, `facility`, `appname`, `procid`, `syslog_hostname`). The second half
   stands: pre-rsyslog units are in the journal and reach neither file. A journald
   source cannot close it here, because Vector's journald source shells out to the
   `journalctl` binary and the image we run
   (`timberio/vector:latest-distroless-static`) has no shell and no `journalctl` —
   proven, not assumed:
   `docker exec vector journalctl --version` → `executable file not found in $PATH`
   (rc=127). `latest-debian` does not ship it either, so closing this gap means
   building a custom image. Measured 2026-08-18, journal and syslog+auth agreed
   exactly (968 lines each), so today's practical loss is a handful of early-boot
   lines — but it is a real gap, not a solved one.
3. **Vector ingests its own stderr. BOUNDED since #153, not removed — and it did
   not start with #143.** The README used to say #143 introduced this behaviour,
   because the measurement available at the time (zero `container_name:vector`
   records in the preceding 7 days) looked like proof it had never happened. #153's
   follow-up measured the whole retention window instead, and that reading was
   wrong:

   | window | records | hostname label |
   | ------ | ------- | -------------- |
   | 2026-06-04 → 2026-06-20T21:05 | **16,864** (~1000/day) | `751be39a3615` — the vector container's own id, what `get_hostname!()` wrote before #143 relabelled every record |
   | 2026-06-20T21:05 → 2026-08-20T03:39 | **0** | — |
   | since 2026-08-20T03:39 (the #143 deploy) | **153** across the 7 days to 2026-08-21 (~26/day) | `eq12_docker` |

   So self-ingestion had merely been **off for two months**, and the 7-day query
   measured a real but old absence. It is not a version boundary either: Vector
   0.56.0 was running on both sides of the 2026-06-20T21:04 restart, and the 0.57
   upgrade came 25 days later. Today's ~26/day is ~38x **below** the ~1000/day
   this same store absorbed for 16 days without incident. **What toggled it off and back
   on is undetermined, and no guess is recorded here.**

   `docker_logs` does not self-exclude, and `exclude_containers: ["vector"]` is
   deliberately NOT applied: it would delete Vector's own diagnostics from
   VictoriaLogs — the first place anyone looks when this pipeline misbehaves, and
   the only copy that survives a container recreate (`docker logs` does not). Both
   prior deaths of this pipeline were diagnosed from exactly those lines.

   What #153 does instead is bound the **amplification**, which is the actual
   hazard: a `throttle` transform between `docker_logs` and `parse_docker` caps the
   vector-container branch at **30 events/60s** (`exclude: '.container_name !=
   "vector"'`, so every other container bypasses it untouched). Put in
   proportion: current volume is ~26 records per **day**, so one 60-second
   allowance already exceeds a full day's traffic and the sustained ceiling is
   43,200/day — roughly 1,600x what this branch produces. It cannot engage in
   health, and stays generous enough that a crash loop's startup burst
   (~15-25 lines/attempt) remains greppable rather than being clipped exactly when
   it is most wanted. That last case is also a documented false lead: a crash loop
   trips the throttle with no flood at all, so `obs-vector-discarding-events` says
   to disambiguate with the ingest-stalled and metrics-absent rules. Every event it drops increments
   `component_discarded_events_total{component_id="throttle_vector_own"}`, which
   `obs-vector-discarding-events` (#151) pages on — **the throttle engaging IS the
   flood alarm**, not a silent loss. #151 and #153 compose: one bounds the loop, the
   other announces it.
4. **Package-audit records carry the line's own time where the line has one
   (#154). CLOSED, with a retention caveat.** `dpkg.log`, `apt/history.log` and the
   two `unattended-upgrades` logs are not syslog-shaped, so until #154 nothing
   extracted their timestamps and `_time` was when Vector *read* the line — on the
   #143 backfill, all 293 records inside a 3.8 ms window while their `_msg` values
   carried dates days older. Worse, it compounded on every buffer reset:
   checkpoints wiped, files re-read from the start, and Debian's monthly
   `rotate 12` means a reset could re-ingest up to a **year** of package history and
   drag its apparent dates forward each time.

   `parse_pkg` now parses four measured formats — `dpkg.log`'s and
   `unattended-upgrades.log`'s leading `YYYY-MM-DD HH:MM:SS`, and the
   `Start-Date:` / `End-Date:` / `Log started:` / `Log ended:` markers, which use
   **two** spaces between date and time. Lines with no timestamp at all (apt
   history block bodies, dpkg progress spam) correctly keep ingest time and are
   now genuinely queryable as `timestamp_source:"ingest"` — see the note under the
   schema table for why that label was previously impossible to produce.

   **The timezone pin is load-bearing, and it is the part that would have shipped
   silently wrong.** These formats carry no zone marker, so they resolve through
   Vector's global `timezone`, which defaults to `local` — and the container image
   is `distroless-static` with no OS tzdata, so `local` resolves to **UTC**.
   Measured against the binary:

   ```
   vector vrl -z local               'parse_timestamp!("2026-08-16 06:19:24", …)'  -> 2026-08-16T06:19:24Z   (7h early)
   vector vrl -z America/Los_Angeles  (same input)                                 -> 2026-08-16T13:19:24Z   (correct)
   ```

   Both `vector.yaml` and `roles/vector_agent`'s template therefore pin `timezone`
   explicitly (the agent from `group_vars/all`'s `timezone`); Vector bundles
   chrono-tz, so a named zone needs no tzdata on disk. Only zone-less
   `parse_timestamp` calls read it — `parse_syslog`'s RFC5424 timestamps carry
   their own offset and are untouched.

   **Caveat, real and not worth hiding:** a backfilled line older than
   VictoriaLogs' 90-day retention is dropped on ingest. The package audit trail's
   depth is therefore the *retention* depth, not the log files' depth, even though
   `dpkg.log` on disk goes back further. What is fixed is that history no longer
   gets dragged forward by a buffer reset.

## Fleet coverage (#134)

This section used to say the collector ran on eq12_docker only and that the other
three hosts shipped nothing. **That gap is closed.** All four hosts now ship to
this VictoriaLogs, with the same record schema:

| `hostname` label | Host | Shipper | Deployed by |
| ---------------- | ---- | ------- | ----------- |
| `eq12_docker` | CT 101, 192.168.25.15 | the `vector` **container**, in this compose stack | this role |
| `eq12` | Proxmox hypervisor, 192.168.25.5 | native systemd `vector.service` | [`roles/vector_agent`](../../vector_agent/README.md) |
| `n5pro` | Proxmox hypervisor, 192.168.30.5 | native systemd `vector.service` | `roles/vector_agent` |
| `n5pro_docker` | CT 201, 192.168.30.15 | native systemd `vector.service` (+ its docker logs) | `roles/vector_agent` |

**`pve` is not a hostname label.** #134's issue text calls that host "pve", which is
its Proxmox node name and its OS hostname; the *inventory* name is `eq12`, and
`VECTOR_HOSTNAME` is `inventory_hostname`. `pve` appears in records only as the
`syslog_hostname` field. A query or alert written against `hostname:pve` matches
nothing, forever, silently.

On every host, `vector.yaml` tails `/var/log/structured.log` with **no filtering**
(so every syslog-writing daemon reaches VictoriaLogs automatically) plus the four
package-audit files listed above. The three agents deploy that stream from the same
shared [`roles/rsyslog_structured`](../../rsyslog_structured/README.md) this role
uses.

The agents' config is a near-duplicate of `files/data/vector/vector.yaml`, living at
`roles/vector_agent/templates/vector.yaml.j2`. **Change one, change both**, and keep
the schema table above in step with them. Unifying the two is a follow-up issue.
#154's `parse_pkg` timestamp parsing and its `timezone` pin landed in both for
exactly this reason — they change record `_time` semantics, so the two configs
could not be allowed to drift apart on it.

One thing that is deliberately **not** symmetric: #151's `internal_metrics` source
and its VictoriaMetrics sink exist only in the container's config. The four
`obs-vector-*` rules therefore cover eq12_docker's Vector and no other. Extending
self-telemetry to the three agents is a follow-up, not an oversight; their coverage
today is `obs-host-log-ingest-stalled-per-host` plus `roles/vector_agent`'s own
end-to-end ingest assert on every run.

`:9428` gained three remote writers and no new exposure — see
[PORT_REFERENCE.md](PORT_REFERENCE.md#port-9428-has-remote-writers-since-134) for
the writer table, why the port was not narrowed, and the cleartext-basic-auth
posture. The `vault_vl_auth_*` credentials moved from `host_vars/eq12_docker` to
`group_vars/all/vault.yml` so the three agents can see them (moved, not copied — a
second copy of a secret rots independently).

## Home Assistant integration

**There isn't one.** This section used to say HA writes over the InfluxDB v1 line
protocol to `192.168.25.15:8089`. It never has — proven four independent ways by
the #133 diagnosis (2026-08-20):

- `vm_rows_inserted_total{type="influx"} = 0` since process start, against
  `{type="promremotewrite"} = 734277` (telegraf's path);
- no HA-shaped series has ever existed over the full 5 y store — `entity_id`,
  `domain`, `friendly_name` label values are all `[]`, and the complete
  `__name__` set is 162 telegraf metrics;
- the DOCKER-chain DNAT counters on both `:8089` rules read `packets 0`, while
  the `:8428` rule on the same chain shows traffic (so the counters work);
- a 90 s tcpdump on CT 101's eth0 saw zero packets, and HA's own 258 MB archived
  log contains zero occurrences of "influx".

`configuration.yaml` on VM 100 has no `influxdb:` block and never has, back to the
earliest snapshot in version control. So the `:8089` listener, its TCP+UDP port
publishes, the 5-year retention "for HA historical data",
`--dedup.minScrapeInterval=15s` "smooths HA transients", and #122's
`observability_firewall` allowlist for `192.168.25.10/32` are all real
infrastructure built for a writer that does not exist. **#122's allowlist is not
implicated** — `192.168.25.10` is explicitly accepted for both protocols and its
drop rules have never been reached; HA can reach the box fine
(`curl http://192.168.25.15:8428/health` from inside VM 100 → 200 in 0.7 ms).

If the export is ever wanted, it must target **8428** — the authenticated
InfluxDB v1 HTTP API — not 8089, which is a raw line-protocol socket that cannot
answer HA's HTTP client. Config snippet and the verified endpoint behaviour:
[PORT_REFERENCE.md](PORT_REFERENCE.md#the-working-path-for-an-influxdb-http-client-port-8428).

**#133 stays open** and nothing about the running configuration was changed by
this correction: it removes a recipe the repo documented and we proved cannot
work. The two decisions the human still owns are whether to keep
`--dedup.minScrapeInterval=15s` (it silently collapses HA state changes < 15 s
apart, which is lossy for event-driven entities) and whether to drop the `:8089`
listener entirely, which would delete an unauthenticated write endpoint and make
#122 moot.

## Troubleshooting

```bash
ssh root@192.168.25.15 'docker ps --format "table {{.Names}}\t{{.Status}}"'
ssh root@192.168.25.15 'docker logs --tail 50 vector'
ssh root@192.168.25.15 'docker exec telegraf ping -c1 victoriametrics'
```

- **Grafana cannot reach a datasource** — the URL must be the compose service name
  (`http://victoriametrics:8428`), not `localhost`.
- **VM/VL return 401** — the templated `.env` values and the provisioned datasource
  credentials disagree; re-deploy rather than editing either on the host.
- **`victorialogs` shows no healthcheck** — correct and deliberate: it is a
  `scratch` image with no shell or wget, so any exec probe would report it
  permanently unhealthy. Nothing may `depends_on: service_healthy` it.

## Resources

- [VictoriaMetrics docs](https://docs.victoriametrics.com/) ·
  [MetricsQL](https://docs.victoriametrics.com/MetricsQL.html)
- [VictoriaLogs docs](https://docs.victoriametrics.com/VictoriaLogs/) ·
  [LogsQL](https://docs.victoriametrics.com/VictoriaLogs/LogsQL.html)
- [Vector](https://vector.dev/docs/) · [Telegraf](https://docs.influxdata.com/telegraf/v1/) ·
  [Grafana](https://grafana.com/docs/grafana/latest/)

## Bump log

All five images — `victoriametrics`, `victorialogs`, `vector`, `telegraf` and
`grafana` — float (`:latest`, vector on `:latest-distroless-static`) with the
`enable` + `monitor-only` posture, so a new digest is reported by watchtower and adopted
only by a deliberate `task deploy:service -- --limit eq12_docker --tags observability`
(the shared `_deploy` role runs `pull: always`, which adopts every moved image in the
stack at once — not just the one the mail named). Nothing else records what these
containers are actually running — this table is that record; victorialogs and vector
have rows from #296 on. Same convention as `roles/services/watchtower/README.md`; see it
for the pinned-tag variant.

**Read this before the next bump:** watchtower's notification names the digest **it**
staged at scan time, and the local `:latest` tag points at that staged image — so
`docker image inspect <repo>:latest` shows what watchtower saw, NOT what a deploy will
adopt. Only `pull: always` consults the registry. On 2026-09-17Z that gap was ONE release
wide, for two of the three images bumped here. (The distance from what was RUNNING to what
landed was two releases for VictoriaMetrics — a different quantity, and not the one this
warning is about.) Review the release notes for the version you actually
**land**, read out of the running container afterwards, and do not treat the notification
as a manifest.

**And resolve the digest to a VERSION before writing a row.** A new digest on a floating
tag does not imply a new application version: official images are rebuilt for base-layer
patches under the same version tags, so the tag moves while the application does not. If
the digest also carries `1.40.0`, the bump is a rebuild and the honest row says so —
measured on 2026-09-20 (#282), where two of three "updates" were rebuilds at the running
version. And a moved digest may not even be a moved image: an index-only repush
(#296) changes the digest over a byte-identical amd64 image, so compare the linux/amd64
config digest first ([platform-manifest recipe](../../../../docs/solutions/integration-issues/watchtower-notification-is-a-trigger-not-a-manifest.md#a-new-index-digest-is-not-a-new-image-296-2026-10-08)). Runnable digest→tag recipe (namespaced, paginated) and the reasoning:
[watchtower-notification-is-a-trigger-not-a-manifest.md](../../../../docs/solutions/integration-issues/watchtower-notification-is-a-trigger-not-a-manifest.md#the-sibling-error-a-moved-digest-is-not-a-version-bump-282-2026-09-20).

| Date | From → To | Notes |
| ---- | --------- | ----- |
| 2026-09-17 | victoria-metrics v1.150.0 → **v1.152.0**; grafana 13.2.0 → **13.2.2**; telegraf 1.39.3 → **1.40.0** (#275) | Watchtower reported v1.151.0 / 13.2.1 / telegraf 1.40.0; the apply landed **v1.152.0** and **13.2.2** because `:latest` had moved again upstream (registry `tag_last_pushed`: VM v1.152.0 on 09-14, grafana 13.2.2 on 09-15) — see the warning above. Both extra deltas were reviewed after the fact and carry no removals: **VM 1.151+1.152** carry **no `vm_*` removals or renames and no MetricsQL changes** — which matters because 22 `lag()` and 27 `last_over_time()` uses back every absence rule. Their vmauth JWT `match_claims` and vmselect `-deleteAuthKey` fixes do not reach us (we run vmsingle, and neither component is deployed). **But 1.151.0's headline SECURITY item DOES land on us and a first pass wrongly filed it under "not deployed here":** vmsingle now checks `-httpAuth.*` Basic Auth on request paths that do not verify a corresponding `*AuthKey` on their own — previously a path ending `/config` or `/reload` (e.g. `/api/v1/import/prometheus/config`) could reach the ingestion handler unauthenticated. `compose.yaml` runs vmsingle with exactly `--httpAuth.username` / `--httpAuth.password`, so this tightens a real surface. Nothing broke because every client already sends Basic auth (telegraf and the native agents via `outputs.http`, Grafana via the datasource, `truenas_poller.py`) and the container healthcheck uses `/health`; the post-bump ingest checks below are what proves it. **Grafana 13.2.1+13.2.2** are security and bugfix only (CVE-2026-12704, -14199, -15815, -76154, -79656). The one provisioning-adjacent entry is 13.2.2's `Provisioning: Fix folder rename UID collision during full sync` (#132157) — that is the Git-Sync/full-sync path; our provisioning is file-based and read at boot, so it does not reach us. No alerting changes. **Telegraf 1.40.0** removes `inputs.aerospike`, `inputs.sflow`, `outputs.amon` and deprecated options on kafka_consumer/openstack/procstat/tail — none used in `telegraf.conf`; its `inputs.smart` `power_on_hours` seconds→hours fix applies only to the SATA/SCSI duration-string form and this container's `inputs.smart` is commented out. `inputs.exec`'s value-form deprecation is still un-actioned (removal targeted 1.45.0). **victorialogs and vector did NOT move** — same image id and `.Created` before and after, confirming `pull: always` over the whole stack adopted nothing unreviewed. **Verified 2026-09-17 06:22–06:35Z:** the #95 ping trap did not fire — `getcap /usr/bin/ping` still reports `cap_net_raw=ep` in the new image and the pinger's own OUTPUT is healthy (`ping_result_code`=0 for both targets, 0% loss, 17.3/18.7 ms, 39 unbroken samples across the recreate), not merely "container started". The #94 uid/gid trap did not fire (`uid=999(telegraf) gid=996`), and `docker_*` still carries `host=eq12_docker` across 12 series. Grafana's delivery sentinel `grafana_alerting_alertmanager_receivers` survived the bump — its loss would have fired `obs-alert-delivery-telemetry-absent` on `noDataState: Alerting`. Served surface read from Grafana's own API: **36/36 provisioned rules served, 36/36 evaluating, health `ok` for all 36, both datasources `OK`**. All three telegraf producers (eq12, n5pro, eq12_docker) fresh within 3 min. Rollback path, digest-verified against the running images before the apply: `victoria-metrics:v1.150.0`, `grafana:13.2.0`, `telegraf:1.39.3`. |
| 2026-09-20 | telegraf 1.40.0 → **1.40.0** — a REBUILD, not a version bump (#282) | Watchtower reported `telegraf:latest` `777cdbf33325`. Mapping that digest back through Docker Hub's tag list **before** writing this row showed it also carries the tags **`1.40.0`** and **`1.40`** — the version already running. The delta is the image, not the application: old image built 2026-09-08, new one 2026-09-19, with `TELEGRAF_VERSION=1.40.0` identical in **both image configs** (`docker image inspect`, which is readable without running the superseded image) and the running container reporting `Telegraf 1.40.0 (git: HEAD@e9017dc3)`. So the value here is base-layer patching and there are no release notes to review; a row claiming `1.39.x → 1.40.0` would have been fiction. **Do the digest→tag lookup every time** — a moved floating tag says nothing about whether the app version moved. Unlike #275 the registry had **not** drifted: the notified digest, the local tag and the registry digest were all `777cdbf33325`, checked at 19:25Z and again at 19:27Z immediately before the apply, so what landed is exactly what was notified. **Blast radius checked before applying, not after:** `pull: always` pulls every image in the stack, so all five were compared local-vs-registry first — only telegraf differed, and after the apply `victoriametrics`, `victorialogs`, `vector` and `grafana` had **identical container IDs and `.Created`** (`753957a51211`, `2a415e902d4a`, `88956189583d`, `45e987ba1860`), proving nothing unreviewed rode along. **Verified 2026-09-20 19:28–19:32Z, on telegraf's own OUTPUT rather than on "the container started":** the #95 `no_new_privs` ping trap did not fire — `getcap /usr/bin/ping` still reports `cap_net_raw=ep` and the pinger is producing data (`ping_result_code`=0 for both 1.1.1.1 and 8.8.8.8, 0% packet loss, 17.1/16.8 ms, fresh inside a 90 s lookback); the #94 uid/gid trap did not fire (`uid=999(telegraf) gid=996`); and `host=eq12_docker` is present on **47** `docker_*` metric names / **439** series with **zero** `docker_*` series missing the label (#178) — and because that last one is an absence claim, it was run with a positive control (the same `unless` query against `host="nonexistent-host"` returned all 439, proving the query shape can return results rather than being silently malformed). **The check that covers every plugin at once, and the one to lead with next time:** the set of metric NAMES for `{host="eq12_docker"}` before the recreate (18:30–19:06Z) and after (19:31–19:45Z) is **259 both sides, zero lost, zero new**. That subsumes per-plugin spot checks across all fourteen configured inputs and is the direct answer to #216 — a name that vanishes from an unlabelled aggregate does not announce itself as NoData. Two plugins were then checked individually because repo history says they fail quietly: the `grafana_alerting_alertmanager_receivers` delivery sentinel is still exported (2 series — #275 verified this and #282 nearly dropped the check), and the TrueNAS graphite ingest on `socket_listener :2003` reconnected across the recreate with **21/21 one-minute buckets populated** on `truenas_arcstats_size_size` from 19:20–19:40Z, no gap — worth measuring explicitly because a dead appliance ingest looks exactly like the sparse, legitimately-empty windows the TrueNAS lesson warns about. Served surface unchanged by the recreate: **36/36 provisioned rules served, all health `ok`**, the only firing rule being the deliberate `Alert delivery heartbeat` sentinel, and both datasources report `status=OK` from `/api/datasources/uid/<uid>/health` (the real check — `/api/health` only proves the process is up). One incidental payload change shipped with this apply and is worth not mistaking for a config change: master's `compose.yaml` carried a comment block added by #275 that had never been deployed, so rsync itemized `<fcsT...... compose.yaml`. Comments do not enter compose's service definition and no container config changed. **Rollback is weaker here than for a version bump, and this is the general property of a rebuild:** `c25bff1bb4bf` is still on the host but is now **dangling and unreferenced** (`containers=0`, `RepoDigests=[]`), so the next `docker_prune` (#276/#281) reaps it — that task's comment assumes every rollback is "an immutable upstream tag whose digest was verified against the running image", and for a rebuild **no such tag exists**: `telegraf:1.40.0` now resolves to the NEW image `777cdbf33325`, and `1.39.3` is a downgrade, not this image. Until it is pruned the rollback is the local image ID only. Gap filed as #284. |
| 2026-10-08 | victoria-metrics v1.152.0 → **v1.153.0**; victoria-logs v1.52.0 → **v1.53.0**; vector 0.58.0 → **0.59.0**; grafana 13.2.2 → **13.2.3**; telegraf 1.40.0 → **1.40.1** (#296) | First rows in this table for **victorialogs and vector** (vector's 0.58.0 adoption in #216 is recorded in `docs/solutions/integration-issues/removed-metric-did-not-go-nodata-mixed-version-fleet.md`, not here). All five moved, so every container in the stack was recreated — that was checked before the apply, not discovered after. **Notified vs landed:** four landed exactly as notified; **telegraf did not** — watchtower named `90da3a5b8142` (1.40.1, built 09-21) and the registry had since moved to `e91237482edc`, an official-images base-layer rebuild of the same 1.40.1 (built 10-06), which is what landed. Digests and versions resolved from the registry at 03:24Z and again at 03:32Z immediately before the apply (no drift between the two); versions read from the running binaries afterwards (`victoria-metrics-…-tags-v1.153.0`, `victoria-logs-…-tags-v1.53.0`, `vector 0.59.0 (… a3231c7)`, `Version 13.2.3`, `Telegraf 1.40.1 (git: HEAD@26b8f447)`). **Release review** (official notes; nothing removed or renamed that this repo uses): **VM 1.153.0** — no MetricsQL changes, no `vm_*` removals, no changes to existing defaults (one new opt-in flag, `-fs.disableAdviseRandomRead`); security: GHSA-8g4f-32hw-vqf8 adds memory limits on zstd blocks for vmsingle's native import — that endpoint is unused here and already behind `--httpAuth`, so it is hardening, not exposure; Update Note 1 (pure-Go zstd `window size exceeded`, #11683, can crash vmsingle hours after start) is scoped to non-CGO builds and the amd64 image is built `CGO_ENABLED=1`, so it does not reach us — but the issue was still open, so `docker logs victoriametrics \| grep -ci zstd` is worth repeating a few hours after any 1.153.x start. **VL 1.53.0** — `/internal/force_merge`, `/internal/force_flush`, `/internal/log_new_streams`, `/internal/partition/*` and `/delete/run_task` POST-only (no callers here), `/select/vmalert/*` `/config`/`/reload` now require httpAuth (no vmalert), `vl_udp_reqests_total` → `vl_udp_requests_total` (no `vl_*` metric anywhere in rules or dashboards); fixes a v1.52.0 crash on duplicate stream-field names. **Vector 0.59.0** — six breaking changes (avro, datadog, k8s, `http`/`greptimedb` aliases, `vector` sink boolean `compression`), none of which this config uses; sink `endpoint` must now be an absolute http(s) URL (both of ours are); five internal counters across three changelog entries (`memory_enrichment_table_*` ×3, `aggregate_failed_updates`, `process_runtime`) gained `_total` with the old names still emitted — none of the four `vector_*` names the rules query moved. New relative to the 0.58.0 container, at start: `WARN vector::template::confinement: SECURITY: … dangerously_allow_unconfined_template_resolution enabled … field="labels[key]"` for the loki sink. Not new to the fleet — measured in VictoriaLogs, same `dangerously_allow_unconfined_template_resolution` text: the `vector` container logged it 30 times while it ran 0.57.0 (2026-08-20 to 08-23), plus 16 from eight one-off `docker run` containers on the same host, the 0.57.0 native agents 36 (eq12), 44 (n5pro) and 44 (n5pro_docker) between 08-21 and 09-26, and the 0.58.0 container (08-29 onward) never. 0.59's startup line is visible in `docker logs vector` but did NOT reach VictoriaLogs (0 entries 03:34–04:30Z), so grep `docker logs`, not VL, for it. It announces our deliberate setting and is not a regression. The native `vector_agent` shippers stay on 0.57.0, so the skew is now 0.57/0.59; every rule aggregates `by (host, …)`, so #216's silent-member-loss does not apply. **Grafana 13.2.3** — security-only (CVE-2026-13719, -13720, -81841), nothing touching file provisioning or alerting. **Telegraf 1.40.1** — 12 bugfixes, none that reach our config (the `common.socket` fix is in code `inputs.socket_listener` shares, but concerns vsock URL parsing only); `ping` changes are refactors only, Dockerfile delta is the version line. **Verified 03:36–03:40Z** (apply 03:33:42–03:35:49Z): **metric-name set for `{host="eq12_docker"}` 259 before (03:00–03:34Z) and 259 after, zero lost, zero new; `vector_*` 95 both sides.** #95 ping trap did not fire — `getcap /usr/bin/ping` → `cap_net_raw=ep` in the rebuilt image, and `ping_result_code`=0 for 1.1.1.1 and 8.8.8.8 every minute from 03:36:04 (one missing minute, 03:35, is the recreate). #94 `uid=999(telegraf) gid=996`. `docker_*`: 439 series with `host=eq12_docker`, 0 without. The delivery sentinel `grafana_alerting_alertmanager_receivers` exported every minute across the recreate. Grafana booted once (one `Starting Grafana`, one `HTTP Server Listen`), **36/36 rules served, health `ok`** (only firing: the deliberate heartbeat), both datasources `OK` from `/api/datasources/uid/<uid>/health`. VM: unauthenticated `POST /api/v1/import/prometheus` → 401; no zstd/decompress lines. VL ingesting from all four writers (eq12_docker docker+host, eq12, n5pro, n5pro_docker) in a 3-minute window. `vector_uptime_seconds` and `vector_buffer_size_bytes` present for all 4 hosts; no new `vector_component_errors_total`. TrueNAS graphite: one empty minute (03:35) on `truenas_arcstats_size_size`, the socket_listener restart, then continuous. **A false alarm during verification, from a query shape this repo already warns against:** right after the recreate, `last_over_time(ping_result_code[90s])` came back empty and `max(timestamp(last_over_time(…[10m])))` reported 03:35:00, which read like telegraf had stopped delivering. It had not: `/api/v1/export` held raw samples at 03:36:04, 03:37:03 and 03:38:04. It was NOT a post-restart VictoriaMetrics lag either — the same `timestamp(last_over_time(…))` query, re-run at 03:52Z with nothing restarting, returned 03:50:00 while the last raw sample was 03:52:02 (`tlast_over_time` returned the real 03:51:05; instant queries evaluate at now−30s). `timestamp()` on a rollup reports a time rounded down to a 5-minute grid, not the sample's (so it can sit still for up to 5 minutes whatever is written) — exactly the trap in `docs/solutions/integration-issues/truenas-26-api-exporter-configured-is-not-delivering.md` ("use `tlast_over_time` — never `timestamp(last_over_time(...))`") — and a 90 s window evaluated 30 s in the past straddled the one sample the recreate cost (03:35). Judge delivery from `/api/v1/export` or `tlast_over_time`. **Pre-existing, not from this bump:** telegraf's `E! DeprecationError: Option "fieldpass" of plugin "inputs.prometheus" … will be removed in 1.40.0` was already logged by the 1.40.0 container on 09-20 (read back from VictoriaLogs); it still works on 1.40.1 but carries the alert-delivery sentinel — filed as #297. Rollback tags: `victoria-metrics:v1.152.0`, `victoria-logs:v1.52.0`, `vector:0.58.0-distroless-static`, `grafana:13.2.2` are real version tags, each verified after the apply and before this row was committed to resolve to the exact pre-apply image (vector's tag has a different INDEX digest, `f41132f36751` vs the running `385a8e948b32`, but the same amd64 manifest `3e60640c2a00` and config — an index-only repush like postgres's, though here only the attestation manifests changed); telegraf's superseded `777cdbf33325` is a 1.40.0 image whose tag still resolves to it, so `telegraf:1.40.0` is a valid rollback. |
| 2026-10-17 | victoria-metrics v1.153.0 → **v1.154.0**; grafana 13.2.3 → **13.2.4**; telegraf 1.40.1 → **1.40.2** (#307) | Watchtower reported `4bd592341587` / `dbbc38ea2110` / `aedc74ac64c6` at 04:30 PDT. All three are **real version bumps**, not rebuilds. Mapped through the Hub tag list, they are v1.154.0, 13.2.4 and 1.40.2. Each linux/amd64 config digest differs from the running one: `dab34bc934db → e7f12a54aabe`, `fe28f8795cac → 45900b2eda7d`, `b06095d88197 → 8636faa76f8a`. The registry had not drifted: notified == registry at 19:5xZ immediately before the apply. victoria-logs and vector were registry-identical at the config level, and the apply left them untouched (same container IDs, `.Created` 2026-10-08). **Release review**: grafana 13.2.4 carries four medium CVEs (CVE-2026-15577, -33374, -93294, -95502) in Git Sync, the Prometheus rule-conversion API body limit and the Azure Monitor proxy; its "reject invalid resource names" change is Git Sync-only, and we use file provisioning. VM v1.154.0 moves to Go 1.27.2 and fixes a vmui XSS (GHSA-m2x2-9xpq-mmq5). It has no removed flags or `vm_*` metrics, and its relabel-regex and `group_left` fixes reach no rule here. telegraf 1.40.2 has no security items; its `inputs.docker` API pin is for daemons older than API 1.40. **Landed, read from the running binaries at 20:01Z**: `grafana server -v` 13.2.4, `telegraf --version` 1.40.2, `victoria-metrics-prod --version` v1.154.0. **Verified**: the role's live asserts passed, including both datasource health checks via `/api/datasources/uid/<uid>/health`. The ping carve-out survived the new `/usr/bin/ping` (`getcap` → `cap_net_raw=ep`, with no `no-new-privileges`), and the first post-restart sample was at 20:02:05Z with `ping_result_code=0` for both targets. The 20:02:32Z instant query still showed the 20:01:05Z pre-restart sample, so read `timestamp()` and don't trust the value. The `fieldpass` sentinel `grafana_alerting_alertmanager_receivers` resumed at 20:02:02Z, so 1.40.2 still honours `fieldpass` despite its `E! DeprecationError` (#297 remains open). **Rollback**: `13.2.3`, `1.40.1` and `v1.153.0` still resolve upstream to the exact superseded amd64 configs, so all three are genuine pullable references. |
| 2026-11-02 | victoria-metrics v1.154.0 → **v1.155.0**; grafana 13.2.4 → **13.3.0**; vector 0.59.0 → **0.61.0**; telegraf **1.40.2 → 1.40.2** (rebuild) (#310) | Watchtower reported `c7884f32920d` / `488984b716c0` / `1014f9fc94e3` / `074419740e5b` on 11-01. **Notified vs landed:** grafana landed exactly as notified. **VM, vector and telegraf had already moved in the registry** (VM to `f60dc268b54e`, vector to `06c40a82a64d`, telegraf to `3992a56245a9`). The table records what landed. Digests resolved at ~07:3xZ and again at 07:59:36Z, immediately before the apply, with no drift between the two. **vector skipped a minor version:** `latest-distroless-static` maps to 0.61.0 by its linux/amd64 manifest `acdf2bb838b0`. The index digest matches no version tag, so map the amd64 manifest, not the index. **telegraf is a rebuild:** Hub has no 1.40.3, and `1.40.2` and `1.40` now carry the new digest. The amd64 manifest moved `3b35efa17262 → 541ddf6e8ffb`, so it is a real image change, not #296's index-only repush. victoria-logs was registry-identical at the amd64 level (`45dc9bef07c0`), and the apply left it untouched (same `.Created`, 2026-10-08). **Release review** (official notes, read in full): **grafana 13.3.0** fixes CVE-2026-100105, -13719, -13720, -15577, -33374, -81841, -88858, -88967, -93294, -95502 and -17183. Its only breaking change renames `[marketplace]` to `[plugins_marketplace]`, which we don't set. The only alerting validation tightening is #132566, which rejects whitespace in *named* routes; our policy tree has none. Nothing changes the file-provisioning schema. The alpine image **no longer ships `bash`** (#132643), so use `docker exec grafana sh`. 13.2.5 shipped the same day with CVE-2026-103506, which needs the `kubernetesSsoSettingsApi` toggle, and we don't enable it. **VM v1.155.0** (through v1.154.1) moves to Go 1.27.3 and Alpine 3.24.3. It adds `-promscrape.maxParseErrorsPerScrape` (default 20, log volume only) and fixes a search-request panic (#11788). It removes no `vm_*` metric or flag and changes no MetricsQL behaviour; its breaking `/admin/tenants` change is cluster-only. **vector 0.60.0 + 0.61.0** (there is no 0.60.x patch release): all breaking changes are in `datadog_metrics`, `influxdb_*` and the scheme-less `vector` sink, none of which we use. **No `vector_*` internal metric was removed or renamed in either release.** The four `vector_*` queries (all in `vector-health.yaml`) aggregate `by (host, …)`, so #216's silent-member loss can't occur on the now 0.57/0.61-skewed fleet. **Landed, read from the running binaries at 08:02Z:** `Version 13.3.0`, `victoria-metrics-…-tags-v1.155.0`, vector `version="0.61.0"`, `Telegraf 1.40.2 (git: HEAD@2e0a2ed1)`. **Verified** (apply 07:59:40–08:02:11Z): the role's live asserts passed. Grafana serves exactly the version-controlled rules, and both datasources report healthy via `/api/datasources/uid/<uid>/health`. Grafana booted once (one `Starting Grafana`, one `HTTP Server Listen`). The #95 ping carve-out survived the rebuilt `/usr/bin/ping` (`getcap` → `cap_net_raw=ep`), and raw `/api/v1/export` samples show `ping_result_code=0` for both targets at 08:02:04Z, the first post-restart scrape. The #94 docker-socket group still holds: PID 1 runs `Gid: 996`, matching the socket's group. Note that `id telegraf` prints the passwd primary group 999, which is not the running gid. The `fieldpass` sentinel `grafana_alerting_alertmanager_receivers` resumed at 08:02:05Z. **Metric-name set for `{host="eq12_docker"}`:** 254 names in 07:3x–08:00Z before and 260 in 08:03–08:16Z after, with **zero lost**. The 6 new names are all vector counters emitted at start or watch time (`vector_started_total`, `vector_containers_watched_total`, `vector_containers_unwatched_total`, `vector_container_processed_events_total`, `vector_files_resumed_total`, `vector_checksum_errors_total`), which a window without a restart can't contain. `docker_*` series with `host=eq12_docker`: 439 before and after. `vector_uptime_seconds` is present for all four hosts (eq12, eq12_docker, n5pro, n5pro_docker). **Rollback:** `grafana:13.2.4`, `victoria-metrics:v1.154.0` and `vector:0.59.0-distroless-static` still resolve upstream to the exact superseded amd64 manifests (`7b22f3edf947`, `d83112326f70`, `8d6629118e35`), checked before the apply. **telegraf has no rollback reference:** it is a rebuild, so `1.40.2` resolves to the new image, and the superseded local image was already gone from the host after the apply (#284). |
| 2026-11-06 | telegraf 1.40.2 → **1.40.3** (#314) | Watchtower reported `telegraf:latest` `235cff5a4a5b` on 11-05. **The registry had already moved past it:** at 05:03Z the index was `2958e3cbdc22` (amd64 manifest `7d2078bf1c75`), tagged `1.40.3`/`1.40`/`latest`. The notified index's amd64 manifest was `47eabbc9af77`, an intermediate push. Running was amd64 `541ddf6e8ffb` (1.40.2). This is a real patch release, not a rebuild. **Release review** (v1.40.3 notes, read in full): bug fixes and dependency bumps only. None touch our 15 plugins except the general `metric` change #20003 (skip non-convertible field values), which the metric-name comparison below covers. **The deploy was preceded by a disk-full outage:** CT 101's 24G rootfs reached 100% at 2026-11-05 04:30:13 PST (12:30:13Z) when watchtower pulled these images. The containerd store is on rootfs, and 30 dangling images had piled up because `docker_prune` only runs under `infra:guests` (#316 tracks the real fix; 32G only buys time). rootfs was grown to 32G and the dangling images pruned (7.5GB) before this apply. See `roles/services/postgresql/README.md` (same date) for the pgAdmin side effect. **Landed, read from the running binary:** `Telegraf 1.40.3 (git: HEAD@41b45388)`, image `2958e3cbdc22`. **Verified** (apply 05:23:17–05:24:36Z): the #95 ping exception survived (`getcap /usr/bin/ping` → `cap_net_raw=ep`), and raw `/api/v1/export` samples of `ping_result_code` timestamped after the apply (first at 05:25:06Z, so from the NEW container, not a pre-restart sample inside VM's staleness window) are all `0`, 4 per target, for 1.1.1.1 and 8.8.8.8. #94 socket group holds (PID 1 `Gid: 996` = socket gid 996). `docker_*` series for `host=eq12_docker`: 437 after (439 in #310). **Metric-name set for `{host="eq12_docker"}`:** 250 names in the 30 min before and 257 from 05:25Z after, with **zero lost**. The 7 new names are vector start/watch counters (`vector_container_processed_events_total`, `vector_containers_watched_total`, `vector_containers_unwatched_total`) plus `vector_http_client_error_rtt_seconds_*` and `vector_http_client_errors_total`: one `connection closed before message completed` on the `vector_metrics_out` sink, matched by one reset on untouched n5pro_docker, so it's a one-off transient, not this bump. The `inputs.prometheus` `fieldpass` deprecation error ("removed in 1.40.0") predates this bump and still loads; it is tracked separately. **Rollback:** `telegraf:1.40.2` still resolves upstream to the exact superseded amd64 manifest `541ddf6e8ffb`, checked after the apply. |
| 2026-11-10 | victoria-metrics v1.155.0 → **v1.156.0** (#325) | Watchtower reported `victoriametrics/victoria-metrics:latest` `da8a90ac0912` on 11-09; the Hub tag list maps it to **`v1.156.0`** (pushed 2026-11-09 09:46Z), and the registry still resolved `latest` to it immediately before the apply, so notified == landed. A real release, not a rebuild: linux/amd64 manifest `37677492c6e0 → 15dcedd13ae4`. The other four stack images were registry-current at the config level, and the apply left them untouched (same container IDs: grafana `9f6f904fd49b`, telegraf `94523d86f8f8`, vector `a8a617fe2b25`, victorialogs `a9a8f50c09c2`). **Release review** (CHANGELOG v1.156.0 section, read in full): no SECURITY, breaking, or removed/renamed-metric items, so the #216 grep had nothing to search for. The one deprecation is Enterprise-only: `-license*` flags are now treated as `-eula` and license keys are no longer verified. That does not reach us: we run the community image, and `LICENSE` is byte-identical Apache-2.0 at v1.155.0 and v1.156.0. Fixes that land on vmsingle: cancelled queries no longer bump `vm_http_request_errors_total`, a subquery `-search.maxPointsSubqueryPerTimeseries` panic, `running_avg`/`range_avg` over NaN gaps (unused in our rules), and leading-zero number parsing in MetricsQL. Also new: cgroup-v1 systemd-slice limit detection, plus the `process_cgroup_cpu_throttled_seconds_total` and `vm_cache_mode` metrics. **Landed, read from the running binary:** `victoria-metrics-20261106-175016-tags-v1.156.0-0-g0c1bf87a0c`, container `2cbf8c8837aa` created 06:55:45Z, healthy, `RestartCount 0`. The role's own VictoriaLogs self-ingest gate needed one retry during VM startup and then passed. **Rollback:** `v1.155.0` still resolves to the superseded index `f60dc268b54e`, checked after the apply. |
| 2026-11-14 | grafana 13.3.0 → **13.3.1**; victoria-logs v1.53.0 → **v1.54.0** (#328) | Watchtower reported `0615ec4fbd40` / `ee4e820cac37`, and both landed as notified. Hub tags them `13.3.1`/`13.3`/`latest` and `v1.54.0`/`latest`. The amd64 manifests moved `6e5d30633867 → 1c88285f1dd3` and `45dc9bef07c0 → cfe25bbded16`. The other three stack images were registry-current and were not recreated by the apply (VM `2cbf8c8837aa`, telegraf `94523d86f8f8` and vector `a8a617fe2b25` kept their IDs). **Release review:** grafana 13.3.1 fixes six CVEs (CVE-2026-102589, -107509, -110992, -111024, -13721, -14242), adds the moment-timezone 2026 tzdata, and allows a same-host URL change in provisioning. No breaking or removal items. VictoriaLogs v1.54.0 (CHANGELOG section read in full) has three SECURITY items: the Go 1.27.1 → 1.27.4 builder, web-UI HTML/Markdown sanitization against XSS, and `hidden_fields_filters` now also applied to query-string/body args. The rest is features and bug fixes, including a `-healthcheck` flag (unused). The Enterprise `-license` → `-eula` change doesn't apply to the community image, and there are no LogsQL removals. **Landed, read from the binaries:** `Version 13.3.1 (commit: da3aa3ff574e…)` and `victoria-logs-20261113-102924-tags-v1.54.0-0-g6433dae586`, containers created 03:46:38Z, `RestartCount 0`. The role's datasource-health and VictoriaLogs self-ingest gates passed (the self-ingest needed one retry during VL startup, as in #325). Both images then survived the Docker CE upgrade and the eq12 reboot (#326); `https://grafana…/api/health` → 200 afterwards. **Rollback:** `grafana:13.3.0` → `6e5d30633867` and `victoria-logs:v1.53.0` → `45dc9bef07c0` still resolve to the superseded amd64 manifests, checked after the apply. |
| 2026-11-25 | victoria-metrics v1.156.0 → **v1.157.0**; grafana 13.3.1 → **13.3.2**; telegraf **1.40.3 → 1.40.3** (rebuild) (#352) | Watchtower first reported VM `322a7a92fdcc` on 11-23, telegraf `695045186c69` on 11-24 and grafana `81556409ba48` on 11-25 (04:30 PST scans; Hub pushed `13.3.2` on 11-24 at 16:02Z). All three landed as notified: each container's `.Image` is the notified index, and the registry was identical at triage (21:01Z) and again at 21:42:55Z, immediately before the apply. Hub tags them `v1.157.0`/`v1.157.0-rc0`/`latest`, `13.3.2`/`13.3`/`latest`, and `1.40.3`/`1.40`/`latest`. amd64 manifests moved `15dcedd13ae4 → 696924e8e676`, `1c88285f1dd3 → 1b8b4d34bde1` and `f4e2348849f0 → 9c656a6d7f58`. **telegraf is a rebuild** (built 11-24, same version); influxdata-docker has a `Telegraf v1.40.4` commit from 11-23 that had not reached the official `latest` yet. **Release review:** VM v1.157.0 (release notes read in full) bumps the Go builder to 1.27.4 (SECURITY) and fixes `.+text.+` regex matching when `text` starts the string. No regex in our dashboards, rules, `telegraf.conf` or scrape relabeling has that `.+X.+` shape (we use `.*X.*`, `.*`, `docker_.+`, `.*_value`, alternations and character classes), so nothing we query changes. #11912 fixes corrupted responses from concurrent JSON/CSV exports with mixed `reduce_mem_usage`, which applies to the vmsingle we run; it is a fix with no configuration change on our side. `lookback_delta` is now accepted as an alias of `max_lookback`. The rest (vmagent SD, vmctl, vmrestore, vmalert, vmalert-tool, stream aggregation, vmauth, cluster, Enterprise, Windows arm64) is for components we do not run. Neither release removes a metric and the telegraf rebuild has no application change, so the #216 removed-name grep had nothing to search for. Grafana 13.3.2 fixes CVE-2026-107561 and CVE-2026-88960 and keeps existing folder identities when provisioning creates children. **Landed, read from the binaries:** `victoria-metrics-20261120-184949-tags-v1.157.0-0-g1cc50e8a51`, `Version 13.3.2 (commit: bd754986872f…)`, `Telegraf 1.40.3 (git: HEAD@41b45388)`; containers created 21:43:54–55Z, `RestartCount 0`. The role's datasource-health gate passed for VictoriaMetrics and VictoriaLogs; the VictoriaLogs self-ingest query needed one retry during VL startup, as in #325 and #328. **Metric-name set:** `group by (__name__) (count_over_time({<stack families>}[10m]) keep_metric_names)` at 21:43:30Z (before) and 21:54:30Z (after), with the exact matcher `{__name__=~"(grafana|vm|vl|go|process|flag|telegraf|ping|docker|vector|cpu|mem|disk|diskio|net|system|processes|swap|kernel|postgresql|internal)_.*"}`. That gave 249 names before and 255 after. 1 lost: `grafana_alerting_notifications_total`, which exists only for a few minutes after a notification. 7 new: the 3 vector container-event counters the recreate produced, and 4 `vector_http_client_error*` names that are **not from this bump**. They carry `host="n5pro_docker"`, the native vector agent on CT 201, which this apply never touched. That agent logs `HTTP error … connection closed before message completed` then `Retrying after error` several times a day (82 journal lines since 11-18; today at 17:51:42Z, 20:29:42Z and 21:51:42Z). Each event recreates the counter for about five minutes, so whether those names fall inside a 10-minute window is chance. **Do not measure this with `/api/v1/label/__name__/values`:** VictoriaMetrics rounds its `start`/`end` to whole days, so it returned `vector_containers_watched_total` for a pre-apply window with zero samples of it. Both sides are then "every name seen today", and nothing can ever show as lost. An unscoped comparison is noisy the other way: Home Assistant and TrueNAS names come and go by the dozen. **The rebuild's runtime check, the setuid/fscaps carve-out:** the new image's `/usr/bin/ping` still carries `cap_net_raw=ep`, the container runs `apparmor:unconfined` without `no-new-privileges`, and **18 ping series were written by the new container alone** (window bounded to after `StartedAt` 21:44:01Z, so pre-upgrade samples cannot count), the same 18 as before, with max packet loss 0. The one `E!` line since start is the `inputs.prometheus` `fieldpass` deprecation (#297, open), which predates this bump. victoria-logs (`ca454dd0e21a`) and vector (`316239298ebc`) were registry-current and kept their container IDs. A second apply reported the observability compose stack `ok`. **Found while triaging, not caused by this bump:** telegraf and vector were recreated on 11-17 08:11Z during #342's observability deploy (`telegraf.conf` on the host changed at 08:10:57Z). They got new container IDs because that deploy's `pull: always` moved both images (a config change in this role restarts, it does not recreate), landing the 11-16 telegraf 1.40.3 rebuild (`3b9fce7c353d`) and a vector move (`ab938c27e8c6`, pushed 11-16 17:05Z) with no row here; watchtower never reported either. That is the gap this table exists to close: any `observability` deploy is an image bump. **Rollback:** `victoria-metrics:v1.156.0` → `15dcedd13ae4` and `grafana:13.3.1` → `1c88285f1dd3` still resolve to the superseded amd64 manifests; telegraf has no tag left for its superseded rebuild, but `telegraf@sha256:3b9fce7c353d…` still resolves (amd64 `f4e2348849f0`), checked after the apply. |
| 2026-11-26 | telegraf 1.40.3 → **1.40.4** (#354) | Watchtower reported `telegraf:latest` `ed12bf60e0d6` on 11-26. Resolved against the registry before deploying: the notified index, `latest`, `1.40` and `1.40.4` are all `ed12bf60e0d6` (amd64 manifest `deb468edbd62`, config `ecda0cc97c80`; built 2026-11-26T01:17Z, pushed to Hub 02:10Z), against running `695045186c69` (amd64 `9c656a6d7f58`, config `46a6927bad74`, 1.40.3), so this landed as notified and is a real patch release, not a rebuild. The other four images in the stack (victoria-metrics, victoria-logs, grafana, vector) matched their registry tags, so `pull: always` moved telegraf only. **Release review** (v1.40.4 notes, published 11-23, read in full): bug fixes and dependency bumps, no removals or deprecations. Entries touching plugins we run: `inputs.docker` #20126 (only on an unsupported API version), `parsers.prometheus` #20123/#20206 via `inputs.prometheus` (a missing final newline is accepted, and incomplete summaries and histograms are skipped instead of panicking), the `prometheus/common` and `prometheus/prometheus` bumps under the same input, `moby/moby/client` 0.6.2 → 0.6.3 under `inputs.docker`, `common.socket` #20130 (multicast only; our `socket_listener` is not multicast), and gopsutil 4.26.9 → 4.26.10 under the system inputs. The start log's `skip_processors_after_aggregators` warning (default flips in 1.41.0) does not apply: telegraf.conf has no `[[processors]]` or `[[aggregators]]`. **Applied** 20:36:30–20:37:10Z: `failed=0`, only telegraf recreated (container `9e85706ca141`, started 20:36:55Z); the VictoriaLogs self-ingest query needed one retry, as in #352. **Landed, read from the running binary:** `Telegraf 1.40.4 (git: HEAD@c1b3d7f7)`. **Verified from the new container's own output:** the #95 ping exception holds (`getcap /usr/bin/ping` → `cap_net_raw=ep`, `NoNewPrivs: 0`), with 18 ping series across 9 names written since start and 0% loss; #94 socket group holds (PID 1 `Gid: 996` = docker.sock gid 996); and the `grafana_alerting_alertmanager_receivers` sentinel is still exported (2 series, one sample each in the first 51 s). 1.40.4 still honours `fieldpass`: `{url="http://grafana:3000/metrics"}` returned exactly `grafana_alerting_alertmanager_receivers` and `grafana_alerting_notifications_total` over the 10 minutes ending 20:47Z (an ignored filter would have let through the ~500 names Grafana exposes; the sentinel alone can't show that). The `fieldpass` DeprecationError ("removed in 1.40.0") is still the only E! line at start, tracked in #297. One more E! followed at 20:38:06Z, `Error writing to outputs.http … use of closed network connection`. It's not new: VictoriaLogs has 152 such lines on 22 of the 29 days since 10-29 (1–16 a day, all from eq12_docker's successive `telegraf` containers). **Metric-name set** (the exact #352 matcher, 10-minute windows ending 20:36:30Z and 20:47:00Z, the second written only by the new container): 253 → 252, with no telegraf-written name lost or gained. The 4 lost names are `vector_http_client_error*` from `host="n5pro"`, a counter that exists only while non-zero, which has now aged out. The 3 new names are eq12_docker vector's `vector_container_processed_events_total` and `vector_containers_(un)watched_total`, from vector watching the recreated container (as in #314 and #352). **Rollback:** `telegraf:1.40.3` still resolves to the exact superseded image (index `695045186c69`, config `46a6927bad74`), checked after the apply. |
| 2026-11-27 | victoria-logs v1.54.0 → **v1.55.0** (#357) | Watchtower reported `7bec543b83cb` at the 11-27 scan. It landed as notified: the registry's `latest` and `v1.55.0` are the same index (amd64 manifest `9f324be6e7f8`, config `141261329d1e`; built 03:14Z, pushed to Hub 03:15Z), against running `ee4e820cac37` (config `075b0f13e332`, v1.54.0). Victoria-metrics, grafana, vector and telegraf matched their registry tags, so `pull: always` moved victoria-logs only. **Release review** (v1.55.0 CHANGELOG section, read in full): four features and three bug fixes, no removals. Two touch query behaviour: the slow-query log's `totalDuration` field is renamed to `executionDuration` (queue wait no longer counts as slow), and concurrent heavy queries now share a memory limit and fail with an error instead of risking an OOM. Nothing in the repo reads the slow-query fields or any `vl_*` metric. The OpenTelemetry and DataDog changes don't apply. The Loki fix covers only the protobuf API, and every shipper sends Loki **JSON** (vector `type: loki` sinks; VictoriaLogs counted 348 `/insert/loki/api/v1/push` `format="json"` requests and 0 protobuf in the first ~45 min after its 21:36:38Z restart). New `vl_snapshots` metric (unused). **Applied** 21:36:13–21:36:52Z: `failed=0`, only victorialogs recreated (`b76b5e7d0c29`, started 21:36:38Z); the self-ingest gate needed one retry during VL startup, as in #325/#328. **Landed:** `victoria-logs-20261127-031428-tags-v1.55.0-0-ga7001ac416`. **Verified:** records from all four shipping hosts since the restart (eq12_docker from 21:37:00Z, n5pro 21:37:53Z, n5pro_docker 21:38:30Z, eq12 21:38:45Z, the same four as the prior 24 h), `increase(vector_component_errors_total[30m])` zero for every host and component, no error-level lines in VictoriaLogs' own log. **Rollback:** `victoria-logs:v1.54.0` still resolves to the exact superseded image (config `075b0f13e332`). |
| 2026-12-02 | vector 0.62.0 → **0.63.0**; also the first review of **0.62.0**, which landed unrecorded on 11-17 (#360) | Watchtower reported `timberio/vector:latest-distroless-static` `b61baed9b645` on 12-01. It landed as notified: at 04:11Z the registry's `latest-distroless-static` was that index (amd64 manifest `0a0344319b02`, config `519d309f1f8f`; pushed 11-30 18:29Z). The running container was `ab938c27e8c6` (amd64 `1a213c9ef10c`, config `43c4b852be06`), and `vector --version` read 0.62.0. **Map vector by amd64 manifest, not by index:** `0.63.0-distroless-static` has a different index (`44d58adfe4f3`) over the same amd64 manifest, as in #310. **0.62.0 was never reviewed.** #342's 11-17 deploy pulled it with `pull: always`, and the #352 row records only that it happened, so this row reviews 0.62.0 as well. Victoria-metrics, victoria-logs, grafana and telegraf matched their registry `latest` at the amd64-config level, so only vector moved. **Release review** (`website/cue/reference/releases/0.62.0.cue` and `0.63.0.cue` at `v0.63.0`, read in full). **0.62.0 has six breaking changes.** (1) Config is parsed before `${VAR}` interpolation, and substitution applies only to string values. Every `${…}` in `vector.yaml` sits inside a string (auth fields, `timezone`, and the VRL `source` blocks), and 0.62.0 had already run this config for 15 days. (2) Removed: the legacy buffer max-size gauges `buffer_max_byte_size`/`buffer_max_event_size` and their `source_`/`transform_` variants. (3) Removed: the `internal_metrics_cardinality_total` counter. (4) Removed: the `host_metrics` `process_runtime` counter. No rule or dashboard queries any of these. Neither the container nor the agents run a `host_metrics` source, so `process_runtime` was never emitted here. Of the rest, the names actually measured (`vector_buffer_max_byte_size`, `vector_buffer_max_event_size`, `vector_source_buffer_max_event_size`, `vector_transform_buffer_max_event_size`, `vector_internal_metrics_cardinality_total`) still arrive only from the three native `vector_agent` shippers pinned at 0.57.0 (measured after the apply: `host` ∈ {eq12, n5pro, n5pro_docker}). **Run the #216 removed-metric grep against all of (2)–(4) before moving `vector_agent_version` past 0.61.** (5) Histograms without a sum no longer get a fabricated `_sum` series. That affects only `prometheus_*`/`opentelemetry` sources, and our only metrics source is `internal_metrics`. (6) The `mongodb_metrics` source now requires MongoDB 4.4 or newer; we don't use it. Also in 0.62.0: sustained sink retries now log at ERROR every 10 attempts. **0.63.0 has one breaking change:** VRL reading a metric event now includes its value (`.gauge`, …). Our `remap` transforms see only log events. The one security change is `kubernetes_logs` CA trust, which we don't use. Relevant fixes and features: HTTP-client sinks get a 65 s connect/TLS timeout and TCP keepalive (our `loki` and `prometheus_remote_write` sinks); `PartitionedBatcher` now expires a quiet key's batch even while a hot key keeps completing batches (the `loki` sink partitions by label set: per container for docker records, per `source` + `hostname` for host and pkg records); and the `loki` sink adds `expanded_key_case`, whose default `lowercase` is unchanged and matches our all-lowercase `loki_labels`. The `buffer_max_size_bytes` fix for memory buffers doesn't reach us: it applies only to memory buffers configured with `max_size`. `vector_metrics_out` uses the default `max_events` memory buffer, and our only `max_size` buffer (`victorialogs`) is on disk. None of the four `vector_*` names the rules query (`vector_uptime_seconds`, `vector_buffer_size_bytes`, `vector_component_errors_total`, `vector_component_discarded_events_total`) was removed or renamed. The rules aggregate `by (host, …)`, so the now 0.57/0.63 skew can't silently drop a member (#216). **Pre-flight:** `vector validate --no-environment` of the live `/data/vector/vector.yaml` with the notified image passed (a `docker run --rm --network none` on the host, with `VECTOR_DANGEROUSLY_ALLOW_ENV_VAR_INTERPOLATION=true`, `TZ` and dummy `VECTOR_HOSTNAME`/auth values, so the interpolation path in (1) was exercised). The only warning was the known `dangerously_allow_unconfined_template_resolution` line. **Applied** 04:14:19–04:15:02Z with `--tags observability --limit eq12_docker`: `failed=0`. Only vector was recreated (`9142c2c14e99`, started 04:14:47Z); the other four kept their container IDs. All 30 role asserts passed, including datasource health and "Grafana serves exactly the version-controlled rules". The self-ingest gate needed one retry. That is not a startup retry like #325's (VictoriaMetrics) or #328/#357's (VictoriaLogs): nothing the gate queries was restarted here, and the no-op second apply retried too (#354 also retried with VictoriaLogs untouched). A second apply left the compose stack `ok` on the same container. **Landed:** `vector 0.63.0 (x86_64-unknown-linux-musl 62db166 2026-11-30 …)`, and `vector_build_info{host="eq12_docker"}` shows `version="0.63.0"`. Startup logged one WARN (the deliberate confinement line) and no errors. **Verified** at 04:25–04:26Z. Metric-name set, using #352's matcher over 10 m windows: 249 names before (04:13Z) and 253 after (04:25:48Z, the window entirely after the start), **zero lost**. The 4 new names are start-time counters (`vector_started_total`, `vector_containers_watched_total`, `vector_container_processed_events_total`, `vector_files_resumed_total`). `vector_*` on eq12_docker: 81 → 85, the same 4. `increase(vector_component_errors_total[12m])` and discarded events were empty for every host and component, and both sink buffers held 0 bytes. VictoriaLogs had records from all four shipping hosts since 04:15Z (eq12_docker docker and host, eq12, n5pro, n5pro_docker). `vector_uptime_seconds` was present for all 4 hosts. **Rollback:** `vector:0.62.0-distroless-static` still resolves to the exact superseded amd64 manifest `1a213c9ef10c` (config `43c4b852be06`; its index `85c478aa4ab2` differs from the running `ab938c27e8c6`). The superseded local image had already been pruned from the host after the apply, so a rollback must pull. |
| 2026-12-24 | telegraf 1.40.4 → **1.41.0**; victoria-metrics v1.157.0 → **v1.159.0**; grafana 13.3.2 → **13.4.1**; victoria-logs v1.55.0 → **v1.56.0**; vector 0.63.0 → **0.64.0** (#376) | **Notified vs landed:** victoria-logs (`66f069eca6c2`) and vector (`1dd5d75fea9e`) landed as notified. The registry had moved for the other three: telegraf `ac787d975a93` → `ee9a722c3624` (both 1.41.0), victoria-metrics `ba4d76cc1259` → `96d3d5b7f49e`, grafana `0dcf4655bb13` → `5733544633c2`. Registry re-checked at 05:42Z, just before the apply. **Release review. VM v1.158.0 is one-way:** it writes only the per-day index, so after a downgrade the data ingested since the upgrade is not searchable. Never set `-disablePerDayIndex` on this deployment: changing it hides existing data. State-changing endpoints (snapshot, delete_series, force_merge) are now POST-only; our documented `delete_series` drill cleanup already uses POST. Repeated `extra_filters` now combine with AND; unused here. **Vector 0.64.0** drops boolean shorthand for `healthcheck`/`acknowledgements` (our config and the `vector_agent` template already use `healthcheck: {enabled: false}`), removes source-level `acknowledgements` (no config sets it), and removes `aggregate_failed_updates` and three `memory_enrichment_table_*` counters that nothing here queries. The new APT/YUM signing key doesn't reach us: `vector_agent` installs a pinned `.deb` from GitHub. **Telegraf 1.41.0** flips `skip_processors_after_aggregators` (we have no processors or aggregators). It still honours `fieldpass`, checked in `config.go` at the tag and live: #297 stays open. **Grafana 13.4.x** fixes eight CVEs across 13.4.0 and 13.4.1; the one breaking change drops the `alertId` annotations query parameter, unused here. **VL v1.56.0** renames slow-query log fields, unused here. **Pre-flight:** `vector validate --no-environment` and `telegraf config check` of the live configs passed on the notified images (telegraf on `ac787d975a93`, the earlier 1.41.0 build, not the one that landed). The first telegraf check exited 1 because a `${VAR}` was not passed and `x509_cert` choked on the literal placeholder; with all of them set it exited 0. **Applied** 05:45:42–05:47:48Z, `failed=0`; a second apply kept every container ID. **Verified** 05:48–05:51Z: versions read from the running binaries, `RestartCount` 0 on all five. Metric names for `host="eq12_docker"`: 254 before, 256 after, none lost (new: `vector_started_total`, `vector_files_resumed_total`). `getcap /usr/bin/ping` → `cap_net_raw=ep`, 18 ping series, 0% loss. TrueNAS graphite 103 series. The alert-delivery sentinel is exported. The role's datasource-health and served-rules asserts passed on both runs. VictoriaLogs has records from all four hosts, no component errors or discards, unauthenticated VM import → 401. **Rollback:** `telegraf:1.40.4`, `victoria-metrics:v1.157.0` (subject to the index caveat), `grafana:13.3.2`, `victoria-logs:v1.55.0`, `vector:0.63.0-distroless-static`. All resolve; telegraf's tag has been rebuilt since (amd64 `7a9a560b63e1`, not the superseded `deb468edbd62`). |
