# Companion Compose release procedure

## Authority and scope

`bridge/compose.yaml` is the base. `bridge/compose.production.yaml` is the
production overlay for the two replaceable services. The Makefile delegates to
`bridge/deploy.py`; it does not change the default target. Run from the
consolidation checkout. The Compose project name remains `blackbox-companion`;
the project directory is the primary checkout's `bridge` directory so existing
relative bind paths and named volumes retain their identities. Keep that
checkout and the consolidation checkout at their documented paths.

Only Caddy and blackbox-bridge are replaced. Qdrant, query Ollama, desktop
Ollama, the ChatGPT tunnel, and the model initialization lifecycle remain
outside the replacement operation. No dependency is started or rebuilt by
the release target. The existing credentials, TLS state, network, PhotoKit
bindings and editorial policy settings are reused. Do not copy secrets into
this repository or print resolved Compose configuration.

## Reconciliation receipt

At inspection, both services ran `app-189fcdd`, with OCI source revision
`189fcddb5daab1a7ebb0eda831ca7ed9ef75858c`. Caddy referenced 18 Compose
files and the bridge 35; their combined historical overrides were archived
privately under `.runtime/deployment-archive/73931451ddb765ae` (51 files,
with checksums and original paths in its manifest). The original files remain
in place because running containers still reference them. The archive may
contain secrets; its directory and files are restricted to the local user.
The tunnel's mounted configuration matched the canonical file byte for byte.

The overlay supplies the active image references and bridge policy environment.
The base supplies mounts, ports, network and remaining service definitions.
The audit compares resolved core service definitions, live environment and
mount identities, checks the tunnel configuration, checks service health,
executes the existing authenticated bridge health probe, verifies anonymous
operator rejection and validates the dashboard TLS response using the existing
Caddy CA. It never prints resolved credentials. Historical candidate images
remain untouched; inspect them with `docker image ls`. No pruning is part of
this procedure.

The current rollback receipt is
`.runtime/deployment/rollback-a355d83cf4c88cb4.json`. It records image IDs,
rollback tags and mount identities. Existing volumes include
`blackbox-companion_caddy-data`, `blackbox-companion_caddy-config`,
`blackbox-companion_blackbox-data`, `blackbox-companion_blackbox-browser`,
and `blackbox-companion_blackbox-spool`. Preserve these and the
`blackbox-companion_default` network. Rollback tags retain the inspected
running images; they are not rebuilt.

## Build and qualification

Requirements: Docker Compose v2, Git, Make, Python 3.12 or later, and the
existing local Docker context. Build from a committed Git ref, never the
working tree. The build uses a Git archive, pinned base image digests, and
`bridge/requirements.release.lock` with dependency resolution disabled and
`pip check`. A private build receipt records the source revision, image IDs,
tags and base digests. Existing tags must match that receipt. The Debian package
repositories used by the upstream Dockerfile are not snapshot pinned; rebuilds
on a different date can differ in OS packages. Preserve the qualified image
IDs and rollback images rather than assuming byte-identical rebuilds.

The qualified candidate for PR #51 was
`65b5187182944ee0957f00e1b0332dc27066f83c`:
dashboard `sha256:a16c753631edc176093369e3de83f71ad3a377304c11cd4aa0208f68109074fa`,
bridge `sha256:cee837df9486ee167b6419c03faf3c68f0ee8c6b3880d2fd03f0c3cd9c76300e`.
Both have the matching OCI revision label. The bridge imported successfully
with networking disabled and an isolated temporary data directory; composition,
destination receipt and operator authentication routes were present. The
source delta includes bridge editorial and destination changes, so both services
are required. This checks route availability, not real PhotoKit playback or
production media rendering. Neither was initiated.

## Commands

From the primary checkout, fetch the desired branch. The consolidation
worktree is `.runtime/compose-consolidation`:

```sh
git fetch origin
make -C .runtime/compose-consolidation release-build RELEASE_REF=origin/frontend/media-first-product-migration
make -C .runtime/compose-consolidation release-audit
make -C .runtime/compose-consolidation release-archive
make -C .runtime/compose-consolidation release-snapshot
```

These commands do not replace running services. Review the build and rollback
receipts before explicitly deploying. The deployment command is:

```sh
make -C .runtime/compose-consolidation deploy RELEASE_REF=origin/frontend/media-first-product-migration
```

Deployment verifies the build receipt and image IDs, audits and snapshots the
current running services, then recreates only Caddy and the bridge with
`--no-deps --no-build --pull never`. It checks image IDs, mount identities,
health and authentication. It does not merge or publish the PR. If activation
fails, use the rollback receipt printed before activation:

```sh
make -C .runtime/compose-consolidation rollback ROLLBACK_RECEIPT=/absolute/path/to/rollback-....json
```

Rollback validates the saved image IDs and mount identities before recreating
the two services. It does not require the failed services to be healthy.
Do not delete historical configuration until the new configuration is active
and verified; the current audit reads the files referenced by running
containers. After successful deployment, retain the private archive, receipts
and rollback images according to the existing retention policy.

## Qualification boundary

The live audit, archive, snapshot, image build and isolated bridge route smoke
check were performed. Production was not deployed or restarted. Full native
PhotoKit authorization, real media playback and production editorial execution
remain runtime acceptance checks after an authorized deployment. No media was
acquired, rendered or published.
