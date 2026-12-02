# check-drift kolla group

A small detector for accidental drift in the OSISM kolla container-image
toolchain. It compares the OSISM consumer repos (`defaults`, `release`,
`generics`, the container-image repos) against upstream `openstack/kolla` and
`openstack/kolla-ansible`, and flags divergence *when it is introduced* — before
it surfaces at deploy or gate time.

Each check is a plugin; the framework handles config, local/remote source reads,
the allowlist, and output. The checks follow a service's lifecycle —
**enabled → built → version-pinned → deployed** — and the report renders them in
that order.

## Run it locally

    python3 src/check-drift.py --group kolla                        # all enabled plugins
    python3 src/check-drift.py --group kolla --plugin kolla_inventory
    python3 src/check-drift.py --group kolla --base-dir ~/src/osism # read local checkouts
    python3 src/check-drift.py --group kolla --format json          # JSONL for tooling

Exit codes: **0** = no actionable drift, **1** = drift found (or a stale
allowlist entry), **2** = input/config error. By default every repo is read from
GitHub, so the detector runs anywhere including CI; see "Input resolution".

## Input resolution: remote by default, `--base-dir` for local

By default every repo is read from **GitHub** (`remote.branch`, default `main`;
upstream repos per release, see `sources:`). No local checkout is needed.

To read local checkouts, pass `--base-dir DIR` (repeatable). For each repo a
plugin needs, the dirs are searched **in order** and the first one containing
`<repo-dir>` (the hyphenated repo name, e.g. `container-image-kolla-ansible`)
wins:

    python3 src/check-drift.py --group kolla --base-dir ~/src/osism --base-dir ~/src/openstack

