# Architecture and maintenance

## Native Kodi distribution

The bootstrap contains a single `addon.xml` for `repository.dmnc.aio-repo` version `0.0.1`. Its only directory points to the self catalog and its SHA-256 file on the GitHub `distribution` branch. The self catalog contains the current production AIO manifest. The matching versioned ZIP and SHA-256 sidecar are in the stock Kodi package layout under `packages/`.

The production add-on adds one `<dir>` per combination of upstream package base URL and Kodi version range. These directories read filtered XML from the same GitHub branch. Each directory uses its publisher's HTTPS data URL. If a publisher uses a noncanonical filename or folder layout, the catalog carries Kodi's native relative `<path>` for that entry. The build reads all other metadata from the original ZIP manifest. The downloaded package and its embedded manifest are unchanged. Artwork paths remain as supplied by the publisher and depend on the files it exposes at the corresponding data URL.

A single AIO data URL cannot route arbitrary external ZIPs. Kodi associates each catalog entry with its directory's data URL, constructs the usual `id/id-version.zip` path by default, and validates the eventual path against the repository's configured data directories. Kodi combines the matching directories' catalogs. Pointing those directories at full upstream catalogs would expose their individual add-ons. The filtered XML resolves both concerns without a custom Kodi service, redirect server or package mirror. [Kodi directory matching and path checks](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/Repository.cpp#L45), [Kodi catalog path parsing](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/addoninfo/AddonInfoBuilder.cpp#L364)

