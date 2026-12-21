---
title: "`docker_container_info` registers `Config.Env`, so a `-v` run prints the container's secrets"
date: 2026-12-20
category: security-issues
module: ansible
problem_type: security_issue
component: tooling
symptoms:
  - "A task that only needs to know whether a container is running registers `community.docker.docker_container_info`, and the ok result at `-v` contains the container's full environment"
  - "The secret appears with no task failing, with `diff: false` set on every template, and under `--check` when the task carries `check_mode: false`"
  - "Review found it by reading the code; no lint rule, dry run or normal-verbosity apply shows anything"
root_cause: config_error
resolution_type: code_fix
severity: medium
related_components:
  - ansible
  - docker
  - secrets
tags:
  - ansible
  - docker-container-info
  - secrets
  - verbose-output
  - registered-results
  - immich
---

# `docker_container_info` registers `Config.Env`, so a `-v` run prints the container's secrets

## Problem

The Immich role's claim probe (#368) copied a step from the navidrome role: inspect the
database container with `community.docker.docker_container_info`, register the result,
and gate the SQL probe on `.exists` and `.container.State.Running`. The module returns
the container's **entire** inspect document. For `immich-postgres` that includes
`Config.Env`, and `Config.Env` includes `POSTGRES_PASSWORD`. Ansible prints every ok
result at `-v`, so a verbose deploy would have printed the database password twice per
run (the probe runs before and after the deploy).

It was caught in review, before any `-v` run, and never reached master for Immich.

## Symptoms

- Nothing at normal verbosity. The task is green and prints `ok`.
- At `-v` the registered result is dumped, environment included.
- `diff: false` on the `.env` template does not help: this is a task **result**, not a
  file diff.
- The role's own header comment said "no credential is ever a task argument". That was
  true for the arguments and false for the results.

## What Didn't Work

- **Trusting the reference pattern.** navidrome's container environment held no secret
  when its claim probe was written, so the same task was harmless there. The pattern is
  safe or unsafe depending on what the *inspected container's* environment carries,
  which the task itself never shows.
- **Task-level `no_log: true`.** It would hide the value, and it would also censor the
  failure output of a guard whose whole job is to be read when it fails (CLAUDE.md,
  `no_log` rule).

## Solution

Ask docker for the one field the role needs:

```yaml
- name: Check whether the Immich database container is running
  ansible.builtin.command:
    argv:
      - docker
      - inspect
      - --format
      - "{{ '{{.State.Running}}' }}"
      - immich-postgres
  register: immich_claim_container
  changed_when: false
  check_mode: false
  ignore_errors: true
```

The consumer reads `immich_claim_container is succeeded` and
`stdout | trim == 'true'`. A missing container is `rc != 0` ("no such object"), which
fails closed. See `ansible/roles/services/immich/tasks/claim.yml`.

Verified on the host: a full `-v` run of the role, with the server-lock probe enabled,
contained zero occurrences of `POSTGRES_PASSWORD`.

## Why This Works

The registered result now holds one word. There is nothing secret to print at any
verbosity, and failure output stays fully readable.

## Prevention

- Before registering `docker_container_info` (or `docker inspect` without `--format`),
  read the target service's `environment:` block in its compose file. If any value comes
  from the vault, request a single field instead.
- The same module call is still on master for containers whose environment does carry
  credentials (the `postgresql` and `joplin` roles among others). That is tracked in
  #373 and was not measured as part of #368.
- When checking a verbose log for a leak, grep for the environment key **name**. Never
  grep for, echo or diff the value.

## Related Issues

- #368 (Immich role), #373 (the same pattern in other roles)
- [`loop_control.label` does not hide a secret-bearing loop item](loop-control-label-does-not-hide-a-secret-bearing-loop-item.md):
  the same class, where the leak is a result field rather than a module argument
- [`diff` leaks vaulted secrets](diff-leaks-vaulted-secrets-and-empty-auth-vars-disable-auth.md)