A repo not found under any `--base-dir` is a **hard error** (so a
misconfiguration can't silently compare the wrong thing); all missing repos are
listed at once. Pass `--remote-fallback` to fetch not-found repos from GitHub
instead — this is the CI shape: OSISM repos resolve to the checked-out change
locally, upstream falls back to remote. To fetch everything from GitHub, just
omit `--base-dir` (the default).

**What gets read from where is always logged** (to stderr, unless `--quiet`),
before any comparison:

    Resolving sources (1 base dir(s)):
      defaults                         local  /home/me/src/osism/defaults  [working tree, as-is]
      kolla_ansible                    remote openstack/kolla-ansible @ per-release range refs  [remote]

Local OSISM-consumer repos are read from the **working tree as-is** (the change
under test). Upstream `kolla`/`kolla-ansible` are **pinned** (`sources:`): if a
`--base-dir` holds them as a **git clone**, they are read from git objects at the
release refs (no checkout, offline, no GitHub rate limit; a missing ref is
a loud error, and a non-`origin` remote such as `gerrit` is searched too). A
pinned repo whose `--base-dir` dir is not a git clone falls back to remote (with
`--remote-fallback`) or is a hard error. With no local clone they are read
remotely at their refs.

### Archive backend

Remote repos are **not** read one file at a time. For each `(repo, ref)` the
tool downloads a single tarball
(`{github_api}/{owner}/{repo}/tarball/{ref}`), extracts it to a temporary
directory, and serves every subsequent `read`, `read_optional` and `list_tree`
from that extracted tree as an ordinary local file access. The temp directory
is removed at exit.

The extracted path is memoized on `config.snapshot_cache`, and the driver
builds **one** `config` and passes it to every plugin in the run. So a repo is
fetched once per run no matter how many plugins read it, and no matter how many
files each one reads. A plugin that walks a whole role tree — several hundred
`.yml`/`.yaml`/`.j2` files — therefore costs no additional requests once any
earlier plugin has caused that repo to be fetched, which is what lets several
plugins scan the same tree cheaply in one run.

`--use-raw-get` opts out, fetching each file with its own raw GET and each
tree with its own API call. It is a fallback for when the archive backend
misbehaves, and it is much slower: dozens of requests over several minutes,
and far more than that for a plugin that scans a whole role tree. The
periodic `release-tox-drift` job does not pass it.

### Per-repo source overrides (`sources:`)

By default every repo is read from `default_owner` (osism) at `remote.branch`. A
`sources:` entry marks an upstream repo and sets its owner, and optionally a
branch:

    sources:
      kolla: {owner: openstack}
      ceph_ansible: {owner: ceph, branch: main}

A repo with a `sources:` entry is **pinned**: it is read at named refs, remotely
or from git objects in a local clone, never from a working tree, so the result is
deterministic regardless of any local checkout's current branch.

Upstream `kolla` and `kolla-ansible` carry no `branch`. Every check reads them per
release, at the ref `release_to_ref` resolves for each `latest/openstack-*.yml`
release (or, for a check that compares against one release, the newest), so
adding a release file moves them along and nothing in this config has to follow
the OpenStack series. A read without a release ref is an error for a repo
without a `branch`, rather than a silent read of upstream's development branch.

## The checks

A kolla service moves through four **stages** in OSISM, and each check guards a
stage or the transition into it:

1. **enabled** — OSISM turns the service on with an `enable_X` flag in
   `osism/defaults`.
2. **built** — OSISM builds its container image (the service is in the release
   build set).
3. **version-pinned** — the built image's tag is pinned through the kolla-ansible
   versions template and the producer's SBOM map.
4. **deployed** — the service has ansible inventory groups to deploy into.

Two checks sit ahead of the stages, because they concern the sources a build
consumes rather than any one service. `kolla_source_ref_phase` asks whether the
refs pinned in the release manifest are still maintained upstream, and
`kolla_build_conf_unknown_section` asks whether the build config actually hands
those pins to kolla.

The plugins run in that order, and the report renders them the same way.
Each opens with the stage it guards. Each is independent and can be run alone
with `--plugin <name>`; every finding can be suppressed with an allowlist entry
(see "Allowlist"). Service names are compared as **key spaces**, normalising
`-`↔`_`; the checks never derive keys from output-variable or image names.

### Plugin: kolla_source_ref_phase

**Sourced — a build must consume sources upstream still regenerates.** For every
supported release, compares each `openstack_projects` ref in `osism/release`
`latest/openstack-<release>.yml` against the latest lifecycle phase opendev
actually publishes a tarball for. Upstream renames `stable/<release>` to
`unmaintained/<release>` and deletes the branch at EOL, but
tarballs.opendev.org goes on **serving** a retired name while it stops
**regenerating** it: a build still asking for
`<project>-stable-<release>.tar.gz` keeps succeeding, with its sources frozen at
the moment of the rename. Nothing fails, so nothing prompts the move.

The check is artifact-driven rather than branch-driven. The question is which
tarball the build consumes, and probing the published set answers it directly:
no upstream repository owner is needed per project, and the check self-limits at
EOL, where no later artifact exists and the frozen tarball is the only option.
Existence is one HEAD per candidate phase rather than a read of the per-project
index, because those listings are large (nova's is ~1.4 MB and 10k entries) and
timed out intermittently in practice, which for a nightly check means noise. A
ref that does not name the release is skipped: a project on its own branch
scheme (e.g. gnocchi at `stable/4.6`) does not follow the release lifecycle.

A probe that neither confirms nor denies — an outage, a throttled response —
leaves that ref **unverified** rather than clean, reported in its own block with
the failure kind. Reading "could not find out" as "no later phase is published"
would silently reinstate the blind spot this check closes; marking the affected
refs instead of aborting keeps one upstream hiccup from discarding every other
finding in the run.

Because the answer is what upstream publishes right now, no `--base-dir` can
stand in for it: the plugin declares `tarballs.opendev.org` in `EXTERNAL_HOSTS`,
and the driver refuses a local-only run that selects this plugin rather than
reaching the network unannounced.

    python3 src/check-drift.py --group kolla --plugin kolla_source_ref_phase

- **Reads:** `osism/release` `latest/openstack-<release>.yml` per supported
  release; `tarballs.opendev.org/openstack/<project>/` (one HEAD per candidate
  phase).
- **Fix:** set the ref to the latest published phase in
  `latest/openstack-<release>.yml`, and drop any downstream patch the newer
  sources already carry. Allowlist a project deliberately pinned to a frozen
  tarball.

### Plugin: kolla_build_conf_unknown_section

**Sourced — a pinned source must reach kolla under a name kolla reads.** For
every supported release, renders `osism/container-images-kolla`
`templates/<release>/kolla-build.conf.j2` with the `openstack_projects` of
`osism/release` `latest/openstack-<release>.yml`, the way
`src/generate-kolla-build-config.py` does, and checks every source section
(every section that sets `type`) against the keys of kolla's `SOURCES` at the
release's resolved kolla ref. Up to 2026.1 that is a dict literal in
`kolla/common/sources.py`; from 2026.2 on it is the top-level keys of
`kolla/common/sources.yaml`, which the check reads whenever the ref has it.
kolla ignores a
section that is not one of those keys **without a warning**. It then builds that
image from its default upstream URL, so the pin in the release file and any
patch prepared for that tarball have no effect, and the build still succeeds.

`kolla_source_ref_phase` cannot see this: it checks that the pinned ref is the
right one, and a correct pin still has no effect if it sits in a section kolla
never reads. The check renders the real template rather than copying its naming
rules, so it also catches a later template change or an upstream key rename.
Only the generator's project selection is copied (it skips `gnocchi`,
`novajoin`, `monasca` and projects without a version), because the generator is
a script and cannot be imported. If the generator changes which projects it
passes, update `_GENERATOR_SKIPS` to match.

    python3 src/check-drift.py --group kolla --plugin kolla_build_conf_unknown_section

- **Reads:** `osism/release` `latest/openstack-<release>.yml`,
  `osism/container-images-kolla` `templates/<release>/kolla-build.conf.j2`, and
  `openstack/kolla` `kolla/common/sources.yaml` (else `kolla/common/sources.py`),
  each per supported release.
- **Fix:** rename the section in the template to the key kolla uses for that
  source. One OSISM project can need more than one section, for example
  `neutron-vpnaas` feeds both `neutron-base-plugin-vpnaas-agent` and
  `neutron-vpnaas-agent`.

### Plugin: kolla_enablement_orphan

**Enabled — an enable flag must name a service upstream still defines.**
Flags an OSISM enable flag (`osism/defaults` `all/*.yml` `enable_X`) whose service `X` is
**absent from upstream kolla-ansible's enable-defaults at every supported
release** — the service was removed or renamed upstream, so the flag is stale.
Orphan means absent from the **union** across the release range; a service still
defined in any in-range release is not an orphan. Per-release upstream keys come
from the **top-level** enable-defaults only, whose location moves between
releases (the monolithic `ansible/group_vars/all.yml` at 2024.1/2024.2/2025.1, or
the split `ansible/group_vars/all/*.yml` dir at 2025.2+); `roles/*/defaults/`,
tasks, tests, and releasenotes are never read, so a reference-only mention does
not count as a definition.

The plugin ships `SCOPE = "explicit"`: it considers every `enable_X` flag with a
literal value, including dead `enable_X: "no"` cleanup flags for retired services,
which it surfaces so they can be removed. The OSISM-invented `enable_common` and
`enable_kolla_operations` have no upstream counterpart by design and are kept
allowlisted. (Only top-level `enable_<X>` defaults are matched, never
component-prefixed role defaults; if an OSISM flag ever needs the latter the check
fails closed and loud — a false-positive orphan, never a missed one — and the fix
is to extend `upstream_enable_keys` to union role-default keys.)

    python3 src/check-drift.py --group kolla --plugin kolla_enablement_orphan

- **Reads:** `osism/defaults` `all/*.yml`; `openstack/kolla-ansible`
  enable-defaults per resolved release ref.
- **Fix:** remove the stale `enable_<name>` from `osism/defaults`, or migrate it
  to the upstream replacement; if it is an OSISM invention, add an allowlist entry
  with a reason.

### Plugin: kolla_groupvars_missing

**Enabled — a required upstream global var must be mirrored.** The add-direction
mirror of `kolla_enablement_orphan`: flags an upstream kolla-ansible
`group_vars/all` top-level key that OSISM never mirrored, so it is undefined in
the deploy var context and aborts any role task that references it — the class
behind the 2025.2 `keystone_listen_port` failure (added upstream in the uWSGI
migration, never picked up by `osism/defaults`). Compares the **union** of
upstream `group_vars/all` keys across the supported release range against
everything OSISM supplies to the container's `group_vars/all`, from **both**
delivery paths: `osism/defaults` `all/*.yml` (via the generics gilt overlay)
**and** the rendered `container-image-kolla-ansible` `versions.yml`
(`openstack_release`, `openstack_previous_release_name`, the `kolla_*_version`
pins) — a var supplied only by the latter must not false-positive. Union across
releases because one `osism/defaults` snapshot must satisfy every supported
release at once (see "Release model" below); top-level keys only, compared
verbatim (an Ansible var name is an exact identifier).

    python3 src/check-drift.py --group kolla --plugin kolla_groupvars_missing

- **Reads:** `openstack/kolla-ansible` `group_vars/all` per resolved release ref;
  `osism/defaults` `all/*.yml`; `container-image-kolla-ansible`
  `files/src/templates/versions.yml.j2`.
- **Fix:** mirror the missing var into `osism/defaults` `all/*.yml` (copying
  upstream's definition — harmless when the service is off, correct when an
  environment enables it), or allowlist it with a reason if OSISM deliberately
  omits it. The most common allowlist case is a var for a service **OSISM does
  not ship/support at all** (never evaluated anywhere) — note this is a stronger,
  stable claim than "off in the base defaults", which an environment can override
  (metalbox enables ironic, so `enable_ironic_pxe_filter` bites there). Other
  cases: a var OSISM supplies another way, or an upstream typo.

### Plugin: kolla_mirror_verbatim

**Enabled — `001` must stay a verbatim mirror of upstream-newest.** Enforces
Convention X: the `osism/defaults` `all/001-*.yml` **layer** must equal upstream
kolla-ansible `group_vars/all` at the **newest** supported release
(`release_range[-1]`), compared as parsed YAML values
(jinja lives in string values and compares as strings). Every OSISM opinion lives
in a `099-*` file, never in `001`, and the allowlist is never a home for a
group_var. The sibling `kolla_groupvars_missing` only proves the upstream *union*
is *supplied somewhere* — it cannot see values or which file a key sits in, so it
cannot keep `001` pure; this check does.

The mirror is a **layer, not a file**: `001-aodh.yml`, `001-common.yml`,
`001-database.yml` … mirror upstream's own split `group_vars/all/*.yml` names,
and the layer is read as their merge in lexical filename order with the last
file defining a key winning — Ansible's own group_vars merge order, which
upstream itself relies on (it defines the seven `database_*` keys in both
`common.yml` and `database.yml`, and `database.yml` wins). Comparing the merged
layer rather than one file is what lets the mirror be split per upstream service
without the check having to know how it was split.

Each deviation is one of three shapes, and the finding prints the exact
destination to move the key to:

- **absent from `001`** (upstream-newest defines it) → mirror the upstream
  key+value verbatim into the `001` file matching the upstream file the key
  lives in (`all/001-<upstream group_vars file>`), or into the layer
  (`all/001-*.yml`) when upstream has no per-service home to name — the
  monolithic `group_vars/all.yml` layout of 2025.1 and earlier.
- **value differs** → restore the upstream value in `001`; put OSISM's value in
  `099-*` (plain, or an `openstack_version` gate if it varies by release).
- **in `001`, not upstream-newest** → remove from `001` and route it: **delete**
  if another OSISM layer (`099-*` / overlay / `versions.yml.j2`) already supplies
  it; **`010-<L>.yml`** (self-retiring, `L` = newest older release still defining
  it) if an older supported release still has it — parent spec D8, not `099`, not
  the allowlist; **`099-*` custom-features** if OSISM-invented.

    python3 src/check-drift.py --group kolla --plugin kolla_mirror_verbatim

- **Reads:** `osism/defaults` `all/001-*.yml` (the whole layer, merged in
  filename order); `openstack/kolla-ansible` `group_vars/all` at the newest
  release's resolved ref, with the filename each key comes from (to name the
  destination file), plus each older release's keys (to classify a dropped key
  and pick its `010-<L>` home).
