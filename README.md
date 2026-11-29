# DMNC All-in-One Repository

DMNC AIO is a curated Kodi repository for Kodi 21 Omega and later. It lists the Nokturno, Jellyfin, XBMC-Kodi CZ/SK, jurialmunkey, peno64, OpenSubtitles.com and a4kSubtitles repositories. The lekma Netflix video add-on is the explicit direct-add-on exception. [Upstream status](docs/upstreams.md)

## Install

1. Download the [bootstrap ZIP](https://git.io/aiorepo) to a location accessible from Kodi. The [direct GitHub download](https://raw.githubusercontent.com/dmnc-net/repository.dmnc.aio-repo/master/repository.dmnc.aio-repo.zip) is the same file.
2. In Kodi, open the add-on browser and choose **Install from zip file**. Enable **Unknown sources** if Kodi asks, then select `repository.dmnc.aio-repo.zip`.
3. Use **Check for updates** in the add-on browser. Kodi 21.3 pins the newly installed bootstrap `0.0.1`. Open **My add-ons → Add-on repository → DMNC All-in-One Repository → Versions** and select the latest version offered by DMNC AIO. Kodi installs it from the self catalog. Later releases follow Kodi's normal add-on update settings.
4. Choose **Install from repository → DMNC All-in-One Repository → Add-on repository**. Select the repository you want. Its own entry then appears separately under **Install from repository**.

If you already have a pre-1.0 DMNC AIO installed, follow the [legacy migration](docs/migration.md). If you already have Netflix installed, review the [Netflix origin and version notes](docs/upstreams.md#netflix-exception) before selecting a different available version.

On Arch Linux, install [InputStream Adaptive](docs/upstreams.md#inputstream-adaptive-on-arch-linux) through the system package manager for Netflix playback. To confirm that an external repository is installed, check **My add-ons → Add-on repository**. [Why Kodi omits checkmarks in AIO](docs/testing.md#troubleshooting)

## Maintenance

- [Architecture, configuration and release procedure](docs/maintenance.md)
- [Upstream packages and native update sources](docs/upstreams.md)
- [Validation, Kodi smoke test and troubleshooting](docs/testing.md)

The stable Git.io address and bootstrap filename are part of the installation contract. The ZIP in the repository root contains only AIO's bootstrap manifest. Kodi uses its native add-on updater for subsequent AIO releases. Third-party packages are downloaded from their publishers.