Kodi records each installed repository add-on with its own ID as its origin, including AIO when it is installed from the bootstrap ZIP. A third-party repository subsequently exposes its own catalog and receives upstream updates to its listed add-ons. The repository add-on itself receives upstream updates if its own publisher lists newer copies of it. Some publishers require a manual reinstall when their repository add-on changes. Removing an entry from the AIO catalog only changes what AIO offers. Kodi keeps any already installed repository and its separate origin. [Kodi installer origin rules](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonInstaller.cpp#L823), [Kodi update selection](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonRepos.cpp#L200)

Kodi 21.3 pins a repository installed from ZIP when its version cannot be matched to the latest version known for its own origin. On a fresh profile, that includes installing the bootstrap before Kodi has read its self catalog. When the catalog has refreshed, the user selects the latest AIO version once from **Versions**. This uses Kodi's native repository installer and clears the version pin when the latest package is installed. AIO keeps the one-time ZIP installation and uses the normal Kodi update policy for later releases. [Kodi version pinning](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonInstaller.cpp#L796), [Kodi Versions dialog](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/gui/GUIDialogAddonInfo.cpp#L338)

Kodi can also pin a newly installed external repository before it has read that publisher's own catalog. An update selection or enabling **Auto-update** in that repository's Kodi information dialog uses its registered upstream origin. This pin only applies to the repository add-on itself.

## Configuration

Edit [repositories.json](../repositories.json). Each entry has the following fields.

| Field | Purpose |
| --- | --- |
| `id` | Exact add-on ID from the publisher's ZIP |
| `kind` | `repository` or the approved `direct-addon` exception |
| `enabled` | Whether the catalog includes the entry |
| `official` | Publisher's project or installation page |
| `source` | Location used to discover and download the release |
| `route` | Public package base and Kodi compatibility range |

Use a `source.type` of `zip` with the official `url` for a stable installer link or a pinned release. Set `archive_root` only when the publisher's top-level ZIP directory differs from its add-on ID. The build still checks the manifest ID and the archive entries. Use `catalog` with `url` and upstream `data` when a native catalog lists the repository itself. Catalog sources can also define `checksum` and `verify` (`md5` or `sha256`). `github-release` reads the latest stable GitHub Releases API `url` and selects the original add-on ZIP. The build reads the version from the ZIP in every case.

Inside `route`, set `data` to an HTTPS URL ending in a slash. The original ZIP URL must be under that base. Use `min_kodi` and optionally `max_kodi` for inclusive `xbmc.addon` API limits. Look up the real API value in Kodi's `version.txt` for prereleases. Kodi 22 RC2, for example, uses `21.90.902`. [Kodi Omega API](https://github.com/xbmc/xbmc/blob/21.3-Omega/version.txt), [Kodi Piers API](https://github.com/xbmc/xbmc/blob/Piers/version.txt)

To add a repository, copy a `repository` entry and confirm the publisher, ZIP, ID and update feed. To remove one, set `enabled` to `false` or delete the entry. Run the unit tests and live build check. Update the upstream evidence when changing the selection or a pinned ZIP.

## Checks and releases

Python 3.10+ and standard Git, Bash and curl are sufficient.

```sh
python3 -m unittest discover -s tests -v
python3 -m tools.build validate
python3 -m tools.build bootstrap --check
bash tools/distribution.sh check
```

The check downloads original packages, validates ZIP structure and type, and checks Kodi API compatibility. It fetches the native catalog and checksum for each targeted Kodi client version using that client's User-Agent. This exercises publisher routing such as Jellyfin's Python 3 feed selection. The GitHub workflow runs on PRs and on a daily schedule. A failed check reports the affected IDs and leaves the published branch untouched. For a manually pinned source, check the publisher for a new installer URL when updating the pin.

CI authenticates GitHub Releases API requests using its workflow token to avoid the shared anonymous rate limit. For local checks that hit the anonymous limit, supply a GitHub token through `DMNC_GITHUB_TOKEN`. The build attaches it only to GitHub API requests and drops it on redirects.

The first build starts at `1.0.0`. Subsequent builds compare the generated AIO manifest against the fingerprint in the published `state.json`. A new data directory or a change to installed configuration increments the patch version. A catalog refresh or a new entry using a known directory leaves the installed package version unchanged. Retired directories keep serving valid empty catalogs so older AIO versions can refresh and find self updates. Explicit removals require a configuration change.

**First rollout.** After approval, run the following from the reviewed rewrite checkout with GitHub write access, while the existing bootstrap path still serves the legacy ZIP.

```sh
bash tools/distribution.sh publish --initial
```

Check that the distribution branch serves [the self catalog](https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/distribution/self/addons.xml) and its referenced ZIP. Complete the approved merge to `master` only after confirming the distribution is reachable. The merged root ZIP activates the existing Git.io installation link. This ordering avoids offering the new bootstrap before its self-update source is available.

**Later releases.** Dispatch **Publish Kodi distribution** on `master` after approval. The workflow uses the `kodi-production` environment. An environment reviewer or branch restriction can enforce the repository's approval rules. The release job reads the previous distribution branch before building, verifies the Git.io target and pushes a single fast-forward snapshot of catalogs, checksums and own packages. A concurrent publisher based on an older tip cannot overwrite the newer ref. Every released AIO ZIP stays available. If HTTP caches briefly mix an old checksum with new XML, Kodi fails verification and can retry. Published third-party URLs remain under the upstream publisher's control.

Keep `master` and the root filename `repository.dmnc.aio-repo.zip` stable. Git.io archives existing redirects and GitHub cannot edit them. Keep the direct raw URL in the README as a fallback. Do not hand-edit generated XML, replace historical versioned ZIPs or reset the distribution branch to roll back a configuration change. Revert the configuration on `master` and publish forward. [Git.io archive policy](https://github.blog/changelog/2022-04-25-git-io-deprecation/)

## Scheduled publication evaluation

The existing schedule validates upstream changes. It leaves publication to the approval-gated release workflow. A future opt-in schedule can publish routine publisher-version updates after the initial rollout is approved and the public bootstrap and distribution are confirmed.

- Record the approved inputs in the production snapshot during a reviewed publication. Include the repository registry, bootstrap ZIP, generator and publication workflow. A scheduled job should require that approval record, the initialized distribution branch and a matching approval fingerprint. Changes to these inputs go through a new approved publication.
- Permit only catalog and checksum changes for the same set of approved add-ons and routes. Require an unchanged AIO manifest, version and set of versioned AIO packages. Validate newly advertised versions against the original upstream package and metadata. A version downgrade or a different package digest for an already advertised version requires review.
- Run the same live validation before publishing, leave the prior snapshot available on failures and skip commits when the result is unchanged. Publish a single fast-forward commit against the inspected distribution tip and serialize it with manual releases. Use a protected default branch for the workflow and restrict the publishing identity to the distribution branch.

This keeps changes to the approved supply sources and configuration in the manual path. Enabling the schedule would be a separate production decision after a review of the dry-run output. [GitHub Actions scheduled workflows](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule), [GitHub deployment environments](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)