- **Fix:** as printed per shape — mirror into `001`, or move the OSISM delta to
  `099-*` (opinions) / `010-<L>.yml` (dropped upstream keys). Never allowlist a
  group_var (Convention X).

### Plugin: kolla_orphan_config

**Enabled — companion config must not outlive its service.** For each service
`kolla_enablement_orphan` reports as orphaned (minus the allowlisted OSISM
inventions), this flags every dead companion and image-definition var
(`<service>_*`) across `osism/defaults` `all/*.yml`, grouped by file. The
`enable_<name>` flag itself is left to `kolla_enablement_orphan`; this catches the
`<service>_port`, `<service>_tag`, `<service>_*_image` and similar vars that would
otherwise dangle after the flag is removed.

    python3 src/check-drift.py --group kolla --plugin kolla_orphan_config

- **Reads:** `osism/defaults` `all/*.yml` (orphan set derived via
  `kolla_enablement_orphan`).
- **Fix:** remove these vars from the listed `osism/defaults` file, or allowlist
  any intentionally kept (an OSISM invention with no upstream service).

### Plugin: kolla_version_gate_orphan

**Enabled — defaults must not keep content for a retired release.** The
release-lifecycle counterpart to `kolla_orphan_config`: both report dead content
in `osism/defaults`, that one for a service upstream removed, this one for a
release OSISM no longer supports. Two kinds of reference outlive a retirement
without anything failing on them, and both are compared against the supported
range (`release_range`, the `latest/openstack-*.yml` file set):

