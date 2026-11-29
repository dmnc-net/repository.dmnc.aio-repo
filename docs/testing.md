# Validation and troubleshooting

## Evidence

| Check | Evidence and scope |
| --- | --- |
| Offline automated tests | Run `python3 -m unittest discover -s tests -v`. The tests use synthetic catalogs, ZIPs and release responses. They cover filtering, native routing, version selection, checksum and package structure, repeatability, upstream failures, retained directories and the `1.0.0` to `1.0.1` build transition. |
| Kodi source | The Kodi 21.3 Omega source defines directory range selection, catalog integrity, relative package paths, installation origin and update ordering. The Piers prerelease branch retains the relevant package resolution and origin behavior. [Repository](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/Repository.cpp), [metadata](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/addoninfo/AddonInfoBuilder.cpp), [origins](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonInstaller.cpp), [update candidates](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonRepos.cpp), [version comparison](https://github.com/xbmc/xbmc/blob/21.3-Omega/xbmc/addons/AddonVersion.cpp), [Piers repository](https://github.com/xbmc/xbmc/blob/Piers/xbmc/addons/Repository.cpp) |
| Upstream evidence | See [Upstream selection](upstreams.md) for publisher observations. The GitHub Actions upstream job downloads the actual artifacts and validates the currently advertised bytes. |
| Kodi runtime | CI runs Kodi 21.3 under Xvfb using the loopback fixture. It installs the ZIP through the Kodi UI and confirms the bootstrap pin. It simulates enabling Auto-update by clearing Kodi's initial version pins for the bootstrap and the synthetic external repository with Kodi stopped in the disposable profile. Kodi performs the downloads and subsequent version changes. The job also checks the live selection, installs the original repository ZIPs through Kodi and verifies that Kodi reads Jellyfin's native catalog. |
| Installation redirect | The observed final URL for `https://git.io/aiorepo` was `https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/master/repository.dmnc.aio-repo.zip`. The publish script verifies this target again before pushing. |

## Kodi smoke test

Use a clean or disposable Kodi 21 profile on the same machine as this HTTP loopback fixture. The fixture serves synthetic add-ons and never reads or changes Kodi's profile. Start the server from the source checkout.

```sh
fixture_dir=$(mktemp -d)
python3 -m tests.serve_kodi_fixture "$fixture_dir"
```

1. Install the ZIP printed by the server through **Install from zip file**. Choose **Check for updates**, select `1.0.0` from AIO's **Versions** dialog, and verify the installed version. AIO should show `repository.dmnc.fixture-one`. Install it through AIO and confirm it is installed at `1.0.0`.
2. Enable **Auto-update** for fixture-one if Kodi pinned its initial version. In another terminal, write `2` followed by a newline into the fixture directory's `stage` file. Check for updates from Kodi. Confirm AIO and the already installed fixture-one repository reach `1.0.1` and that AIO now offers fixture-two. The server log should show AIO's package request under `/packages/` and the fixture-one update under its own `/native/` URL.
3. Write `3` followed by a newline into the stage file and check for updates. Confirm AIO still runs `1.0.1` and its catalog only offers fixture-two. Verify the installed fixture-one repository is still enabled and accessible independently.

Before the first release, repeat the package installation checks with the validated upstream snapshot on an isolated Kodi profile. For Netflix, check a profile with no Netflix installation and another with an existing manual ZIP or third-party origin. Compare the provider, version and enabled state before and after a repository refresh. Record the Kodi version and relevant log lines. Keep fixture results and live upstream results in the release record.

## Troubleshooting

- **Git.io does not load.** Use the [direct GitHub ZIP](https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/master/repository.dmnc.aio-repo.zip).
- **AIO stays on 0.0.1.** Run **Check for updates** and select the latest AIO version in **Versions**. If Kodi lists no newer version, inspect the Kodi event log for a failed connection or checksum and confirm Kodi can reach the [self catalog](https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/distribution/self/addons.xml).
- **An external repository package fails to install.** Check the relevant publisher's link and the AIO upstream validation job. The publisher controls package availability. If a download disappeared, repair the configured source and publish a validated snapshot.
- **An installed repository opens empty.** Check its own Kodi update feed and the publisher's compatibility guidance. Installed repositories have their own network endpoints and catalogs.
- **Netflix is already installed or appears with another provider.** See the [origin notes](upstreams.md#netflix-exception) before selecting an available version.
