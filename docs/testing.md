# Validation and troubleshooting

## Evidence

| Check | Evidence and scope |
| --- | --- |
| Offline automated tests | Run `python3 -m unittest discover -s tests -v`. The tests use synthetic catalogs, ZIPs and release responses. They cover filtering, native routing, version selection, checksum and package structure, repeatability, upstream failures, retained directories and the `1.0.0` to `1.0.1` build transition. |
| Kodi source | The Kodi 21.3 Omega source defines directory range selection, catalog integrity, relative package paths, installation origin and update ordering. The Piers prerelease branch retains the relevant package resolution and origin behavior. [Repository](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/Repository.cpp), [metadata](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/addoninfo/AddonInfoBuilder.cpp), [origins](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonInstaller.cpp), [update candidates](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonRepos.cpp), [version comparison](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonVersion.cpp), [Piers repository](https://github.com/xbmc/xbmc/blob/Piers/xbmc/addons/Repository.cpp) |
| Upstream evidence | See [Upstream selection](upstreams.md) for publisher observations. The GitHub Actions upstream job downloads the actual artifacts and validates the currently advertised bytes. |
| Kodi runtime | CI runs Kodi 21.3 under Xvfb with two fresh, disposable profiles. CI observes the bootstrap pin after a native refresh, selects the published `1.0.0` through Kodi's **Versions** UI and checks its automatic update to the candidate `1.0.1`. SQLite is read-only throughout. |
| Installation redirect | The observed final URL for `https://git.io/aiorepo` was `https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/master/repository.dmnc.aio-repo.zip`. The publish script verifies this target again before pushing. |

## Kodi smoke test

CI serves the exact published `1.0.0` snapshot and the candidate built from it. A loopback proxy serves those snapshots at the AIO production URLs in the disposable profiles. This allows both AIO ZIPs to keep their original manifests and lets third-party downloads use the publisher URLs. Before switching snapshots, Kodi installs the published AIO ZIP and the original atrHusK Netflix release. After the switch, Kodi updates AIO and then Netflix to the lekma release through native refreshes. CI verifies each installed ZIP digest, the Netflix versions, dependencies and AIO origin, and the retention of the published AIO package and catalog endpoints.

CI installs the external repository ZIPs from their upstream URLs and looks for the Jellyfin and a4kSubtitles add-ons in their respective native catalogs. A separate profile starts with the original CastagnaIT `1.23.5+matrix.1` installed from ZIP. After AIO updates and offers the newer lekma version, the test waits for the native update cycle and checks the existing version, origin and installation timestamps. CI covers installation and update selection. The maintainer's Arch Linux test covers Netflix authentication and video playback.

Use a clean or disposable Kodi 21 profile on the same machine as this HTTP loopback fixture. The fixture serves synthetic add-ons and never reads or changes Kodi's profile. Start the server from the source checkout.

```sh
fixture_dir=$(mktemp -d)
python3 -m tests.serve_kodi_fixture "$fixture_dir"
```

1. Install the ZIP printed by the server through **Install from zip file**. Choose **Check for updates**, select `1.0.0` from AIO's **Versions** dialog, and verify the installed version. AIO should show `repository.dmnc.fixture-one`. Install it through AIO and confirm it is installed at `1.0.0`.
2. Enable **Auto-update** for fixture-one if Kodi pinned its initial version. In another terminal, write `2` followed by a newline into the fixture directory's `stage` file. Check for updates from Kodi. Confirm AIO and the already installed fixture-one repository reach `1.0.1` and that AIO now offers fixture-two. The server log should show AIO's package request under `/packages/` and the fixture-one update under its own `/native/` URL.
3. Write `3` followed by a newline into the stage file and check for updates. Confirm AIO still runs `1.0.1` and its catalog only offers fixture-two. Verify the installed fixture-one repository is still enabled and accessible independently.

Before the first release, repeat the smoke test against the approved public snapshot on an isolated Kodi profile and record the Kodi version and relevant log lines.

## Troubleshooting

- **Git.io does not load.** Use the [direct GitHub ZIP](https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/master/repository.dmnc.aio-repo.zip).
- **AIO stays on 0.0.1.** Run **Check for updates** and select the latest AIO version in **Versions**. If Kodi lists no newer version, inspect the Kodi event log for a failed connection or checksum and confirm Kodi can reach the [self catalog](https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/distribution/self/addons.xml).
- **An external repository package fails to install.** Check the relevant publisher's link and the AIO upstream validation job. The publisher controls package availability. If a download disappeared, repair the configured source and publish a validated snapshot.
- **An installed repository opens empty.** Check its own Kodi update feed and the publisher's compatibility guidance. Installed repositories have their own network endpoints and catalogs.
- **An external repository has no installed checkmark in AIO.** Kodi displays a catalog item as installed when its add-on ID, version and origin match the installed copy. AIO is the origin of the catalog entry, while Kodi records the external repository's own ID as the installed origin. Check **My add-ons → Add-on repository** for the installed copy. [Kodi catalog status](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/filesystem/AddonsDirectory.cpp#L732-L793), [Kodi origin comparison](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonManager.cpp#L940-L955)
- **Netflix is already installed or appears with another provider.** See the [origin notes](upstreams.md#netflix-exception) before selecting an available version.