- a **version gate** — `openstack_version in ['A', 'B']` — selecting a value for
  particular releases. Once a listed release leaves the range that branch can
  never be taken again. `parse_version_gates` matches the single idiom the
  repository uses (`in` and its `not in` form over a bracketed list of quoted
  literals) inside `safe_load`ed values, walking maps and lists since a gate can
  sit anywhere in a value; the rest of the expression is ignored on purpose
  rather than trying to evaluate jinja.
- a **per-release compat file** — `all/010-<release>.yml`, the layer
  `kolla_mirror_verbatim` routes upstream-dropped keys into (parent spec D8).
  Its own header says to delete it once that release leaves the range, and
  nothing checked that it was. The name has one definition,
  `enablement.per_release_file`, shared by the check that fills these files and
  this one that retires them, so the two cannot disagree about it.

No other check sees this. The rest of the defaults-reading checks ask whether a
var *name* exists upstream (`kolla_image_orphan`, `kolla_enablement_orphan`),
whether an orphaned enable flag anchors it (`kolla_orphan_config`), or whether a
*value* matches upstream and only inside the `001` mirror
(`kolla_mirror_verbatim`). The staleness here is in neither the name nor the
value but in the gate condition, which nothing read — a `victoria` gate sat in
the image catalogue for years unnoticed. It is the mirror image of
`kolla_source_ref_phase`: that check catches a reference that should have moved
*forward* when a release changed phase, this one a reference that should have
been *dropped* when a release was retired.

Findings are **advisory** and do not fail the run. A gate on a release that can
no longer be deployed may still be load-bearing for an upgrade *from* it — the
deploy scripts read the release from the running kolla-ansible image label
precisely to handle the mid-upgrade state — so "outside the supported range"
means *confirm this is still needed*, not *this is a defect*. The two shapes
render as separate blocks: deleting a whole file is a different action from
editing an expression. Scope is `osism/defaults` only; the same release gating
exists in shell `case` statements in `testbed`, `metalbox` and
`container-image-kolla-ansible`, which the retirement checklist in the docs
guide covers by naming each file instead — a `case` parser would have to handle
`;;&`, `;&`, nested `case`, arms sharing a line, quoting and heredocs, and a
subtle mis-parse yields a silent false negative, the very failure this check
exists to prevent.

    python3 src/check-drift.py --group kolla --plugin kolla_version_gate_orphan

- **Reads:** `osism/defaults` `all/*.yml` (gate expressions, and the `010-*`
  filenames from the directory listing); `osism/release`
  `latest/openstack-*.yml` (the supported range). Both inputs are OSISM
  repositories, so the plugin declares no `EXTERNAL_HOSTS` and runs unchanged
  under `--base-dir` without `--remote-fallback`.
- **Output:** each gate is listed with the release(s) it names that fall outside
  the range, e.g. `mariadb_image (victoria)`, and the summary spells the range
  out (`2024.1–2026.2`), so a reader can tell a long-retired release from one
  newer than the range during onboarding. Compat files are listed bare; their
  name already carries the release.
- **Fix:** drop the retired release from the gate — if that leaves the condition
  matching nothing, remove the conditional and keep the value that remains — or
  delete the `010-<release>.yml` whose release has left the range. Allowlist a
  gate deliberately kept for an upgrade from that release.

### Plugin: kolla_image_orphan

**Built — an image-catalogue entry must not outlive its upstream role.** The
image-catalogue-driven complement to the enable-flag-driven
`kolla_enablement_orphan` → `kolla_orphan_config` path. That path only flags a
removed service's companion vars while OSISM still defines its `enable_<svc>`
flag; a service upstream removed for which OSISM never had an enable flag leaves
its `<svc>_image` / `<svc>_tag` catalogue entries undetected. This check keys off
the catalogue instead: for each OSISM kolla `*_image` (excluding `*_image_full`)
and `*_tag` var in `osism/defaults` `all/*images-kolla*.yml`, it flags the var
when its **name** is absent from upstream kolla-ansible role defaults across
**every** supported release. It is a pure variable-name set-diff over the union
of supported refs — no image-name resolution or alias chains — and both suffixes
are tested independently. Restricting to the `*images-kolla*` catalogue glob
keeps non-kolla images (ceph, cilium, k3s) out of the comparison. An empty OSISM
catalogue match or an empty upstream union is a hard error, since either would
turn the set-diff into a silent all-clear or a mass false positive.

    python3 src/check-drift.py --group kolla --plugin kolla_image_orphan

- **Reads:** `osism/defaults` `all/*images-kolla*.yml`; `openstack/kolla-ansible`
  `ansible/roles/*/defaults/main.yml` (`*_image` / `*_tag`) per resolved release
  ref, unioned across the supported range.
- **Fix:** remove the orphaned `<svc>_image` / `<svc>_tag` var from the listed
  catalogue file, or allowlist any intentionally kept (an OSISM-built image with
  no upstream kolla-ansible role, e.g. mariabackup, tempest).

### Plugin: kolla_secrets_orphan

**Enabled — a secret must not outlive its service.** Per release, compares the top-level keys of the OSISM
kolla secrets template (`cfg-cookiecutter`
`environments/kolla/secrets.yml.<release>`) against upstream kolla-ansible's
authoritative `etc/kolla/passwords.yml` at that release's resolved ref. A key in
the OSISM template with no upstream counterpart is an orphaned secret (the service
that consumed it was removed upstream). The comparison is per release, not
unioned. Keys are extracted with a line regex rather than a YAML load, because the
template values are jinja/cookiecutter placeholders that do not parse as YAML; a
release with no OSISM template is skipped, not an error.

    python3 src/check-drift.py --group kolla --plugin kolla_secrets_orphan

- **Reads:** `cfg-cookiecutter` `environments/kolla/secrets.yml.<release>`;
  `openstack/kolla-ansible` `etc/kolla/passwords.yml` per resolved release ref.
- **Fix:** remove the orphaned secret from the cfg-cookiecutter template (and
  regenerate environments), or allowlist it if it is an OSISM-invented secret.

### Plugin: kolla_retired_patch_orphan

**Retired-patch orphan — a 099-kolla.yml key whose only consumer was a
carried patch that has been dropped for the newest release.**
Three conditions must all hold for a key to be reported:

1. **Patch-consumed** — the key appears (word-boundary match) in at least one
   file under `container-image-kolla-ansible patches/<older-release>/` for some
   older supported release.
2. **Patch-absent** — the key appears in _no_ file under
   `patches/<newest-release>/`.  A `.disabled` patch at the newest release
   **counts as a consumer** and prevents a report: `.disabled` is the
   bring-up parking state, not retirement.  This rule is evidence-based:
   `Add 2025.1 build` (osism/container-image-kolla-ansible#808) created
   `patches/2025.1/` with five patches parked as `.disabled`, and
   osism/container-image-kolla-ansible#809–#812 ("fix `<patch>`") adapted
   and re-enabled four of them within the same cycle.  The check fires only when
   a file _disappears_ from the newest release directory.  There is
   deliberately no "disabled for N consecutive releases" heuristic: it would
   accept the latency of `kolla-operations.patch`, which was parked for two
   cycles, as the right trade for avoiding false positives during bring-up.
3. **Upstream-absent** — upstream kolla-ansible does not define the key as a
   top-level default at _any_ supported release, in either
   `ansible/group_vars/all` **or** `ansible/roles/*/defaults/main.yml`.

**Why neither `group_vars/all` alone nor a whole-tree textual scan is correct:**
The upstream test is definition-based over two locations.  `group_vars/all`
alone misses keys defined only in a role's defaults (`horizon_listen_port`,
`octavia_certs_work_dir`).  A textual search of the whole `ansible/` tree
counts references in template values or task bodies as definitions, silently
suppressing real findings; it also misses nothing that `top_level_keys()` would
catch.  Measured difference on 2026-09-01: definition-based yields 16 candidates
where whole-tree-textual yields 14; the two extras are `certificates_dir` and
`kolla_install_type` (referenced upstream but defined elsewhere), and neither is
patch-consumed, so the report is identical in practice.  Accept the two extra
candidates — they are the honest reading of "upstream defines it".

**Why matching is on patch content, not filename:**
osism/container-image-kolla-ansible#942 renumbered every patch in
`patches/2026.1/` to an `0001-*.patch` form.  A filename-based check would
have broken at that commit; content-based matching is rename-proof.

**Release-ref resolution:** `release_to_ref` is always used to resolve a release
to its upstream ref — never by string-formatting `stable/<release>`.  This matters
because 2024.1 resolves to `unmaintained/2024.1` and 2024.2 to the `2024.2-eol`
tag.  A first sizing pass that assumed `stable/` for all five releases silently
dropped two of them from the upstream union and produced an inflated candidate set
(six keys looked orphaned and were correctly retained once 2024.1 and 2024.2 were
included).

**Chain-overlap skip:** Keys owned by a dead, non-allowlisted service are skipped;
`kolla_orphan_config` already reports them through the service-keyed chain.  The
plugin uses `kolla_orphan_config.dead_service_set()` — the allowlist-filtered dead
set — rather than raw `orphan_ids()`, so an allowlisted service's keys are _not_
excluded here.  Using the raw set would mean that `kolla_operations_*` keys
(allowlisted as an OSISM invention) go unreported by both plugins simultaneously.

**Fail-closed guard:** A missing or empty `patches/<newest>/` directory raises
`SourceError` rather than treating it as "no consumers at the newest release".
The motivating window: `latest/openstack-2026.1.yml` existed in `osism/release`
before `patches/2026.1/` existed in `container-image-kolla-ansible`.  In that
window "no patch references this key" is absence of evidence, not evidence of
absence.  A missing _older_ `patches/<rel>/` is treated as "no consumers at that
release" (`missing_ok=True`) — a missing older directory can only shrink the
candidate set, never manufacture a false positive.

The same rule covers the individual patch files.  Every path the scan reads came
from the directory listing at the same ref, so a read that fails is a timeout, a
throttled response or an outage — never "this file is absent".  It raises rather
than being skipped: skipping one at the newest release drops a consumer and
reports a live key as retired, and skipping one at an older release drops the
only evidence the key was ever consumed and suppresses a real finding.  Either
way the report would still look complete.

**Findings split into two blocks, by whether anything changed at this release.**
Whether the retired patch was still _applied_ at the release it was last carried
in, or was already parked as `.disabled`, decides what the finding means — and a
`.disabled` suffix buried in a path is the wrong place to hide that difference:

- **applied when last carried** — the patch was live through the previous
  release, so dropping it stopped the behaviour it implemented.  Remediation is
  to decide whether that behaviour should be restored, via a patch for the new
  release or a native equivalent.  Restoring it clears the finding with no edit
  to `osism/defaults` at all — the key is consumed at the newest release again,
  so condition 2 (patch-absent) no longer holds.  `kolla_disable_python_deprecation_warnings`
  is the worked example, and it went that way: a replacement patch restored the
  setting for 2026.1's uWSGI services.  Retiring the behaviour instead does
  _not_ mean removing the key while an older supported release still applies
  the patch.
- **already `.disabled` when last carried** — the key stopped having an effect
  _at the newest release_ when the patch was parked, not when it was deleted;
  deleting it only made the dead key visible.  Nothing changed at the newest
  release — which is not the same as nothing changing anywhere, and does not
  make the remediation a plain removal: the key is still live wherever the patch
  is still applied.  The six `grafana_*_paths` / `prometheus_*_paths` keys whose
  only consumer was `kolla-operations.patch` are this case — parked at 2025.1
  and 2025.2, still applied at 2024.1 and 2024.2 — the predicted cost of the
  parking rule in condition 2, landing exactly as expected.

The split is carried by per-entry `summary` / `remediation` overrides
(`DriftEntry.summary`), which is what `report.py` groups on, so the two kinds
render as separate blocks.  A key consumed at that release by both an applied and
a parked patch counts as applied, and the applied file is the one named.

**Each finding names the live release range.** The per-release patch state —
applied, parked (`.disabled`) or absent — is the same fact that decides which
block a finding lands in, so the plugin has it for every release and prints it:

    still consumed at 2024.1, 2024.2 (patch active); dead at 2025.1, 2025.2
    (patch parked) and 2026.1 (patch absent)

It opens the `Fix:` text rather than sitting only in `found`, because `report.py`
renders `found` only for `SHOW_VALUES` plugins — and because `remediation` is
part of its grouping key, so keys sharing a range state it once and keys with
different ranges split into blocks with the right boundary each.

**The remediation states a constraint, it does not order an edit.** A key whose
patch is still applied at an older supported release must not simply be removed
from `all/099-kolla.yml`: that layer is release-independent, so the removal
lands at those releases too. The text says so, and names a `099`
`openstack_version` gate below the boundary — the release after the newest live
one, which is not the same as the oldest dead one when a patch was parked and
later revived — as the instrument for keeping the key at the older releases
only. It stops there. The check measures where the patch is applied, which
settles that a plain removal is wrong but not which instrument replaces it: it
has not measured whether the behaviour is being retired (the applied class asks
the reader to decide, and the first such finding was resolved by restoring the
patch at the newest release instead), whether the key's value can carry an
`else` branch, or whether anything outside the patch set still reads the key at
the newest release. Only a key live at no supported release gets a plain
"remove it".

Gating does not clear the finding — detection is key-name only, so a gated key
is still a top-level key — and the closing sentence says so. It does not say
the finding recurs "until the key is gone": a consumer restored at the newest
release clears it with the key still defined, and an allowlist entry added by
that reader would go stale as soon as their patch landed.

**Findings are advisory** (`severity="advisory"`, exit 0) — both blocks — because
the check tests "consumed", not "functional": a customer kolla config overlay can
consume a key through a stale fork of an upstream template, keeping the key live
without making it work.  Either way the key may also simply be allowlisted if it
is deliberately kept.

    python3 src/check-drift.py --group kolla --plugin kolla_retired_patch_orphan

- **Inputs:** `defaults all/099-kolla.yml`; `container-image-kolla-ansible
  patches/<release>/` (all files, every supported release); `openstack/kolla-ansible
  ansible/` (group_vars/all and roles/*/defaults/main.yml, per resolved release ref).
- **Fix:** confirm the key is still wanted. A consumer restored at the newest
  release clears the finding outright. Otherwise the key must not simply be
  removed from `osism/defaults all/099-kolla.yml` while an older supported
  release still applies the patch — that layer is release-independent, so the
  removal lands there too; the instrument for keeping it at those releases only
  is a `099` `openstack_version` gate below the boundary the finding names.
  Remove it outright only when no supported release still applies the patch.
  Gating leaves the key defined, so allowlist it with a reason to close the
  finding.

### Plugin: kolla_enablement_build

**Enabled → built — an enabled service must be in the build set.** For each supported release R, an OSISM-enabled kolla service
(`osism/defaults` `all/*.yml` `enable_X: "yes"`) that is **buildable
upstream** at R (a `docker/X` dir exists in `openstack/kolla` at R's ref) must
appear in OSISM's **build set** for R — `osism/release`
`latest/openstack-R.yml` under `infrastructure_projects` or `openstack_projects`.
An enabled, buildable service absent from the build set is flagged: nothing builds
its image. The upstream `docker/` universe is the scope filter, so feature flags
with no image (`enable_neutron_qos`, …) are naturally out of scope — no alias
table.

This check is **range-aware**: the supported releases derive from the
`release/latest/openstack-*.yml` file set (override with the `releases:` config
key), and the comparison spans that whole range for the reason set out in
"Release model and why the range-aware checks use unions". Each release resolves
to a real upstream ref via a probe —
`stable/<r>` → `unmaintained/<r>` → `<r>-eol` → `<r>-eom`, first that exists —
because OSISM keeps building releases upstream OpenStack has moved past EOL.
Override a specific ref with `release_refs: {kolla: {"2024.2": "2024.2-eol"}}`. A
release that resolves to no ref is a hard error, not a silent skip.

    python3 src/check-drift.py --group kolla --plugin kolla_enablement_build

- **Reads:** `osism/defaults` `all/*.yml`; `osism/release`
  `latest/openstack-<release>.yml`; `openstack/kolla` `docker/` (`kolla/docker/`
  from 2026.2 on) per resolved ref.
- **Fix:** add the service to `infrastructure_projects` or `openstack_projects`
  in the release file, or allowlist it if it is intentionally not built.

### Plugin: kolla_version_chain_upstream

**Built → version-pinned — a built service must have a version pin.** Lists the top-level service
directories of `openstack/kolla` `docker/` (at the ref of the newest supported
release, `release_range[-1]`) and flags any whose normalised name has **no** `versions['<key>']`
line in the kolla-ansible
template — an upstream-built service with no version pin wired. The comparison is
one-way (upstream → template) and does not fold in the producer's keys, so a
service present in the producer but missing a template line still flags here.

    python3 src/check-drift.py --group kolla --plugin kolla_version_chain_upstream

- **Reads:** `openstack/kolla` `docker/` (`kolla/docker/` from 2026.2 on) at the
  newest resolved ref;
  `container-image-kolla-ansible` `files/src/templates/versions.yml.j2`.
- **Fix:** add a `versions['<name>']` line to the template to pin the image (and
  wire the producer); if intentionally unpinned, add an allowlist entry with a
  reason. Build-base layers (`base`, `openstack_base`) and naming/variant or
  supporting images with no distinct version key are carried in the shipped
  allowlist.

### Plugin: kolla_version_chain_inner

**Version-pinned — a version pin must resolve to a value.** The producer
(`container-images-kolla`) emits an SBOM mapping each tracked service to a
concrete version via `SBOM_IMAGE_TO_VERSION` in `src/tag-images-with-the-version.py`.
The consumer (`container-image-kolla-ansible`) renders one line per service in
`files/src/templates/versions.yml.j2`:

    kolla_<svc>_version: "{{ versions['<svc>']|default(openstack_version) }}"

A `versions['<key>']` key referenced in the template but **absent** from the SBOM
map is never produced, so the line silently falls back to the coarse
`openstack_version` — an inert pin, with no error. This plugin flags exactly those
keys, and **classifies** each: if OSISM actually deploys the service (enabled in
`all/*.yml` and buildable in `openstack/kolla` `docker/` at the newest supported
release) the right fix is to
**wire the SBOM key**; otherwise the template line is dead and should be
**removed**. The report renders the two buckets as separate blocks, each pointing
at the repo to edit.

    python3 src/check-drift.py --group kolla --plugin kolla_version_chain_inner

- **Reads:** `container-image-kolla-ansible` `files/src/templates/versions.yml.j2`;
  `container-images-kolla` `src/tag-images-with-the-version.py`;
  `osism/defaults` `all/*.yml`; `openstack/kolla` `docker/` (`kolla/docker/` from
  2026.2 on) at the newest resolved ref.
- **Fix:** wire the key into `SBOM_IMAGE_TO_VERSION` if OSISM deploys it, else
  remove the dead template line; allowlist keys meant to default.

### Plugin: kolla_inventory

**Deployed — a deployed service must have inventory groups.** Compares the ansible group names (INI section headers) of upstream
`openstack/kolla-ansible` `ansible/inventory/multinode` against the union of
group names in the OSISM inventory files `generics/inventory/50-kolla` and
`51-kolla`. A group present upstream but absent locally is flagged (one-way,
upstream → local) — the failure mode behind generics#599 (neutron 2025.2 groups)
and #601 (ironic-dnsmasq). Each flagged group's upstream **members** (child
groups or hosts) ride in the `expected` field, so a red line tells a maintainer
what to add. Subsumes the retired `check-kolla-inventory.py`.

**Range-aware:** multinode is read at **every** supported release's resolved ref
(`stable/<release>` → `unmaintained/` → `-eol` → `-eom`), not at the single
pinned kolla-ansible ref, because OSISM ships one inventory for every release it
builds while upstream renames groups per release. 2026.1 renamed
`kolla-toolbox` → `kolla_toolbox` and `kolla-logs` → `kolla_logs`; the OSISM
inventory keeps the hyphenated spelling, so those two 2026.1 plays select no
hosts and deploy nothing — silently, with no failed task. A check pinned to one
ref cannot see it. So the finding set is the **union** over the range: a group
missing at *any* supported release is flagged, and a renamed group needs both
spellings in the OSISM inventory for as long as both releases are supported.
One entry per group (not per group-and-release, so the shipped allowlist keeps
matching by bare group name), with the releases that want it named in
`expected`; **members** come from the last release in the range order.

    python3 src/check-drift.py --group kolla --plugin kolla_inventory

- **Reads:** `openstack/kolla-ansible` `ansible/inventory/multinode` (per
  resolved release ref); `generics/inventory/50-kolla` and `51-kolla`.
- **Fix:** add the group and its members to `50/51-kolla`; if the service is
  intentionally not deployed, add an allowlist entry with a reason (often
  `match: prefix` — see below). Base-infra groups the OSISM overlay assumes exist
  in the environment inventory are carried in the shipped allowlist.

## Allowlist

`src/drift-allowlist.yml` holds structurally-intentional exceptions — not a
baseline of everything currently drifted. Each entry needs `plugin`, `image`, and
a non-empty `reason`; optional `alias` and `found_src` narrow the match.

By default an entry matches a drift's `image` **exactly**. An entry may set
`match: prefix` to also match sub-groups, using the ansible group-name separators
`-` and `:` as boundaries:

    - {plugin: kolla_inventory, image: cyborg, match: prefix, reason: not deployed}

matches `cyborg`, `cyborg:children`, and `cyborg-agent:children`, but **not**
`cyborgx`. `image` must be non-empty in either mode.

**Stale entries are a hard error.** An allowlist entry (exact or prefix) that
matches no real drift is reported as a **stale allowlist** entry and makes the run
exit non-zero — a dead exception is a bug, not a silent no-op. Detection is scoped
to the plugins that actually ran (a `--plugin` run only judges that plugin's
entries) and is skipped under `--no-allowlist`. Remove an entry once its drift is
fixed.

**A reason must hold on every supported series, and nothing checks that it
does.** Stale detection proves only that an entry still matches a finding, not
that its `reason` is still true. A reason that states a fact about upstream
(the service is not deployed, the image has no distinct version key, it is
wired via `versions['<key>']`) can go false while the finding it covers stays
the same, because the upstream change happened below the plugin's granularity.
Example: kolla 2026.1 removed `docker/letsencrypt/letsencrypt-webserver`, but
`docker/letsencrypt/` remained, so `kolla_version_chain_upstream` kept raising the
same `letsencrypt` finding. The entry covering it, "wired via
`versions['letsencrypt_lego']` / `['letsencrypt_webserver']`", kept matching
although `letsencrypt_webserver` no longer resolved on 2026.1. When a new
OpenStack series is added, re-read every reason of that kind against the new
series and fix or remove the entries that no longer hold. Reasons that state a
policy (rolling by design, OSISM-built, provided by the environment inventory)
do not depend on the series.

## Release model and why the range-aware checks use unions

To read the range-aware plugins correctly (or write one), you need the OSISM
defaults release/bake model:

- **`osism/defaults` is a single-tip repo.** It has one line of history (`main`
  plus feature branches) and dated release **tags** like `v0.20260701.0`. There
  are **no** per-OpenStack-release branches of defaults.
- **A defaults tag is baked into each `osism/release` manifest at release-cut
  time.** In `osism/release`, `latest/base.yml` and every
  `latest/openstack-<rel>.yml` carry a renovate-managed
  `defaults_version: '<tag>'`. An already-cut manager version freezes an older
  tag — e.g. `10.1.0/base.yml` pins `v0.20260526.0` while `latest/base.yml` pins
  `v0.20260701.0`.
- **One defaults snapshot serves every supported release.** Within a single
  manager version, one `defaults_version` is shared across **all** supported
  OpenStack releases: in `latest/`, `openstack-2024.1.yml … openstack-2025.2.yml`
  all pin the same `defaults_version`. So that one `osism/defaults` snapshot must
  be simultaneously correct for every supported release (2024.1, 2024.2, 2025.1,
  2025.2).

The range-aware kolla plugins therefore read `osism/defaults` at its single tip
(`remote.branch = main`, unpinned) and compare it against the **union** of the
per-release upstream refs across the supported range (`release_range` /
`release_to_ref`). Both directions need the union, for slightly different
reasons:

- **Removal direction** (e.g. `kolla_enablement_orphan`): a service or flag is
  only an orphan if it is absent from upstream at **every** supported release.
  The one defaults tip must not break **any** supported release, so anything a
  still-in-range release defines is still needed — comparing against the union is
  the conservative choice that avoids false orphans.
- **Add direction** (e.g. `kolla_groupvars_missing`): a var is missing if
  upstream defines it at **any** supported release and OSISM lacks it — because
  that one defaults tip has to satisfy every supported release at once.

`osism/generics` is single-tip in exactly the same way — one inventory serves
every supported release — so `kolla_inventory` reads it at its tip and takes the
same add-direction union over the per-release upstream `multinode`.

## Adding a plugin

A plugin is a module under `src/osism_drift/drift/` exposing:

    NAME: str
    DESCRIPTION: str
    INPUT_FILES: list[tuple[str, str]]    # (repo_key, repo_relative_path) — for --help
    SUMMARY: str                          # "{n} ..." lead line for the report (must contain {n})
    REMEDIATION: str                      # the Fix: line for the report
    def run(config, allowlist, verbose: bool = False) -> list[DriftEntry]

`run()` reads inputs via `source.read(repo_key, rel_path, config)` /
`read_optional` / `list_dir` (GitHub by default, or a local checkout discovered
under a `--base-dir`; the `repo_key` underscores convert to hyphens in the
dir/URL). Build a `DriftEntry` (`osism_drift.model`) per finding and pass each
through the allowlist in one step:

    entry = allowlist.apply(entry)   # returns it unchanged, or as an allowlisted copy

Register the module in `src/osism_drift/drift/__init__.py`
(`KOLLA_PLUGINS = [...]`, in lifecycle order) **and** add a
`plugins.<NAME>: {enabled: true}` stanza to
`src/drift-config.yml` (a plugin absent from config is skipped; a registry
test guards that every registered plugin is enabled). A new repo needs no config —
it is fetched remotely by default, or discovered by name under a `--base-dir`.
Mirror the test pattern in `tests/kolla_drift/`: synthetic fixtures laid out as
`fixtures/<repo-dir>/...` plus a `Config(..., base_dirs=(str(FIXT),))`.

Then **document it in the group's doc**: a section of its own alongside the
other plugins, opening with the stage it guards, then the command, then the
**Reads:** and **Fix:** bullets. This is part of adding a plugin, not a
follow-up. `kolla_source_ref_phase` merged without a section, which left its
module docstring as the only description of a check an operator meets as a red
line in a nightly report — and nothing about the run points at that docstring.
